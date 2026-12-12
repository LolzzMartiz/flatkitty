"""Money fixes: recordable settle-up, removing a flatmate with a balance, idempotency keys
and amount bounds, the change history and month boundaries in India time."""
import unittest

from app import db, ledger, tenancy
from tests.saas_fixture import SaasCase


class SettleCase(SaasCase):
    def household(self):
        a = self.make_owner()
        self.owner = a.get("/api/me").json()["id"]
        self.x, self.y = self._person(a, "Flatmate X"), self._person(a, "Flatmate Y")
        return a

    def _person(self, c, name):
        r = c.post("/api/people", json={"name": name})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["person"]["id"]

    def _expense(self, c, total, people, paid_by=None, at="2026-11-20T10:00", **kw):
        r = c.post("/api/expenses", json={"merchant": "Shop", "occurred_at": at, "total": total, "paid_by": paid_by, **kw})
        self.assertEqual(r.status_code, 200, r.text)
        eid = r.json()["id"]
        r = c.post(f"/api/expenses/{eid}/allocate-all", json={"mode": "equal", "people": people})
        self.assertEqual(r.status_code, 200, r.text)
        return eid

    def two_bills(self, a):
        """Owner pays 300 for all three; X pays 900 for all three. Plan: Y pays X 400, owner pays X 100."""
        self._expense(a, 300, [self.owner, self.x, self.y])
        self._expense(a, 900, [self.owner, self.x, self.y], paid_by=self.x)

    def balances(self, a):
        return {b["id"]: b["outstanding"] for b in a.get("/api/summary?month=2026-11").json()["balances"]}

    def tdb(self):
        return tenancy.use(tenancy.all_tenant_ids()[0])


class RecordableSettleUpTests(SettleCase):
    def test_whole_plan_recorded_zeroes_everyone(self):
        a = self.household()
        self.two_bills(a)
        plan = a.get("/api/settle-up").json()["plan"]
        self.assertEqual([(t["from"], t["to"], t["amount"]) for t in plan],
                         [(self.y, self.x, 40000), (self.owner, self.x, 10000)])
        for t in plan:
            r = a.post("/api/settle-up/record", json={"from_id": t["from"], "to_id": t["to"], "amount": t["amount"] / 100})
            self.assertEqual(r.status_code, 200, r.text)
        s = a.get("/api/settle-up").json()
        self.assertEqual((s["pairwise"], s["net"], s["plan"]), ([], [], []))
        self.assertEqual(set(self.balances(a).values()), {0})
        # the receiver's statement shows the money they got, and ends at zero
        with self.tdb(), db.tx() as con:
            rows = ledger.statement(con, self.x)
        self.assertEqual(rows[0]["balance"], 0)
        self.assertIn("received", {r["type"] for r in rows})

    def test_payment_between_flatmates_moves_both_balances(self):
        a = self.household()
        self.two_bills(a)
        before = self.balances(a)
        r = a.post("/api/payments", json={"person_id": self.y, "to_person_id": self.x, "amount": 150,
                                         "paid_on": "2026-11-22"})
        self.assertEqual(r.status_code, 200, r.text)
        after = self.balances(a)
        self.assertEqual(after[self.y], before[self.y] - 15000)
        self.assertEqual(after[self.x], before[self.x] + 15000)
        net = {n["id"]: n["net"] for n in a.get("/api/settle-up").json()["net"]}
        for pid in (self.x, self.y):
            self.assertEqual(net.get(pid, 0), after[pid])

    def test_plan_mismatch_and_bad_parties_refused(self):
        a = self.household()
        self.two_bills(a)
        bad = [{"from_id": self.x, "to_id": self.y, "amount": 400},     # wrong direction
               {"from_id": self.y, "to_id": self.x, "amount": 400.01}]  # more than owed
        for body in bad:
            self.assertEqual(a.post("/api/settle-up/record", json=body).status_code, 409)
        part = a.post("/api/settle-up/record", json={"from_id": self.y, "to_id": self.x, "amount": 100})
        self.assertEqual(part.status_code, 200, part.text)  # a part payment is fine
        self.assertEqual(a.post("/api/payments", json={"person_id": self.owner, "amount": 5,
                                                       "paid_on": "2026-11-22"}).status_code, 400)  # owner to owner
        self.assertEqual(a.post("/api/payments", json={"person_id": self.x, "to_person_id": self.x, "amount": 5,
                                                       "paid_on": "2026-11-22"}).status_code, 400)


