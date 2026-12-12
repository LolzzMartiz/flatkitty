"""Plans and module invites: migration, 403 on disabled modules, bootstrap, limits, no escalation, isolation."""
import sqlite3
from unittest import mock

from app import config, control, modules, quota
from tests.saas_fixture import SaasCase

OP = "op@example.com"


class ModuleCase(SaasCase):
    def operator(self):
        c = self.make_owner(OP, name="Op", household="Op HQ", ip="10.0.0.9")
        return c

    def invite_nebula(self, email="neb@example.com", op=None, **kw):
        patches = [mock.patch.object(config, "OPERATOR_ADMIN", True), mock.patch.object(config, "OPERATOR_EMAIL", OP)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        op = op or self.operator()
        r = op.post("/api/operator/invites", json={"email": email, "plan": "nebula-only", **kw})
        self.assertEqual(r.status_code, 200, r.text)
        c = self.client("10.0.0.20")
        self.assertEqual(c.post("/api/auth/otp/request", json={"email": email}).status_code, 200)
        r = c.post("/api/auth/otp/verify", json={"email": email, "code": self.last_code(email)})
        self.assertEqual(r.status_code, 200, r.text)
        return c


class MigrationTests(ModuleCase):
    def test_existing_tenants_stay_full(self):
        # a control DB from before this feature: no plan columns
        con = sqlite3.connect(config.CONTROL_DB_PATH)
        for t, cols in (("tenants", ("plan", "modules", "limits")), ("memberships", ("modules",)),
                        ("invites", ("plan", "modules", "household"))):
            for col in cols:
                con.execute(f"ALTER TABLE {t} DROP COLUMN {col}")
        con.execute("INSERT INTO tenants(id, name, created, inbound_token) VALUES('oldtenant0001', 'Old', 'x', 'tok')")
        con.commit(); con.close()
        control.init(); control.init()  # twice: idempotent
        with control.tx() as c:
            e = modules.tenant_entitlements(c, "oldtenant0001")
        self.assertEqual(e, {"plan": "full", "modules": list(modules.ALL), "limits": {}})

    def test_new_household_default_is_full_and_me_lists_all(self):
        a = self.make_owner()
        me = a.get("/api/me").json()
        self.assertEqual(me["modules"], list(modules.ALL))
        self.assertEqual(me["plan"], "full")
        self.assertEqual(a.get("/api/expenses?month=2026-11").status_code, 200)
        self.assertEqual(a.get("/api/money/summary").status_code, 200)
        self.assertEqual(quota.usage(next(iter(self._tids())))["limits"]["mails"], quota.MAILS_PER_DAY)

    def _tids(self):
        with control.tx() as c:
            return [r[0] for r in c.execute("SELECT id FROM tenants")]


class NebulaOnlyTests(ModuleCase):
    def test_gate_403_and_200(self):
        n = self.invite_nebula()
        for path in ("/api/expenses?month=2026-11", "/api/summary", "/api/world", "/api/settle-up", "/api/recurring",
                     "/api/audit?range_from=2026-11-01&range_to=2026-11-02"):
            r = n.get(path)
            self.assertEqual(r.status_code, 403, path)
            self.assertIn("isn't included", r.json()["detail"])
        self.assertEqual(n.post("/api/expenses", json={"merchant": "x", "total": 5, "parts": []}).status_code, 403)
        self.assertEqual(n.post("/api/assistant", json={"text": "hi"}).status_code, 403)
        self.assertEqual(n.get("/api/money/summary").status_code, 200)
        self.assertEqual(n.get("/api/money/txns").status_code, 200)
        self.assertEqual(n.get("/api/household").status_code, 200)  # core stays

    def test_bootstrap_and_me_list_only_nebula(self):
        n = self.invite_nebula()
        self.assertEqual(n.get("/api/me").json()["modules"], ["nebula"])
        b = n.get("/api/bootstrap").json()
        self.assertEqual(b["modules"], ["nebula"])
        self.assertEqual(b["plan"], "nebula-only")
        self.assertEqual(self.client("10.0.0.77").get("/api/bootstrap").json().get("modules"), None)  # no names or plan pre-login

    def test_limits_enforced(self):
        n = self.invite_nebula()
        with control.tx() as c:
            tid = c.execute("SELECT id FROM tenants WHERE plan='nebula-only'").fetchone()[0]
            self.assertEqual(quota.limits(c, tid)["mails"], 50)
            modules.set_tenant_plan(c, tid, "nebula-only", None, {"mails": 2, "llm": 1})
            self.assertEqual(quota.limits(c, tid)["mails"], 2)
            quota.charge_inbound(c, tid, 10); quota.charge_inbound(c, tid, 10)
            with self.assertRaises(Exception) as cm:
                quota.charge_inbound(c, tid, 10)
            self.assertEqual(cm.exception.status_code, 429)
        self.assertTrue(quota.charge_llm(tid))
        self.assertFalse(quota.charge_llm(tid))  # 1 call/day on this plan
        self.assertEqual(quota.usage(tid)["limits"]["llm"], 1)

    def test_owner_cannot_escalate(self):
        n = self.invite_nebula()
        r = n.post("/api/people", json={"name": "Pal", "email": "pal@example.com", "modules": ["flatsplit"]})
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual([p["name"] for p in n.get("/api/household").json()["people"]], ["neb"])  # nothing was created
        self.assertEqual(n.post("/api/people", json={"name": "Pal", "email": "pal@example.com"}).status_code, 200)
        with control.tx() as c:
            inv = c.execute("SELECT * FROM invites WHERE email='pal@example.com'").fetchone()
        self.assertIsNone(inv["modules"])  # inherits the household: still nebula only via the tenant
        # a plan change is operator-only: for a household owner the endpoint doesn't exist
        r = n.patch("/api/operator/households/abcdefgh12345678/plan", json={"plan": "full"})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(n.post("/api/operator/invites", json={"email": "z@example.com", "plan": "full"}).status_code, 404)
        self.assertEqual(n.get("/api/me").json()["modules"], ["nebula"])

    def test_owner_can_narrow_a_full_household_invite(self):
        a = self.make_owner()
        r = a.post("/api/people", json={"name": "Pal", "email": "pal@example.com", "modules": ["nebula"]})
        self.assertEqual(r.status_code, 200, r.text)
        p = self.client("10.0.0.30")
        p.post("/api/auth/otp/request", json={"email": "pal@example.com"})
        self.assertEqual(p.post("/api/auth/otp/verify", json={"email": "pal@example.com",
                                                              "code": self.last_code("pal@example.com")}).status_code, 200)
        self.assertEqual(p.get("/api/me").json()["modules"], ["nebula"])
        self.assertEqual(p.get("/api/my").status_code, 403)
        self.assertEqual(a.get("/api/me").json()["modules"], list(modules.ALL))
        self.assertEqual(a.post("/api/people", json={"name": "Q", "modules": ["bogus"]}).status_code, 400)

    def test_operator_changes_plan_and_unknown_module_rejected(self):
        n = self.invite_nebula()
        op = self.client("10.0.0.9")
        op.post("/api/auth/login", json={"email": OP, "password": "correct horse battery"})
        with control.tx() as c:
            tid = c.execute("SELECT id FROM tenants WHERE plan='nebula-only'").fetchone()[0]
        self.assertEqual(op.patch(f"/api/operator/households/{tid}/plan", json={"plan": "nope"}).status_code, 400)
        self.assertEqual(op.patch(f"/api/operator/households/{tid}/plan",
                                  json={"plan": "nebula-only", "modules": ["nebula", "bogus"]}).status_code, 400)
        r = op.patch(f"/api/operator/households/{tid}/plan", json={"plan": "nebula-only", "modules": ["nebula", "recurring"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(n.get("/api/me").json()["modules"], ["nebula", "recurring"])
        self.assertEqual(op.patch(f"/api/operator/households/{tid}/plan", json={"plan": "full"}).status_code, 200)
        self.assertEqual(n.get("/api/expenses?month=2026-11").status_code, 200)

    def test_tenant_isolation_holds(self):
        n = self.invite_nebula()
        a = self.make_owner("a@example.com", name="Owner A", household="Flat A", ip="10.0.0.5")
        self.assertEqual(a.post("/api/expenses", json={"merchant": "Groceries A", "category": "Groceries",
                                                       "occurred_at": "2026-11-20T10:00", "total": 450,
                                                       "parts": []}).status_code, 200)
        self.assertEqual(a.get("/api/expenses?month=2026-11").status_code, 200)  # full tenant unaffected
        self.assertEqual(n.get("/api/expenses?month=2026-11").status_code, 403)
        names = [p["name"] for p in a.get("/api/household").json()["people"]]
        self.assertNotIn("neb", names)

    def test_sms_module_and_registry_paths(self):
        self.assertEqual(modules.module_for_path("/api/money/txns/3"), "nebula")
        self.assertEqual(modules.module_for_path("/api/people/4/statement"), "flatsplit")
        self.assertIsNone(modules.module_for_path("/api/people"))
        self.assertIsNone(modules.module_for_path("/api/setup/status"))
        self.assertEqual(modules.module_for_path("/api/household/sms"), "sms")
        n = self.invite_nebula()
        self.assertEqual(n.post("/api/household/sms").status_code, 403)
