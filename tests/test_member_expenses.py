"""T-0595: a flatmate (role member) adds, edits and deletes their own expenses; the member is the payer."""
from unittest import mock

from tests.test_modules import ModuleCase

BODY = {"merchant": "Gas cylinder", "total": 900, "occurred_at": "2026-12-01", "category": "Utilities"}


class MemberExpenseCase(ModuleCase):
    def join(self, owner, email="pal@example.com", ip="10.0.0.30", **kw):
        r = owner.post("/api/people", json={"name": "Pal", "email": email, **kw})
        self.assertEqual(r.status_code, 200, r.text)
        m = self.client(ip)
        m.post("/api/auth/otp/request", json={"email": email})
        r = m.post("/api/auth/otp/verify", json={"email": email, "code": self.last_code(email)})
        self.assertEqual(r.status_code, 200, r.text)
        return m

    def setup_flat(self):
        a = self.make_owner()
        m = self.join(a)
        return a, m, m.get("/api/me").json()["id"], a.get("/api/me").json()["id"]


class MemberAddTests(MemberExpenseCase):
    def test_member_adds_and_is_payer_with_equal_split(self):
        a, m, mid, oid = self.setup_flat()
        r = m.post("/api/my/expenses", json=BODY)
        self.assertEqual(r.status_code, 200, r.text)
        e = r.json()
        self.assertEqual(e["paid_by"], mid)
        self.assertEqual(e["created_by"], mid)
        self.assertEqual(e["status"], "assigned")
        self.assertEqual(sorted(int(k) for k in e["parts"][0]["allocations"]), sorted([mid, oid]))
        plan = a.get("/api/settle-up").json()["plan"]
        self.assertEqual([(t["from"], t["to"], t["amount"]) for t in plan], [(oid, mid, 45000)])

    def test_member_cannot_edit_or_delete_owners_expense(self):
        a, m, mid, oid = self.setup_flat()
        eid = a.post("/api/expenses", json={**BODY, "parts": []}).json()["id"]
        self.assertEqual(m.patch(f"/api/my/expenses/{eid}", json={"total": 1}).status_code, 403)
        self.assertEqual(m.delete(f"/api/my/expenses/{eid}").status_code, 403)

    def test_member_edits_and_deletes_own_owner_edits_all(self):
        a, m, mid, oid = self.setup_flat()
        eid = m.post("/api/my/expenses", json=BODY).json()["id"]
        r = m.patch(f"/api/my/expenses/{eid}", json={"total": 600, "merchant": "Gas"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["total"], 60000)
        self.assertEqual(sum(r.json()["parts"][0]["allocations"].values()), 60000)
        self.assertEqual(a.patch(f"/api/my/expenses/{eid}", json={"total": 500}).json()["total"], 50000)
        self.assertEqual(m.delete(f"/api/my/expenses/{eid}").status_code, 200)
        self.assertEqual(a.get(f"/api/expenses/{eid}").status_code, 404)

    def test_nebula_only_member_refused(self):
        a = self.make_owner()
        m = self.join(a, modules=["nebula"])
        self.assertEqual(m.post("/api/my/expenses", json=BODY).status_code, 403)

    def test_cross_tenant_write_refused(self):
        a, m, mid, oid = self.setup_flat()
        eid = m.post("/api/my/expenses", json=BODY).json()["id"]
        b = self.make_owner("b@example.com", name="Owner B", household="Flat B", ip="10.0.0.2")
        self.assertEqual(b.get(f"/api/expenses/{eid}").status_code, 404)
        self.assertEqual(b.get("/api/settle-up").json()["plan"], [])
        # the id exists in A's flat only: B's editor can't reach it, and B's members land in B's flat
        self.assertEqual(b.delete(f"/api/my/expenses/{eid}").status_code, 404)
        self.assertEqual(m.get(f"/api/expenses/{eid}").status_code, 403)  # a member can't read the owner list

    def test_person_in_split_must_be_in_household(self):
        a, m, mid, oid = self.setup_flat()
        r = m.post("/api/my/expenses", json={**BODY, "people": [mid, 9999]})
        self.assertEqual(r.status_code, 400)

    def test_throttle(self):
        a, m, mid, oid = self.setup_flat()
        from app import quota
        with mock.patch.dict(quota.THROTTLES, {"member_expense": (2, 3600)}):
            codes = [m.post("/api/my/expenses", json=BODY).status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])


