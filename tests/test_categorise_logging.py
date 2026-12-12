"""T-0516 categoriser rules + per-tenant overrides, T-0508 logging. Synthetic texts only."""
import io
import json
import logging
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import brain, config, extract, logs, mailer, tenancy

CASES = [  # (direction, merchant, hint/summary, expected category)
    ("out", "Landlord Mehta", "house rent november", "Rent & Home"),
    ("out", "Rahul Kumar", "", "Money to People"),            # UPI P2P: a person's name, no merchant words
    ("out", "Sharma Sweets", "", "Food & Dining"),            # UPI P2M: a shop
    ("out", "BESCOM", "electricity bill", "Bills & Utilities"),
    ("out", "Mahanagar Gas", "", "Bills & Utilities"),
    ("out", "BigBasket", "", "Groceries"),
    ("out", "Swiggy Instamart", "", "Groceries"),
    ("out", "Swiggy", "", "Food & Dining"),
    ("out", "Zomato", "", "Food & Dining"),
    ("out", "Netflix", "", "Subscriptions"),
    ("out", "Spotify", "monthly", "Subscriptions"),
    ("out", "HPCL Petrol Pump", "", "Fuel"),
    ("out", "Indian Oil", "", "Fuel"),
    ("out", "Zerodha", "", "Investments"),
    ("out", "BSE STAR MF", "SIP instalment", "Investments"),
    ("out", "Card bill · HDFC Card", "card bill", "Self Transfer"),
    ("out", "ATM cash", "", "Cash & ATM"),
    ("out", "Bank transfer", "to self own account", "Self Transfer"),
]


class Rules(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fs_cat_"))
        import sqlite3
        self.con = sqlite3.connect(self.tmp / "t.db")
        self.con.row_factory = sqlite3.Row
        from app import db
        self.con.executescript(db.SCHEMA if hasattr(db, "SCHEMA") else "")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def decide(self, d, m, hint="", amount=50000):
        t = {"direction": d, "merchant": m, "amount": amount, "summary": ""}
        return brain.decide(self.con, t, hint=hint)

    def test_rules(self):
        for d, m, h, want in CASES:
            with self.subTest(m=m):
                self.assertEqual(self.decide(d, m, h)["category"], want)

    def test_not_spend(self):
        for c in ("Self Transfer", "Investments"):
            self.assertIn(c, config.NOT_SPENDING)
        self.assertNotIn("Cash & ATM", config.NOT_SPENDING)

    def test_bank_alert_texts(self):
        def msg(sender, subj, body):
            return {"sender": sender, "subject": subj, "internal_ms": 1_790_000_000_000, "body": body}
        card = msg("alerts@hdfcbank.example.net", "Card bill", "Rs. INR 12,000.00 is deducted from your account ending "
                   "XX2222 and added to HGAMP-SBICard-BILLPAY-XXXXXXXXXX1111 account on 15-NOV-2026")
        with mock.patch.object(extract, "is_bank", return_value=True):
            r = extract.bank_alert(card, card["body"])
            self.assertIn("skip", r)  # never a spend
            atm = msg("alerts@hdfcbank.example.net", "Debit", "Rs 2000.00 withdrawn from your A/c XX2222 at ATM MG ROAD")
            r = extract.bank_alert(atm, atm["body"])
            self.assertEqual(r["merchant"], "ATM cash")
            self.assertEqual(self.decide("out", r["merchant"], r["hint"])["category"], "Cash & ATM")

    def test_overrides(self):
        self.assertEqual(self.decide("out", "Raja Idli Centre")["category"], "Food & Dining")
        brain.set_override(self.con, "Raja Idli Centre", "Gifts & Donations")
        self.assertEqual(self.decide("out", "RAJA IDLI CENTRE 2")["category"], "Gifts & Donations")
        self.assertEqual([o["category"] for o in brain.list_overrides(self.con)], ["Gifts & Donations"])
        with self.assertRaises(ValueError):
            brain.set_override(self.con, "X Store", "NoSuchCategory")
        brain.clear_override(self.con, "Raja Idli Centre")
        self.assertEqual(self.decide("out", "Raja Idli Centre")["category"], "Food & Dining")


class Logging(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fs_log_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def record(self, msg, *args):
        return logging.LogRecord("flatsplit.test", logging.INFO, "f", 1, msg, args, None)

    def test_json_tenant_and_redaction(self):
        rec = self.record("login otp=123456 for user; body=Dear X your code is 654321")
        with tenancy.use("abcd1234efgh"):
            logs.TenantFilter().filter(rec)
        d = json.loads(logs.JsonFormatter().format(rec))
        self.assertEqual(d["tenant"], "abcd1234efgh")
        self.assertNotIn("123456", d["msg"])
        self.assertNotIn("654321", d["msg"])
        self.assertNotIn("Dear", d["msg"])

    def test_file_mode_0600_and_rotation(self):
        h = logs._file_handler(self.tmp / "sub" / "app.log")
        self.addCleanup(h.close)
        self.assertEqual(stat.S_IMODE(os.stat(self.tmp / "sub" / "app.log").st_mode), 0o600)
        self.assertGreater(h.maxBytes, 0)
        self.assertGreater(h.backupCount, 0)

    def test_mailer_log_backend_omits_body(self):
        with mock.patch.object(config, "MAIL_BACKEND", "log"), self.assertLogs("flatsplit.mail", "WARNING") as cm:
            mailer.send("a@example.com", "Your code", "Your sign-in code is 424242")
        self.assertNotIn("424242", "\n".join(cm.output))


if __name__ == "__main__":
    unittest.main()