class RemoveFlatmateTests(SettleCase):
    def test_removal_blocked_until_settled(self):
        a = self.household()
        self.two_bills(a)
        r = a.patch(f"/api/people/{self.y}", json={"active": False})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("owes ₹400.00", r.json()["detail"])
        self.assertEqual(a.patch(f"/api/people/{self.x}", json={"active": False}).status_code, 409)  # is owed
        for t in a.get("/api/settle-up").json()["plan"]:
            a.post("/api/settle-up/record", json={"from_id": t["from"], "to_id": t["to"], "amount": t["amount"] / 100})
        self.assertEqual(a.patch(f"/api/people/{self.y}", json={"active": False}).status_code, 200)
        self.assertNotIn(self.y, self.balances(a))  # settled and removed: gone from balances
        with self.tdb(), db.tx() as con:
            self.assertTrue(ledger.statement(con, self.y))  # history kept

    def test_already_archived_debtor_stays_visible_and_can_pay(self):
        a = self.household()
        self.two_bills(a)
        with self.tdb(), db.tx() as con:  # someone removed before the guard existed
            con.execute("UPDATE people SET active=0 WHERE id=?", (self.y,))
        bal = {b["id"]: b for b in a.get("/api/summary?month=2026-11").json()["balances"]}
        self.assertEqual(bal[self.y]["outstanding"], 40000)
        self.assertTrue(bal[self.y]["archived"])
        r = a.post("/api/payments", json={"person_id": self.y, "to_person_id": self.x, "amount": 400,
                                         "paid_on": "2026-11-23"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn(self.y, self.balances(a))
        self.assertEqual(a.post("/api/payments", json={"person_id": self.y, "amount": 1,
                                                       "paid_on": "2026-11-23"}).status_code, 400)  # settled now


class IdempotencyAndBoundsTests(SettleCase):
    def test_payment_retry_records_once(self):
        a = self.household()
        self.two_bills(a)
        body = {"person_id": self.y, "amount": 50, "paid_on": "2026-11-21", "client_key": "tap-1"}
        r1, r2 = a.post("/api/payments", json=body), a.post("/api/payments", json=body)
        self.assertEqual(r1.json()["payment_id"], r2.json()["payment_id"])
        self.assertTrue(r2.json()["duplicate"])
        h = {"Idempotency-Key": "tap-2"}
        body.pop("client_key")
        p1 = a.post("/api/payments", json=body, headers=h).json()["payment_id"]
        self.assertEqual(a.post("/api/payments", json=body, headers=h).json()["payment_id"], p1)
        t = a.get("/api/settle-up").json()["plan"][0]
        rec = {"from_id": t["from"], "to_id": t["to"], "amount": 10, "client_key": "plan-1"}
        self.assertEqual(a.post("/api/settle-up/record", json=rec).json()["payment_id"],
                         a.post("/api/settle-up/record", json=rec).json()["payment_id"])
        with self.tdb(), db.tx() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM payments").fetchone()[0], 3)

    def test_expense_retry_records_once(self):
        a = self.household()
        body = {"merchant": "Milk", "occurred_at": "2026-11-20", "total": 60, "client_key": "exp-1"}
        e1, e2 = a.post("/api/expenses", json=body).json(), a.post("/api/expenses", json=body).json()
        self.assertEqual(e1["id"], e2["id"])
        with self.tdb(), db.tx() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM expenses").fetchone()[0], 1)

    def test_amount_bounds(self):
        a = self.household()
        for amt in (0, -5, 1e9, "NaN", "Infinity"):
            self.assertEqual(a.post("/api/payments", json={"person_id": self.x, "amount": amt,
                                                           "paid_on": "2026-11-21"}).status_code, 422, amt)
            self.assertEqual(a.post("/api/expenses", json={"merchant": "M", "occurred_at": "2026-11-20",
                                                           "total": amt}).status_code, 422, amt)


class ChangeHistoryTests(SettleCase):
    def test_edit_after_settlement_is_traced(self):
        a = self.household()
        eid = self._expense(a, 300, [self.owner, self.x, self.y])
        a.post("/api/payments", json={"person_id": self.x, "amount": 100, "paid_on": "2026-11-21"})
        part = a.get(f"/api/expenses/{eid}").json()["parts"][0]
        r = a.patch(f"/api/expenses/{eid}", json={"total": 600, "parts": [{"id": part["id"], "label": "Shop",
                                                                            "amount": 600}]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["edited"], 1)
        ch = a.get(f"/api/changes?entity=expense&entity_id={eid}").json()["changes"]
        self.assertEqual([c["action"] for c in ch], ["update", "assign", "create"])
        self.assertEqual((ch[0]["before"]["total"], ch[0]["after"]["total"]), (30000, 60000))
        self.assertEqual(ch[0]["person_id"], self.owner)
        # a no-op edit writes nothing
        a.patch(f"/api/expenses/{eid}", json={"note": ""})
        self.assertEqual(len(a.get(f"/api/changes?entity=expense&entity_id={eid}").json()["changes"]), 3)

    def test_payment_delete_traced_and_missing_is_404(self):
        a = self.household()
        self._expense(a, 300, [self.owner, self.x, self.y])
        pid = a.post("/api/payments", json={"person_id": self.x, "amount": 100, "paid_on": "2026-11-21"}).json()["payment_id"]
        self.assertEqual(a.delete(f"/api/payments/{pid}").status_code, 200)
        self.assertEqual(a.delete(f"/api/payments/{pid}").status_code, 404)
        ch = a.get(f"/api/changes?entity=payment&entity_id={pid}").json()["changes"]
        self.assertEqual([c["action"] for c in ch], ["delete", "create"])
        self.assertEqual(ch[0]["before"]["amount"], 10000)
        m = self.make_owner("b@example.com", name="Owner B", household="Flat B", ip="10.0.0.2")
        self.assertEqual(m.get("/api/changes").json()["changes"], [])  # tenant scoped


class CycleTests(unittest.TestCase):
    def test_cycles_cancel_and_nets_hold(self):
        import random
        rng = random.Random(588)
        for _ in range(500):
            n = rng.randint(2, 6)
            edges = {}
            for _ in range(rng.randint(1, 10)):
                a, b = rng.sample(range(1, n + 1), 2)
                if (b, a) not in edges:
                    edges[(a, b)] = edges.get((a, b), 0) + rng.randint(1, 5000)
            net = ledger.net_positions([{"from": a, "to": b, "amount": v} for (a, b), v in edges.items()])
            ledger._cancel_cycles(edges)
            self.assertEqual(ledger.net_positions([{"from": a, "to": b, "amount": v} for (a, b), v in edges.items()]), net)
            self.assertTrue(all(v > 0 for v in edges.values()))


class MonthBoundaryTests(SettleCase):
    def test_norm_at_moves_foreign_zones_to_india(self):
        self.assertEqual(ledger.norm_at("2026-10-31T19:00+00:00"), "2026-11-01T00:30+05:30")
        self.assertEqual(ledger.norm_at("2026-10-31T18:29Z"), "2026-10-31T23:59+05:30")
        self.assertEqual(ledger.norm_at("2026-10-31T23:59"), "2026-10-31T23:59+05:30")
        self.assertEqual(ledger.local_at("2026-10-31T23:59:30+05:30"), "2026-10-31T23:59:30+05:30")  # untouched
        self.assertEqual(ledger.local_at("garbage"), "garbage")

    def test_expense_lands_in_the_local_month(self):
        a = self.household()
        self._expense(a, 120, [self.owner, self.x], at="2026-10-31T19:00+00:00")  # 1 Nov, 00:30 IST
        self._expense(a, 60, [self.owner, self.x], at="2026-10-31T23:59+05:30")
        self.assertEqual(a.get("/api/summary?month=2026-11").json()["total"], 12000)
        self.assertEqual(a.get("/api/summary?month=2026-10").json()["total"], 6000)

    def test_stored_foreign_zone_rewritten_once(self):
        a = self.household()
        eid = self._expense(a, 120, [self.owner, self.x])
        with self.tdb(), db.tx() as con:
            con.execute("UPDATE expenses SET occurred_at='2026-11-30T20:00+00:00' WHERE id=?", (eid,))
            db._fix_foreign_zones(con)
            self.assertEqual(con.execute("SELECT occurred_at FROM expenses WHERE id=?", (eid,)).fetchone()[0],
                             "2026-12-01T01:30+05:30")


if __name__ == "__main__":
    unittest.main()
