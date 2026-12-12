"""T-0590: consent at signup, export my data, delete my account / household (7-day grace), privacy grievance contact."""
import io
import json
import os
import zipfile
from datetime import datetime, timedelta
from unittest import mock

from app import account_api, config, control, db, mailer, tenancy
from tests.saas_fixture import SaasCase


class AccountCase(SaasCase):
    def setUp(self):
        super().setUp()
        self.owner = self.make_owner()
        self.tid = self.tenant_of("owner@example.com")

    def tenant_of(self, email):
        with control.tx() as con:
            return con.execute("SELECT m.tenant_id FROM memberships m JOIN users u ON u.id=m.user_id WHERE u.email=?",
                               (email,)).fetchone()[0]

    def add_member(self, owner_client, email, name):
        r = owner_client.post("/api/people", json={"name": name, "email": email})
        self.assertEqual(r.status_code, 200, r.text)
        c = self.client("10.0.0.9")
        c.post("/api/auth/otp/request", json={"email": email})
        r = c.post("/api/auth/otp/verify", json={"email": email, "code": self.last_code(email)})
        self.assertEqual(r.status_code, 200, r.text)
        return c

    def seed_expense(self, tid, person_ids, merchant):
        with tenancy.use(tid), db.tx() as con:
            eid = con.execute("INSERT INTO expenses(source, kind, merchant, total, status) VALUES('manual','manual',?,300,'assigned')",
                              (merchant,)).lastrowid
            pid = con.execute("INSERT INTO parts(expense_id, label, amount) VALUES(?,?,300)", (eid, "p")).lastrowid
            for p in person_ids:
                con.execute("INSERT INTO allocations VALUES(?,?,100)", (pid, p))
            for p in person_ids:
                con.execute("INSERT INTO payments(person_id, amount, paid_on, note) VALUES(?,50,'2026-01-01',?)", (p, merchant))

    def person_id(self, tid, email=None, owner=False):
        with tenancy.use(tid), db.tx() as con:
            q = "SELECT id FROM people WHERE is_owner=1" if owner else "SELECT id FROM people WHERE email=?"
            return con.execute(q, () if owner else (email,)).fetchone()[0]

    def zip_of(self, r):
        self.assertEqual(r.status_code, 200, r.text)
        return zipfile.ZipFile(io.BytesIO(r.content))


class ConsentTests(SaasCase):
    def signup(self, c, email, **extra):
        return c.post("/api/auth/signup", json={"email": email, "password": "correct horse battery", "name": "N",
                                                "household": "H", **extra})

    def test_required_consent_blocks_signup_without_it(self):
        self.make_owner()
        with mock.patch.dict(os.environ, {"FLATSPLIT_ACCOUNT_CONSENT_REQUIRED": "1"}):
            c = self.client("10.0.0.5")
            self.assertEqual(self.signup(c, "a@example.com").status_code, 400)
            self.assertEqual(self.signup(c, "a@example.com", consent=True, adult=False,
                                         policy_version=account_api.POLICY_VERSION).status_code, 400)
            self.assertEqual(self.signup(c, "a@example.com", consent=True, adult=True, policy_version="old").status_code, 400)

    def test_consent_recorded_with_version_time_iphash_adult(self):
        self.make_owner()
        with mock.patch.dict(os.environ, {"FLATSPLIT_ACCOUNT_CONSENT_REQUIRED": "1"}):
            r = self.signup(self.client("10.0.0.5"), "a@example.com", consent=True, adult=True,
                            policy_version=account_api.POLICY_VERSION)
        self.assertEqual(r.status_code, 200, r.text)
        with control.tx() as con:
            row = control.latest_consent(con, "a@example.com")
            raw = [tuple(x) for x in con.execute("SELECT * FROM consents")]
        self.assertEqual(row["policy_version"], account_api.POLICY_VERSION)
        self.assertEqual(row["adult"], 1)
        self.assertTrue(row["at"])
        self.assertEqual(len(row["ip_hash"]), 32)
        blob = json.dumps(raw)
        self.assertNotIn("10.0.0.5", blob)
        self.assertNotIn("a@example.com", blob)

    def test_off_by_default_keeps_old_signup_working(self):
        self.make_owner()
        self.assertEqual(self.signup(self.client("10.0.0.5"), "b@example.com").status_code, 200)


