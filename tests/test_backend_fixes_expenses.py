"""Member multi-cart edit, reject of a re-edited approved expense, idempotency-key races, docs off."""
import sqlite3
from unittest import mock

from app import control, db, ledger, server, tenancy, tenancy
from tests.test_member_expenses import BODY, MemberExpenseCase


class MemberFixTests(MemberExpenseCase):
    def test_member_cannot_patch_total_of_multi_cart_expense(self):
        a, m, mid, oid = self.setup_flat()
        eid = m.post("/api/my/expenses", json=BODY).json()["id"]
        with control.tx() as c:
            tid = c.execute("SELECT tenant_id FROM memberships LIMIT 1").fetchone()[0]
        with tenancy.use(tid), db.tx() as con:  # the owner split it into two carts
            con.execute("INSERT INTO parts(expense_id, label, amount, subtotal, position) VALUES(?, 'b', 0, 0, 2)", (eid,))
        r = m.patch(f"/api/my/expenses/{eid}", json={"total": 100})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("multi-cart", r.text)

    def test_reject_of_re_edit_restores_approved_version(self):
        a, m, mid, oid = self.setup_flat()
        e = m.post("/api/my/expenses", json=BODY).json()  # approval off: assigned
        eid = e["id"]
        before = a.get("/api/settle-up").json()["plan"]
        a.post("/api/setup/settings", json={"member_expense_approval": True})
        r = m.patch(f"/api/my/expenses/{eid}", json={"total": 100, "merchant": "Changed"})
        self.assertEqual(r.json()["status"], "pending")
        self.assertEqual(a.post(f"/api/expenses/{eid}/reject").status_code, 200)
        d = a.get(f"/api/expenses/{eid}")
        self.assertEqual(d.status_code, 200)
        self.assertEqual(d.json()["total"], 90000)
        self.assertEqual(d.json()["merchant"], BODY["merchant"])
        self.assertEqual(d.json()["status"], "assigned")
        self.assertNotIn("approved_snapshot", d.json())
        self.assertEqual(a.get("/api/settle-up").json()["plan"], before)

    def test_approve_clears_snapshot_so_later_reject_of_new_edit_restores_new_version(self):
        a, m, mid, oid = self.setup_flat()
        eid = m.post("/api/my/expenses", json=BODY).json()["id"]
        a.post("/api/setup/settings", json={"member_expense_approval": True})
        m.patch(f"/api/my/expenses/{eid}", json={"total": 100})
        self.assertEqual(a.post(f"/api/expenses/{eid}/approve").status_code, 200)
        m.patch(f"/api/my/expenses/{eid}", json={"total": 200})
        a.post(f"/api/expenses/{eid}/reject")
        self.assertEqual(a.get(f"/api/expenses/{eid}").json()["total"], 10000)

    def test_reject_of_never_approved_still_deletes(self):
        a, m, mid, oid = self.setup_flat()
        a.post("/api/setup/settings", json={"member_expense_approval": True})
        eid = m.post("/api/my/expenses", json=BODY).json()["id"]
        m.patch(f"/api/my/expenses/{eid}", json={"total": 100})  # a re-edit of a pending one: still never approved
        a.post(f"/api/expenses/{eid}/reject")
        self.assertEqual(a.get(f"/api/expenses/{eid}").status_code, 404)


def _race(real):
    """Wrap create_expense so a rival request commits the same client_key first (the select already missed)."""
    def wrapped(con, rec, *a, **kw):
        with db.tx() as other:
            other.execute("INSERT INTO expenses(source, kind, merchant, total, status, client_key) "
                          "VALUES('manual','manual','first',100,'assigned',?)", (rec["client_key"],))
        return real(con, rec, *a, **kw)
    return wrapped


class KeyRaceTests(MemberExpenseCase):
    def test_owner_expense_key_race_returns_existing_not_500(self):
        a = self.make_owner()
        with mock.patch.object(ledger, "create_expense", _race(ledger.create_expense)):
            r = a.post("/api/expenses", json={**BODY, "parts": [], "client_key": "k1"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["duplicate"])
        self.assertEqual(r.json()["merchant"], "first")

    def test_member_expense_key_race_returns_existing_not_500(self):
        a, m, mid, oid = self.setup_flat()
        real = ledger.create_expense

        def wrapped(con, rec, *x, **kw):
            with db.tx() as other:
                other.execute("INSERT INTO expenses(source, kind, merchant, total, status, client_key, created_by) "
                              "VALUES('manual','manual','first',100,'assigned',?,?)", (rec["client_key"], mid))
            return real(con, rec, *x, **kw)
        with mock.patch.object(ledger, "create_expense", wrapped):
            r = m.post("/api/my/expenses", json={**BODY, "client_key": "k2"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["duplicate"])

    def test_payment_key_race_returns_duplicate(self):
        a, m, mid, oid = self.setup_flat()

        def collide(con, from_id, to_id, amount, paid_on, note="", client_key=None, who=None):
            with db.tx() as other:  # a rival request committed this key between our select and our insert
                other.execute("INSERT INTO payments(person_id, amount, paid_on, note, client_key) VALUES(?,100,'2026-12-01','x',?)",
                              (mid, client_key))
            raise sqlite3.IntegrityError("UNIQUE constraint failed: payments.client_key")
        with mock.patch.object(ledger, "record_payment", collide):
            r = a.post("/api/payments", json={"person_id": mid, "to_person_id": oid, "amount": 5,
                                              "paid_on": "2026-12-02", "client_key": "pk"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["duplicate"])


class DocsOffTests(MemberExpenseCase):
    def test_openapi_and_docs_not_served(self):
        c = self.client()
        for path in ("/openapi.json", "/docs", "/redoc"):
            self.assertEqual(c.get(path).status_code, 404, path)
        self.assertIsNone(server.app.openapi_url)