class ApprovalTests(MemberExpenseCase):
    def test_approval_on_goes_pending_then_owner_approves(self):
        a, m, mid, oid = self.setup_flat()
        self.assertEqual(a.post("/api/setup/settings", json={"member_expense_approval": True}).status_code, 200)
        self.assertEqual(m.post("/api/setup/settings", json={"member_expense_approval": False}).status_code, 403)
        e = m.post("/api/my/expenses", json=BODY).json()
        self.assertEqual(e["status"], "pending")
        self.assertEqual(a.get("/api/settle-up").json()["plan"], [])  # not counted yet
        self.assertEqual(m.post(f"/api/expenses/{e['id']}/approve").status_code, 403)
        r = a.post(f"/api/expenses/{e['id']}/approve")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "assigned")
        self.assertEqual(len(a.get("/api/settle-up").json()["plan"]), 1)

    def test_member_edit_after_approval_goes_back_to_pending(self):
        a, m, mid, oid = self.setup_flat()
        e = m.post("/api/my/expenses", json=BODY).json()  # approval off: assigned
        a.post("/api/setup/settings", json={"member_expense_approval": True})
        self.assertEqual(m.patch(f"/api/my/expenses/{e['id']}", json={"total": 100}).json()["status"], "pending")

    def test_owner_rejects_pending(self):
        a, m, mid, oid = self.setup_flat()
        a.post("/api/setup/settings", json={"member_expense_approval": True})
        e = m.post("/api/my/expenses", json=BODY).json()
        self.assertEqual(a.post(f"/api/expenses/{e['id']}/reject").status_code, 200)
        self.assertEqual(a.get(f"/api/expenses/{e['id']}").status_code, 404)