class ExportTests(AccountCase):
    def test_owner_exports_household_member_only_own_rows(self):
        mem = self.add_member(self.owner, "mem@example.com", "Mem")
        opid = self.person_id(self.tid, owner=True)
        mpid = self.person_id(self.tid, "mem@example.com")
        self.seed_expense(self.tid, [opid, mpid], "SharedCafe")
        self.seed_expense(self.tid, [opid], "OwnerOnlyShop")
        z = self.zip_of(self.owner.get("/api/account/export"))
        self.assertIn("data.json", z.namelist())
        self.assertIn("expenses.csv", z.namelist())
        d = json.loads(z.read("data.json"))
        self.assertEqual({e["merchant"] for e in d["expenses"]}, {"SharedCafe", "OwnerOnlyShop"})
        self.assertEqual(len(d["people"]), 2)
        self.assertNotIn("pin_hash", z.read("data.json").decode())
        zm = self.zip_of(mem.get("/api/account/export"))
        dm = json.loads(zm.read("data.json"))
        self.assertEqual({e["merchant"] for e in dm["expenses"]}, {"SharedCafe"})
        self.assertEqual([p["id"] for p in dm["people"]], [mpid])
        self.assertTrue(all(a["person_id"] == mpid for a in dm["allocations"]))
        self.assertTrue(all(p["person_id"] == mpid for p in dm["payments"]))
        self.assertNotIn("OwnerOnlyShop", zm.read("data.json").decode())

    def test_cannot_name_another_household(self):
        o2 = self.make_owner("two@example.com", household="Flat B", ip="10.0.0.2")
        t2 = self.tenant_of("two@example.com")
        self.seed_expense(t2, [self.person_id(t2, owner=True)], "FlatBSecret")
        r = self.owner.get("/api/account/export", params={"tenant_id": t2, "person_id": 1})
        self.assertNotIn(b"FlatBSecret", self.zip_of(r).read("data.json"))
        self.assertEqual(self.client().get("/api/account/export").status_code, 401)

    def test_rate_limited(self):
        for _ in range(account_api.EXPORTS_PER_DAY):
            self.assertEqual(self.owner.get("/api/account/export").status_code, 200)
        self.assertEqual(self.owner.get("/api/account/export").status_code, 429)

    def test_csv_formula_cells_neutralised(self):
        self.seed_expense(self.tid, [self.person_id(self.tid, owner=True)], "=HYPERLINK(1)")
        z = self.zip_of(self.owner.get("/api/account/export"))
        self.assertNotIn("\n=HYPERLINK", z.read("expenses.csv").decode().replace(",=", ",").replace('"=', '"'))
        self.assertIn("'=HYPERLINK", z.read("expenses.csv").decode())


