"""T-0568: From Flatmates income must carry a person; recorded flatmate payments link to their bank credit."""
import unittest

from app import brain, db, money, tenancy
from tests.saas_fixture import SaasCase


class FlatmateIncome(SaasCase):
    def setUp(self):
        super().setUp()
        self.a = self.make_owner()
        r = self.a.post("/api/people", json={"name": "Yash"})
        self.yash = r.json()["person"]["id"]

    def tdb(self):
        return tenancy.use(tenancy.all_tenant_ids()[0])

    def credit(self, **kw):
        body = {"direction": "in", "merchant": "Someone", "amount": 500, "occurred_at": "2026-11-20T10:00",
                "category": "Money from People"}
        body.update(kw)
        return self.a.post("/api/money/txns", json=body)

    def test_a_manual_income_needs_person(self):
        r = self.credit(category="From Flatmates")
        self.assertEqual(r.status_code, 400)
        self.assertIn("flatmate", r.json()["detail"].lower())
        r = self.credit(category="From Flatmates", person_id=self.yash)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["person_id"], self.yash)

    def test_a_patch_needs_person(self):
        tid = self.credit().json()["id"]
        r = self.a.patch(f"/api/money/txns/{tid}", json={"category": "From Flatmates"})
        self.assertEqual(r.status_code, 400)
        r = self.a.patch(f"/api/money/txns/{tid}", json={"category": "From Flatmates", "person_id": self.yash})
        self.assertEqual(r.status_code, 200, r.text)

    def test_ai_flatmates_without_person_is_money_from_people(self):
        with self.tdb(), db.tx() as con:
            t = {"direction": "in", "merchant": "M G Towers", "amount": 500, "occurred_at": "2026-11-20T10:00"}
            brain.decide(con, t, ai_category="From Flatmates")
        self.assertEqual(t["category"], "Money from People")

    def test_b_recorded_payment_links_incoming_txn(self):
        r = self.a.post("/api/payments", json={"person_id": self.yash, "to_person_id": None, "amount": 500,
                                               "paid_on": "2026-11-18"})
        self.assertEqual(r.status_code, 200, r.text)
        pid = r.json()["payment_id"]
        with self.tdb(), db.tx() as con:  # the bank credit arrives later, under the first name only
            t = {"direction": "in", "merchant": "Yash Kumar", "amount": 50000, "occurred_at": "2026-11-20T10:00",
                 "source": "email"}
            brain.decide(con, t)
            self.assertEqual((t["category"], t["person_id"], t["payment_id"]), ("From Flatmates", self.yash, pid))
            # outside the window it is just income
            t2 = {"direction": "in", "merchant": "Yash Kumar", "amount": 50000, "occurred_at": "2026-12-01T10:00"}
            brain.decide(con, t2)
            self.assertEqual(t2["category"], "Money from People")
            self.assertNotIn("payment_id", t2)

    def test_b_payment_recorded_after_credit_links_it(self):
        with self.tdb(), db.tx() as con:
            tid = money.record_money(con, {"direction": "in", "merchant": "Yash Kumar", "total": 50000,
                                           "occurred_at": "2026-11-20T10:00", "payment_method": "UPI"})
            self.assertEqual(con.execute("SELECT category FROM txns WHERE id=?", (tid,)).fetchone()[0], "Money from People")
            con.execute("UPDATE txns SET person_id=? WHERE id=?", (self.yash, tid))
        r = self.a.post("/api/payments", json={"person_id": self.yash, "to_person_id": None, "amount": 500,
                                               "paid_on": "2026-11-19"})
        pid = r.json()["payment_id"]
        row = self.a.get(f"/api/money/txns/{tid}").json()
        self.assertEqual((row["payment_id"], row["category"]), (pid, "From Flatmates"))

    def test_c_legacy_row_without_person_is_flagged(self):
        with self.tdb(), db.tx() as con:
            tid = money.record_money(con, {"direction": "in", "merchant": "M G Towers", "total": 90000,
                                           "occurred_at": "2026-11-20T10:00", "payment_method": "UPI",
                                           "category": "From Flatmates"})
            self.assertTrue(con.execute("SELECT person_id FROM txns WHERE id=?", (tid,)).fetchone()[0] is None)
        r = self.a.get("/api/money/txns?month=2026-11&view=flatmates")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("needs_person", r.text)
        self.assertTrue(self.a.get(f"/api/money/txns/{tid}").json()["needs_person"])
        self.assertEqual(self.a.get("/api/money/summary?month=2026-11").status_code, 200)


if __name__ == "__main__":
    unittest.main()
