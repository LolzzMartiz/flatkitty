"""Extraction accuracy regressions: templates, Sort-with-AI guard and later fixes.
Synthetic data only."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import config, db, extract, money, server


def msg(sender, subject, text, date="2026-11-22T13:06+05:30"):
    from datetime import datetime
    return {"id": "m", "sender": sender, "subject": subject, "html": "", "text": text, "labels": [], "attachments": [],
            "internal_ms": int(datetime.fromisoformat(date).timestamp() * 1000)}


class DbCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fs_lane_h_"))
        self.saved = config.DB_PATH
        config.DB_PATH = self.tmp / "t.db"
        db.init()
        self.addCleanup(self._restore)

    def _restore(self):
        config.DB_PATH = self.saved
        shutil.rmtree(self.tmp, True)


class NewTemplates(unittest.TestCase):
    def test_hdfc_noticed_template(self):
        r = extract.extract(msg("alerts@hdfcbank.bank.in", "We noticed a transaction on your Credit Card",
                                "We noticed a transaction on your HDFC Bank Credit Card ending 1111. Amount: Rs. 450.00 "
                                "Merchant: SWIGGY Date: 22-11-2026 13:05:11"))
        self.assertEqual((r["total"], r["merchant"], r["payment_method"]), (45000, "Swiggy", "Credit card"))
        self.assertIn("1111", r["instrument"])

    def test_tolerant_reader_ignores_limit_and_credits(self):
        r = extract.extract(msg("onlinesbicard@sbicard.com", "Transaction Alert from SBI Card",
                                "Available limit INR 95,000.00. Transaction of INR 3,200.00 at BIGBASKET on your SBI Card "
                                "ending with 4444 on 01 Dec 2026.", "2026-12-01T15:53+05:30"))
        self.assertEqual(r["total"], 320000)
        r = extract.extract(msg("onlinesbicard@sbicard.com", "Transaction Alert from SBI Card",
                                "Rs 300.00 credited to your SBI Card ending 4444 at AMAZON on 01/12/26."))
        self.assertIn("skip", r)

    def test_body_date_used_when_alert_is_late(self):
        r = extract.extract(msg("alerts@yesbank.in", "Debit alert", "Rs 410.00 debited from A/c XX7788 to SHARMA SWEETS on 13-11-26.",
                                "2026-11-15T08:00+05:30"))
        self.assertTrue(r["occurred_at"].startswith("2026-11-13T12:00"))
        r = extract.extract(msg("alerts@yesbank.in", "Debit alert", "Rs 410.00 debited from A/c XX7788 to SHARMA SWEETS on 13-01-26.",
                                "2026-11-15T08:00+05:30"))  # implausible (10 months old): keep the email time
        self.assertTrue(r["occurred_at"].startswith("2026-11-15"))

    def test_foreign_currency_goes_to_review(self):
        r = extract.extract(msg("alerts@hdfcbank.net", "Alert", "USD 12.00 has been debited from your HDFC Bank Credit Card "
                                "ending 1111 towards NETFLIX.COM on 05 Nov, 2026"))
        self.assertEqual((r["currency"], r["total"], r["review"]), ("USD", 1200, True))


class DriftDetector(DbCase):
    def test_flags_bank_with_many_unread_alerts(self):
        with db.tx() as con:
            for i in range(3):
                con.execute("INSERT INTO emails(msg_id, received_at, sender, status, detail) VALUES(?,?,?,?,?)",
                            (f"x{i}", "2026-11-23T10:00+05:30", "alerts@hdfcbank.bank.in", "ignored",
                             "bank email without a recognised debit or credit"))
            self.assertEqual(money.template_drift(con, "2026-11-22"), [{"domain": "hdfcbank.bank.in", "count": 3}])
            self.assertEqual(money.template_drift(con, "2026-11-24"), [])


class SortWithAiGuard(DbCase):
    def test_mirror_never_moved_to_not_spending(self):
        with db.tx() as con:
            con.execute("INSERT INTO expenses(id, source, kind, merchant, total, status, occurred_at) VALUES(1,'manual','manual','Asha Rao',8500000,'assigned','2026-11-20T10:00+05:30')")
            for eid in (1, None):
                con.execute("INSERT INTO txns(expense_id, direction, merchant, merchant_key, category, category_source, amount, status, occurred_at)"
                            " VALUES(?,?,?,?,?,?,?,?,?)", (eid, "out", "Asha Rao", "out:asha rao", "Money to People", "rule", 8500000, "ok",
                                                          "2026-11-20T10:00+05:30"))
        job = {"running": True, "done": 0, "total": 0, "changed": 0}
        with mock.patch.object(server.brain, "classify", return_value=("Investments", False)):
            server._classify_worker({"provider": "x"}, job)
        with db.tx() as con:
            rows = {r["expense_id"]: r["category"] for r in con.execute("SELECT expense_id, category FROM txns")}
        self.assertEqual(rows[1], "Money to People")   # the flat expense mirror keeps a spending category
        self.assertEqual(rows[None], "Investments")    # a personal-only txn may move
        self.assertEqual(job["changed"], 1)


class LifecycleFields(unittest.TestCase):
    def test_refund_and_cancel_fields(self):
        r = extract.extract(msg("Swiggy <noreply@swiggy.in>", "Refund processed for your order #1234567890",
                                "We have processed a refund of ₹250.00 for order #1234567890. Original order amount ₹ 610.00. "
                                "UTR 432100000000123"))
        lc = r["lifecycle"]
        self.assertEqual((lc["event_type"], lc["order_ref"], lc["utr"], lc["merchant_family"], lc["amount"], lc["original_amount"]),
                         ("refunded", "1234567890", "432100000000123", "swiggy", 25000, 61000))
        r = extract.extract(msg("MakeMyTrip <noreply@makemytrip.com>", "Booking cancelled: PNR AB12CD",
                                "Your booking ID NF7012345678 (PNR AB12CD) has been cancelled. Refund will be processed in 7 days."))
        lc = r["lifecycle"]
        self.assertEqual((lc["event_type"], lc["pnr"], lc["merchant_family"]), ("cancelled", "AB12CD", "makemytrip"))

    def test_failed_and_reversed(self):
        r = extract.extract(msg("alerts@hdfcbank.net", "Alert : Transaction reversal",
                                "Your transaction of Rs 500.00 at AMAZON has been reversed and credited back."))
        self.assertEqual(r["lifecycle"]["event_type"], "reversed")
        self.assertEqual(r["money"]["effect"], "reversal")
        r = extract.extract(msg("Zomato <noreply@zomato.com>", "Your payment didn't go through", "Payment of ₹412.00 didn't go through."))
        self.assertEqual(r["lifecycle"]["event_type"], "failed")


class RefundUnevenSplit(DbCase):
    def test_proportional_shares_stay_exact(self):
        from app import ledger
        with db.tx() as con:
            con.execute("INSERT INTO people(name, is_owner, color) VALUES('Rahul',0,'#888'),('Priya',0,'#888')")
            ids = [r[0] for r in con.execute("SELECT id FROM people ORDER BY id")]
            eid = ledger.create_expense(con, {"kind": "invoice", "merchant": "Blinkit", "occurred_at": "2026-11-10T10:00+05:30",
                                              "total": 100000, "parts": [{"label": "a", "subtotal": 70000, "items": [{"n": 1}]},
                                                                         {"label": "b", "subtotal": 30000, "items": [{"n": 1}]}]},
                                       source="manual")
            parts = [r[0] for r in con.execute("SELECT id FROM parts WHERE expense_id=? ORDER BY position", (eid,))]
            ledger.allocate(con, parts[0], {"mode": "custom", "amounts": {ids[0]: 50000, ids[1]: 20000}})
            ledger.allocate(con, parts[1], {"mode": "equal", "people": ids})
            from app import lifecycle_wire
            got = lifecycle_wire.on_money(con, {"direction": "in", "effect": "refund", "total": 33333, "merchant": "Blinkit",
                                                "occurred_at": "2026-11-12T10:00+05:30", "parser": "rule:merchant_refund"},
                                          msg_id="refund-1")
            self.assertEqual(got, eid)
            self.assertEqual(con.execute("SELECT total FROM expenses WHERE id=?", (eid,)).fetchone()[0], 66667)
            for p in parts:
                amt = con.execute("SELECT amount FROM parts WHERE id=?", (p,)).fetchone()[0]
                self.assertEqual(con.execute("SELECT SUM(amount) FROM allocations WHERE part_id=?", (p,)).fetchone()[0], amt)
            self.assertEqual(sum(r[0] for r in con.execute("SELECT amount FROM parts WHERE expense_id=?", (eid,))), 66667)
            self.assertEqual(con.execute("SELECT status FROM expenses WHERE id=?", (eid,)).fetchone()[0], "assigned")


class MatchScore(unittest.TestCase):
    def test_similarity_and_threshold(self):
        from app import ledger
        self.assertEqual(ledger.merchant_similarity("Bundl Technologies", "Swiggy"), 1.0)
        self.assertEqual(ledger.merchant_similarity("Netflix", "Swiggy"), 0.0)
        self.assertIsNone(ledger.merchant_similarity("UPI payment", "Swiggy"))
        hi, _ = ledger.match_score(19900, 19900, "2026-11-22T19:05+05:30", "2026-11-22T19:00+05:30", "Netflix", "Netflix")
        lo, _ = ledger.match_score(19900, 19900, "2026-11-22T19:05+05:30", "2026-11-22T19:00+05:30", "Netflix", "Swiggy")
        self.assertGreaterEqual(hi, ledger.LINK_AT)
        self.assertLess(lo, ledger.LINK_AT)
        self.assertGreaterEqual(lo, ledger.REVIEW_AT)
        self.assertEqual(ledger.match_score(19900, 25000, "2026-11-22T19:05+05:30", "2026-11-22T19:00+05:30", "A", "A")[0], 0.0)


class PayeeKeys(DbCase):
    def test_teach_one_phone_payee_leaves_others(self):
        from app import brain
        with db.tx() as con:
            keys = []
            for vpa in ("9123456780@paytm", "9988776655@okicici"):
                t = {"direction": "out", "merchant": "UPI payment", "amount": 25000, "summary": "", "payee": vpa}
                brain.decide(con, t)
                keys.append(t["merchant_key"])
                con.execute("INSERT INTO txns(direction, merchant, merchant_key, category, category_source, amount, status, payee)"
                            " VALUES('out','UPI payment',?,?,?,25000,'ok',?)", (t["merchant_key"], t["category"], t["category_source"], vpa))
            self.assertEqual(keys, ["out:vpa:9123456780@paytm", "out:vpa:9988776655@okicici"])
            self.assertEqual(brain.teach(con, keys[0], "Rent & Home"), 1)
            cats = [r[0] for r in con.execute("SELECT category FROM txns ORDER BY id")]
            self.assertEqual(cats, ["Rent & Home", "Money to People"])
            self.assertEqual(brain.teach(con, "out:upi payment", "Rent & Home"), 0)  # generic bucket: refused
            self.assertIsNone(brain.remembered(con, "out:upi payment"))

    def test_migration_drops_generic_ai_memory_only(self):
        from app import brain
        with db.tx() as con:
            brain.remember(con, "out:upi payment", "UPI payment", "Food & Dining", "ai")
            brain.remember(con, "out:upi p a", "Upi P A", "Rent & Home", "you")
            brain.remember(con, "out:raja idli", "Raja Idli", "Food & Dining", "ai")
            brain.fix_generic_keys(con)
            self.assertIsNone(brain.remembered(con, "out:upi payment"))
            self.assertIsNotNone(brain.remembered(con, "out:upi p a"))      # yours: kept, but inert
            self.assertIsNotNone(brain.remembered(con, "out:raja idli"))
            t = {"direction": "out", "merchant": "UPI/P2A/1/2", "amount": 100, "summary": ""}
            brain.decide(con, t)
            self.assertNotEqual(t["category"], "Rent & Home")

    def test_named_shop_on_qr_keeps_name_key(self):
        from app import brain
        self.assertEqual(brain.payee_key("out", "Hilltop Momo Cafe", "paytmqr900001@paytm"), "out:hilltop momo cafe")
        self.assertEqual(brain.payee_key("out", "Rahul Kumar", "rahul.k@okaxis"), "out:vpa:rahul.k@okaxis")
        self.assertEqual(brain.payee_key("out", "Upi payment", "upi:9876501234"), "out:upi:9876501234")
