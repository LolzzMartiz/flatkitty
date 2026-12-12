"""T-0505 pairwise debts and the minimise-transfers settle-up plan."""
import random
import unittest

from app.ledger import minimise_transfers
from tests.saas_fixture import SaasCase


class MinimiseTransfersTests(unittest.TestCase):
    def test_example(self):
        plan = minimise_transfers({1: -600, 2: 400, 3: 300, 4: -100})
        self.assertEqual(plan, [{"from": 2, "to": 1, "amount": 400}, {"from": 3, "to": 1, "amount": 200},
                                {"from": 3, "to": 4, "amount": 100}])

    def test_rejects_unbalanced(self):
        with self.assertRaises(ValueError):
            minimise_transfers({1: 5, 2: -4})

    def test_properties(self):
        rng = random.Random(505)
        for _ in range(2000):
            n = rng.randint(1, 8)
            net = {i: rng.randint(-50000, 50000) for i in range(1, n)}
            net[n] = -sum(net.values())
            plan = minimise_transfers(net)
            self.assertEqual(plan, minimise_transfers(dict(reversed(list(net.items())))))  # order independent
            left = dict(net)
            for t in plan:
                self.assertGreater(t["amount"], 0)
                self.assertIsInstance(t["amount"], int)
                self.assertNotEqual(t["from"], t["to"])
                left[t["from"]] -= t["amount"]
                left[t["to"]] += t["amount"]
            self.assertTrue(all(v == 0 for v in left.values()))
            self.assertLessEqual(len(plan), max(sum(1 for v in net.values() if v) - 1, 0))


class SettleUpApiTests(SaasCase):
    def _person(self, c, name):
        r = c.post("/api/people", json={"name": name})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["person"]["id"]

    def _expense(self, c, total, people, paid_by=None):
        r = c.post("/api/expenses", json={"merchant": "Shop", "occurred_at": "2026-11-20T10:00", "total": total,
                                          "paid_by": paid_by})
        self.assertEqual(r.status_code, 200, r.text)
        eid = r.json().get("id") or r.json()["expense"]["id"]
        r = c.post(f"/api/expenses/{eid}/allocate-all", json={"mode": "equal", "people": people})
        self.assertEqual(r.status_code, 200, r.text)

    def test_pairwise_plan_and_tenant_scope(self):
        a = self.make_owner()
        owner = a.get("/api/me").json()["id"]
        x, y = self._person(a, "Flatmate X"), self._person(a, "Flatmate Y")
        self._expense(a, 300, [owner, x, y])            # owner paid: x, y owe owner 100 each
        self._expense(a, 90, [owner, x, y], paid_by=x)  # x paid: owner, y owe x 30 each
        self.assertEqual(a.post("/api/payments", json={"person_id": y, "amount": 50,
                                                       "paid_on": "2026-11-21"}).status_code, 200)
        r = a.get("/api/settle-up")
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        pair = {(d["from"], d["to"]): d["amount"] for d in body["pairwise"]}
        self.assertEqual(pair, {(x, owner): 7000, (y, owner): 5000, (y, x): 3000})
        net = {n["id"]: n["net"] for n in body["net"]}
        self.assertEqual(sum(net.values()), 0)
        bal = {b["id"]: b["outstanding"] for b in a.get("/api/summary?month=2026-11").json()["balances"]}
        for pid in (x, y):  # agrees with the hub-and-spoke balances
            self.assertEqual(net.get(pid, 0), bal[pid])
        self.assertEqual([(t["from"], t["to"], t["amount"]) for t in body["plan"]],
                         [(y, owner, 8000), (x, owner, 4000)])
        self.assertEqual(body["plan"][0]["from_name"], "Flatmate Y")
        # another household sees nothing of this one
        b = self.make_owner("b@example.com", name="Owner B", household="Flat B", ip="10.0.0.2")
        self.assertEqual(b.get("/api/settle-up").json(), {"pairwise": [], "net": [], "plan": []})
        self.assertEqual(self.client("10.0.0.9").get("/api/settle-up").status_code, 401)


if __name__ == "__main__":
    unittest.main()