class DeleteTests(AccountCase):
    def expire(self, uid):
        past = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
        with control.tx() as con:
            con.execute("UPDATE deletion_requests SET purge_after=? WHERE user_id=?", (past, uid))

    def uid(self, email):
        with control.tx() as con:
            return control.get_user_by_email(con, email)["id"]

    def test_household_delete_grace_cancel_then_hard_delete(self):
        mem = self.add_member(self.owner, "mem@example.com", "Mem")
        self.assertTrue(tenancy.tenant_db(self.tid).exists())
        r = self.owner.post("/api/account/delete", json={"scope": "household", "confirm_email": "owner@example.com"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["grace_days"], 7)
        self.assertEqual(self.owner.get("/api/account/status").json()["deletion"]["scope"], "household")
        self.assertEqual(account_api.purge_due(), 0)  # still in grace
        self.assertEqual(self.owner.delete("/api/account/delete").status_code, 200)  # cancel
        self.assertIsNone(self.owner.get("/api/account/status").json()["deletion"])
        self.owner.post("/api/account/delete", json={"scope": "household", "confirm_email": "owner@example.com"})
        self.expire(self.uid("owner@example.com"))
        self.assertEqual(account_api.purge_due(), 1)
        self.assertFalse(tenancy.tenant_db(self.tid).exists())
        with control.tx() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM tenants").fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM users").fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM memberships").fetchone()[0], 0)
            log = [dict(x) for x in con.execute("SELECT * FROM deletion_log")]
        self.assertEqual(len(log), 1)
        self.assertEqual(log[0]["scope"], "household")
        blob = json.dumps(log)
        for secret in ("owner@example.com", "mem@example.com", "Flat A", "Owner A", self.tid):
            self.assertNotIn(secret, blob)
        self.assertEqual(mem.get("/api/account/status").status_code, 401)

    def test_member_delete_keeps_household_shares(self):
        mem = self.add_member(self.owner, "mem@example.com", "Mem")
        mpid = self.person_id(self.tid, "mem@example.com")
        self.seed_expense(self.tid, [self.person_id(self.tid, owner=True), mpid], "Cafe")
        r = mem.post("/api/account/delete", json={"scope": "account", "confirm_email": "mem@example.com"})
        self.assertEqual(r.status_code, 200, r.text)
        self.expire(self.uid("mem@example.com"))
        self.assertEqual(account_api.purge_due(), 1)
        self.assertTrue(tenancy.tenant_db(self.tid).exists())
        with control.tx() as con:
            self.assertIsNone(control.get_user_by_email(con, "mem@example.com"))
            self.assertIsNotNone(control.get_user_by_email(con, "owner@example.com"))
        with tenancy.use(self.tid), db.tx() as con:
            p = con.execute("SELECT * FROM people WHERE id=?", (mpid,)).fetchone()
            self.assertTrue(p["name"].startswith("Former member"))
            self.assertIsNone(p["email"])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM allocations WHERE person_id=?", (mpid,)).fetchone()[0], 1)

    def test_member_cannot_delete_household_or_wrong_email(self):
        mem = self.add_member(self.owner, "mem@example.com", "Mem")
        r = mem.post("/api/account/delete", json={"scope": "household", "confirm_email": "mem@example.com"})
        self.assertEqual(r.status_code, 403)
        r = mem.post("/api/account/delete", json={"scope": "account", "confirm_email": "owner@example.com"})
        self.assertEqual(r.status_code, 400)
        with control.tx() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM deletion_requests").fetchone()[0], 0)
        self.assertTrue(tenancy.tenant_db(self.tid).exists())

    def test_other_household_untouched_and_owner_account_scope_refused(self):
        o2 = self.make_owner("two@example.com", household="Flat B", ip="10.0.0.2")
        t2 = self.tenant_of("two@example.com")
        self.assertEqual(self.owner.post("/api/account/delete", json={"scope": "account",
                         "confirm_email": "owner@example.com"}).status_code, 409)
        self.owner.post("/api/account/delete", json={"scope": "household", "confirm_email": "owner@example.com"})
        self.expire(self.uid("owner@example.com"))
        account_api.purge_due()
        self.assertTrue(tenancy.tenant_db(t2).exists())
        self.assertEqual(o2.get("/api/account/status").status_code, 200)


class PrivacyPageTests(SaasCase):
    def test_grievance_contact_from_env(self):
        with mock.patch.dict(os.environ, {"FLATSPLIT_GRIEVANCE_EMAIL": "grievance@flatsplit.test"}):
            t = self.client().get("/privacy").text
        self.assertIn("grievance@flatsplit.test", t)
        self.assertNotIn("[privacy@your-domain]", t)
        self.assertIn("Grievance", t)