class AuditFixTests(MemberExpenseCase):
    def _combined(self, a, m):
        e1 = m.post("/api/my/expenses", json=BODY).json()["id"]
        e2 = a.post("/api/expenses", json={**BODY, "parts": []}).json()["id"]
        r = a.post("/api/expenses/combine", json={"ids": [e1, e2]})
        self.assertEqual(r.status_code, 200, r.text)
        return e1

    def test_member_cannot_edit_or_delete_merged_expense(self):
        a, m, mid, oid = self.setup_flat()
        e1 = self._combined(a, m)
        self.assertEqual(m.patch(f"/api/my/expenses/{e1}", json={"total": 1}).status_code, 400)
        self.assertEqual(m.delete(f"/api/my/expenses/{e1}").status_code, 400)

    def test_member_edit_of_ignored_expense_refused_and_stays_ignored(self):
        a, m, mid, oid = self.setup_flat()
        eid = m.post("/api/my/expenses", json=BODY).json()["id"]
        a.patch(f"/api/expenses/{eid}", json={"status": "ignored"})
        a.post("/api/setup/settings", json={"member_expense_approval": True})
        self.assertEqual(m.patch(f"/api/my/expenses/{eid}", json={"total": 1}).status_code, 400)
        self.assertEqual(a.get(f"/api/expenses/{eid}").json()["status"], "ignored")

    def test_pending_not_in_stats_spent_or_nebula(self):
        a, m, mid, oid = self.setup_flat()
        a.post("/api/setup/settings", json={"member_expense_approval": True})
        e = m.post("/api/my/expenses", json=BODY).json()
        st = a.get("/api/expenses-stats?month=2026-12").json()
        self.assertEqual(st["total"], 0)
        from app import control, db, money, tenancy
        with control.tx() as c:
            tid = c.execute("SELECT tenant_id FROM memberships WHERE person_id=? ", (mid,)).fetchone()[0]
        tok = tenancy.set_current(tid)
        try:
            with db.tx() as con:
                money.backfill(con)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM txns WHERE expense_id=?", (e["id"],)).fetchone()[0], 0)
        finally:
            tenancy.reset(tok)

    def _txns(self, mid, eid):
        from app import control, db, money, tenancy
        with control.tx() as c:
            tid = c.execute("SELECT tenant_id FROM memberships WHERE person_id=? ", (mid,)).fetchone()[0]
        tok = tenancy.set_current(tid)
        try:
            with db.tx() as con:
                money.backfill(con)
                return [dict(r) for r in money.lines(con) if r["expense_id"] == eid], \
                    con.execute("SELECT COUNT(*) FROM txns WHERE expense_id=?", (eid,)).fetchone()[0]
        finally:
            tenancy.reset(tok)

    def test_pending_member_expense_has_no_txn(self):
        a, m, mid, oid = self.setup_flat()
        a.post("/api/setup/settings", json={"member_expense_approval": True})
        e = m.post("/api/my/expenses", json=BODY).json()
        self.assertEqual(self._txns(mid, e["id"]), ([], 0))
        self.assertNotIn("Gas cylinder", a.get("/api/money/txns?month=all").text)

    def test_approved_member_expense_one_txn_cost_is_owner_share_cash_zero(self):
        a, m, mid, oid = self.setup_flat()
        a.post("/api/setup/settings", json={"member_expense_approval": True})
        e = m.post("/api/my/expenses", json=BODY).json()
        self.assertEqual(a.post(f"/api/expenses/{e['id']}/approve").status_code, 200)
        lines, n = self._txns(mid, e["id"])  # backfill ran too: still exactly one
        self.assertEqual(n, 1)
        self.assertEqual((lines[0]["cost"], lines[0]["cash"]), (45000, 0))

    def test_duplicate_client_key_is_409_not_500(self):
        a, m, mid, oid = self.setup_flat()
        a.post("/api/expenses", json={**BODY, "parts": [], "client_key": "k1"})
        r = m.post("/api/my/expenses", json={**BODY, "client_key": "k1"})
        self.assertEqual(r.status_code, 409)

    def test_input_limits(self):
        a, m, mid, oid = self.setup_flat()
        self.assertEqual(m.post("/api/my/expenses", json={**BODY, "merchant": "x" * 201}).status_code, 422)
        self.assertEqual(m.post("/api/my/expenses", json={**BODY, "note": "x" * 1001}).status_code, 422)
        self.assertEqual(m.post("/api/my/expenses", json={**BODY, "category": "Bogus"}).status_code, 400)
        self.assertEqual(m.post("/api/my/expenses", json={**BODY, "total": 1_000_001}).status_code, 422)

    def test_delete_is_throttled(self):
        a, m, mid, oid = self.setup_flat()
        from app import quota
        with mock.patch.dict(quota.THROTTLES, {"member_expense": (2, 3600)}):
            ids = [m.post("/api/my/expenses", json=BODY).json()["id"] for _ in range(2)]
            self.assertEqual(m.delete(f"/api/my/expenses/{ids[0]}").status_code, 429)

    def test_my_lists_own_pending_and_owner_pending_count(self):
        a, m, mid, oid = self.setup_flat()
        a.post("/api/setup/settings", json={"member_expense_approval": True})
        e = m.post("/api/my/expenses", json=BODY).json()
        mine = m.get("/api/my").json()["my_expenses"]
        self.assertEqual([(x["id"], x["status"]) for x in mine], [(e["id"], "pending")])
        self.assertEqual(a.get("/api/expenses?status=pending").json()[0]["id"], e["id"])
        self.assertEqual(a.get("/api/world").json()["pending_approval"], 1)
