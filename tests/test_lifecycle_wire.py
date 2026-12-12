"""Lane L: the extractor (Lane H) wired to the lifecycle linker (Lane K). lifecycle.py is the one owner of refund
netting; these tests prove a refund is applied exactly once, the worker sweeps daily, and the review API is
owner-only and tenant-scoped. All data is synthetic."""
import shutil
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from app import config, control, db, ledger, lifecycle as L, sync, tenancy, worker
from tests.saas_fixture import SaasCase


def mail(n, sender, subject, text, at):
    return {"id": f"wire-{n}", "sender": sender, "subject": subject, "html": "", "text": text, "labels": [],
            "attachments": [], "internal_ms": int(datetime.fromisoformat(at).timestamp() * 1000)}


BOOKING = ("MakeMyTrip <noreply@makemytrip.com>", "Your booking is confirmed - Booking ID NF2611001122",
           "Hotel booking confirmed. Booking ID NF2611001122. Total amount paid: Rs. 5,000.00", "2026-11-05T10:00+05:30")
MERCHANT_REFUND = ("MakeMyTrip <noreply@makemytrip.com>", "Refund processed for Booking ID NF2611001122",
                   "We have processed a refund of Rs. 2,000.00 for booking NF2611001122 to your original payment method.",
                   "2026-11-10T10:00+05:30")
BANK_CREDIT = ("alerts@hdfcbank.net", "Alert : Update on your HDFC Bank Credit Card",
               "Rs.2000.00 has been refunded to your HDFC Bank Credit Card ending 1111 by MAKEMYTRIP on 11-11-26.",
               "2026-11-11T09:00+05:30")


class DbCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fs_wire_"))
        self.saved = config.DB_PATH
        config.DB_PATH = self.tmp / "t.db"
        db.init()
        self.addCleanup(self._restore)

    def _restore(self):
        config.DB_PATH = self.saved
        shutil.rmtree(self.tmp, True)

    def ingest(self, *mails):
        stats = {"created": 0, "ignored": 0, "amount": 0}
        for i, (sender, subject, text, at) in enumerate(mails):
            with db.tx() as con:
                m = mail(f"{i}-{subject[:12]}", sender, subject, text, at)
                sync.ingest(con, m, m["id"], "wire@example.test", None, None, stats, lambda *a: None)


class RefundAppliedOnce(DbCase):
    def check_once(self, *order):
        self.ingest(BOOKING, *order)
        with db.tx() as con:
            e = con.execute("SELECT * FROM expenses WHERE merchant='MakeMyTrip'").fetchone()
            self.assertEqual(e["total"], 300000)  # 5,000 - 2,000 once (twice would be 1,000)
            self.assertEqual(sum(r[0] for r in con.execute("SELECT amount FROM parts WHERE expense_id=?", (e["id"],))),
                             300000)
            lc = con.execute("SELECT * FROM lifecycles WHERE expense_id=?", (e["id"],)).fetchone()
            self.assertEqual((lc["charged"], lc["refunded"], lc["net"]), (500000, 200000, 300000))
            self.assertEqual(con.execute("SELECT COUNT(*) FROM lifecycle_events WHERE lifecycle_id=? AND event_type="
                                         "'refunded'", (lc["id"],)).fetchone()[0], 2)  # both notices linked ...
            refunds = con.execute("SELECT amount FROM lifecycle_adjustments WHERE lifecycle_id=? AND kind='refund'",
                                  (lc["id"],)).fetchall()
            self.assertEqual([r[0] for r in refunds], [-200000])  # ... but counted once
            self.assertEqual(ledger.expense_detail(con, e["id"])["total"], L.expense_net(con, e["id"]))
            self.assertEqual(ledger.expense_detail(con, e["id"])["gross_total"], 500000)
            ins = [r["status"] for r in con.execute("SELECT status FROM txns WHERE direction='in' ORDER BY id")]
            self.assertEqual(sorted(ins), ["duplicate", "excluded"])  # no income from the refund either
            self.assertFalse(hasattr(ledger, "apply_refund"))  # the old direct path is gone

    def test_merchant_mail_then_bank_credit(self):
        self.check_once(MERCHANT_REFUND, BANK_CREDIT)

    def test_bank_credit_then_merchant_mail(self):
        self.check_once(BANK_CREDIT, MERCHANT_REFUND)

    def test_same_mail_twice_is_idempotent(self):
        self.ingest(BOOKING)
        with db.tx() as con:
            m = mail("again", *MERCHANT_REFUND[:3], MERCHANT_REFUND[3])
            from app import lifecycle_wire
            for _ in range(2):
                lifecycle_wire.on_money(con, {"direction": "in", "effect": "refund", "total": 200000,
                                              "merchant": "MakeMyTrip", "occurred_at": MERCHANT_REFUND[3],
                                              "parser": "rule:merchant_refund", "order_ref": "NF2611001122"},
                                        {"event_type": "refunded", "order_ref": "NF2611001122"}, msg_id=m["id"])
            self.assertEqual(con.execute("SELECT total FROM expenses WHERE merchant='MakeMyTrip'").fetchone()[0], 300000)


