"""Item b: one SQLite file per household, a control DB, no built-in people, flatmates added and renamed (B01)."""
import sqlite3

from app import config, control, db, tenancy
from tests.saas_fixture import SaasCase


class TenancyTests(SaasCase):
    def test_each_household_gets_its_own_db_file(self):
        self.make_owner()
        self.make_owner("b@example.com", name="Owner B", household="Flat B")
        files = sorted((self.tmp / "tenants").glob("*.db"))
        self.assertEqual(len(files), 2)
        with control.tx() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM tenants").fetchone()[0], 2)

    def test_no_built_in_household(self):
        a = self.make_owner()
        ppl = a.get("/api/household").json()["people"]
        self.assertEqual([p["name"] for p in ppl], ["Owner A"])
        for name in ("Lala", "Sam", "Mitthu", "Yash"):
            self.assertNotIn(name, (config.ROOT / "app" / "config.py").read_text())

    def test_tenant_isolation(self):
        a = self.make_owner()
        b = self.make_owner("b@example.com", name="Owner B", household="Flat B", ip="10.0.0.2")
        r = a.post("/api/people", json={"name": "Flatmate One"})
        self.assertEqual(r.status_code, 200, r.text)
        exp = a.post("/api/expenses", json={"merchant": "Groceries A", "category": "Groceries",
                                            "occurred_at": "2026-11-20T10:00", "total": 450, "parts": []})
        self.assertEqual(exp.status_code, 200, exp.text)
        names_b = [p["name"] for p in b.get("/api/household").json()["people"]]
        self.assertEqual(names_b, ["Owner B"])
        merchants_a = [e["merchant"] for e in a.get("/api/expenses?month=2026-11").json()]
        merchants_b = [e["merchant"] for e in b.get("/api/expenses?month=2026-11").json()]
        self.assertIn("Groceries A", merchants_a)
        self.assertNotIn("Groceries A", merchants_b)
        # an expense id from A is not reachable from B
        eid = exp.json().get("id") or exp.json().get("expense", {}).get("id")
        if eid:
            self.assertIn(b.get(f"/api/expenses/{eid}").status_code, (404, 400))

    def test_tenant_data_needs_a_session(self):
        self.make_owner()
        anon = self.client("10.0.0.9")
        self.assertEqual(anon.get("/api/summary").status_code, 401)
        self.assertEqual(anon.get("/api/household").status_code, 401)
        with self.assertRaises(tenancy.NoTenant):
            db.connect()

    def test_add_rename_deactivate_flatmates(self):
        a = self.make_owner()
        r = a.post("/api/people", json={"name": "  Riya   K "})
        self.assertEqual(r.status_code, 200)
        pid = r.json()["person"]["id"]
        self.assertEqual(r.json()["person"]["name"], "Riya K")
        self.assertEqual(a.post("/api/people", json={"name": "riya k"}).status_code, 409)
        self.assertEqual(a.patch(f"/api/people/{pid}", json={"name": "Riya Kapoor"}).json()["person"]["name"], "Riya Kapoor")
        self.assertEqual(a.patch(f"/api/people/{pid}", json={"name": "Owner A"}).status_code, 409)
        self.assertEqual(a.patch(f"/api/people/{pid}", json={"active": False}).status_code, 200)
        owner_id = a.get("/api/me").json()["id"]
        self.assertEqual(a.patch(f"/api/people/{owner_id}", json={"active": False}).status_code, 400)
        self.assertEqual(a.post("/api/people", json={"name": ""}).status_code, 400)
        # the flatmate shows in balances for splitting
        names = [p["name"] for p in a.get("/api/bootstrap").json()["people"]]
        self.assertNotIn("Riya Kapoor", names)  # deactivated
        a.patch(f"/api/people/{pid}", json={"active": True})
        self.assertIn("Riya Kapoor", [p["name"] for p in a.get("/api/bootstrap").json()["people"]])

    def test_inbound_address_is_per_household_and_rotates(self):
        a = self.make_owner()
        b = self.make_owner("b@example.com", name="Owner B", household="Flat B", ip="10.0.0.2")
        ia, ib = a.get("/api/household").json()["inbound_address"], b.get("/api/household").json()["inbound_address"]
        self.assertNotEqual(ia, ib)
        self.assertTrue(ia.endswith("@" + config.INBOUND_DOMAIN))
        new = a.post("/api/household/inbound/rotate").json()["inbound_address"]
        self.assertNotEqual(new, ia)

    def test_db_files_are_private(self):
        self.make_owner()
        f = next((self.tmp / "tenants").glob("*.db"))
        self.assertEqual(f.stat().st_mode & 0o077, 0)
        self.assertEqual((self.tmp / "control.sqlite").stat().st_mode & 0o077, 0)
        sqlite3.connect(f).close()