class DailySweep(DbCase):
    def test_sweep_runs_once_per_interval_and_flags_overdue(self):
        self.ingest(BOOKING, ("MakeMyTrip <noreply@makemytrip.com>", "Booking ID NF2611001122 cancelled",
                              "Your booking NF2611001122 has been cancelled. A refund of Rs. 5,000.00 has been initiated.",
                              "2026-11-06T10:00+05:30"))
        seen = {}
        first = worker.sweep_due(None, seen, say=lambda *a: None)
        self.assertEqual(len(first), 1)  # expected by 2026-11-20, long past
        self.assertIsNone(worker.sweep_due(None, seen, say=lambda *a: None))  # not due again until tomorrow
        with db.tx() as con:
            lc = con.execute("SELECT state, flag FROM lifecycles").fetchone()
            self.assertEqual((lc["state"], lc["flag"]), ("refund_overdue", "refund_not_received"))

    def test_worker_main_loop_calls_sweep(self):
        self.assertIn("sweep_due(tid, last_sweep, say)", Path(worker.__file__).read_text())


class ReviewApi(SaasCase):
    def _seed_review(self, household):
        with control.tx() as c:
            tid = c.execute("SELECT id FROM tenants WHERE name=?", (household,)).fetchone()[0]
        with tenancy.use(tid), db.tx() as con:
            r = L.ingest(con, L.Event(event_type="refunded", occurred_at="2026-11-10T10:00",
                                      merchant="<img src=x onerror=alert(1)>", amount=69900), today=date(2026, 11, 10))
            return con.execute("SELECT id FROM lifecycle_reviews WHERE event_id=?", (r.event_id,)).fetchone()[0]

    def test_owner_only_and_tenant_scoped(self):
        a = self.make_owner()
        b = self.make_owner("b@example.com", name="Owner B", household="Flat B", ip="10.0.0.2")
        rid = self._seed_review("Flat A")
        got = a.get("/api/lifecycle/reviews")
        self.assertEqual(got.status_code, 200, got.text)
        self.assertEqual([r["id"] for r in got.json()["reviews"]], [rid])
        self.assertEqual(got.json()["reviews"][0]["event"]["merchant"], "<img src=x onerror=alert(1)>")  # JSON, UI escapes
        self.assertEqual(b.get("/api/lifecycle/reviews").json()["reviews"], [])  # other household sees nothing
        self.assertEqual(b.post(f"/api/lifecycle/reviews/{rid}/resolve", json={"accept": True}).status_code, 404)
        anon = self.client("10.0.0.9")
        self.assertEqual(anon.get("/api/lifecycle/reviews").status_code, 401)
        # a flatmate (not the owner) is refused
        a.post("/api/people", json={"name": "Kiran", "email": "kiran@example.com"})
        k = self.client("10.7.0.3")
        k.post("/api/auth/otp/request", json={"email": "kiran@example.com"})
        k.post("/api/auth/otp/verify", json={"email": "kiran@example.com", "code": self.last_code("kiran@example.com")})
        self.assertEqual(k.get("/api/lifecycle/reviews").status_code, 403)
        self.assertEqual(k.post(f"/api/lifecycle/reviews/{rid}/resolve", json={"accept": True}).status_code, 403)
        r = a.post(f"/api/lifecycle/reviews/{rid}/resolve", json={"accept": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["reviews"], [])
        self.assertEqual(a.post(f"/api/lifecycle/reviews/{rid}/resolve", json={"accept": True}).status_code, 404)


class ReviewUi(unittest.TestCase):
    def test_ui_uses_text_only_sinks(self):
        js = (config.ROOT / "static" / "lifecycle-review.js").read_text()
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("insertAdjacentHTML", js)
        self.assertIn("textContent", js)
        html = (config.ROOT / "static" / "index.html").read_text()
        self.assertIn("/static/lifecycle-review.js", html)
        self.assertIn('id="lc-review-root"', html)
