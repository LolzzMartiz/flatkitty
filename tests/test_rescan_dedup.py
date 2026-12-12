"""Rescan dedup (2026-12-05): a bank/card alert for a spend already in the ledger must not create a second txn+expense.
Drives sync.ingest on an in-memory DB (synthetic data only)."""
import sqlite3
import unittest
from datetime import datetime

from app import db, ledger, money, sync

HDFC = "HDFC Bank InstaAlerts <alerts@hdfcbank.net>"


def _ms(iso):
    return int(datetime.fromisoformat(iso).timestamp() * 1000)


def _alert(gid, sender, iso, amount="224.00", merchant="SWIGGY"):
    t = f"Rs.{amount} is debited from your HDFC Bank Credit Card ending 1111 towards {merchant} on {iso[8:10]}-{iso[5:7]}-{iso[:4]}."
    return {"id": gid, "internal_ms": _ms(iso), "sender": sender, "subject": "Transaction alert", "message_id": f"<{gid}@x>",
            "channel": "gmail", "text": t, "html": "", "attachments": [], "labels": []}


class RescanDedup(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.apply_schema(self.con)
        self.stats = {"created": 0, "ignored": 0, "failed": 0, "amount": 0}

    def ingest(self, msg, account="a@x.com"):
        before = dict(self.stats)
        sync.ingest(self.con, msg, msg["id"], account, {"model": "none"}, lambda: "", self.stats, lambda *a: None)
        self.con.commit()
        return self.stats["created"] - before["created"]

    def order_mail(self, iso="2026-11-22T20:30:00+05:30", total=22400):
        self.con.execute("INSERT INTO emails(msg_id, sender) VALUES('inv1', 'Swiggy <noreply@swiggy.in>')")
        eid = ledger.create_expense(self.con, {"kind": "invoice", "merchant": "Swiggy", "occurred_at": iso, "total": total,
                                               "parts": [], "sender": "Swiggy <noreply@swiggy.in>"}, msg_id="inv1", account="a@x.com")
        money.record_spend(self.con, eid, {}, None, decided={"category": "Food", "category_source": "rule", "merchant_key": "out:swiggy"})
        self.con.commit()

    def count(self, table):
        return self.con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_alert_around_order_mail_adds_no_second_spend(self):  # 329 -> 393
        self.order_mail()
        self.ingest(_alert("al1", HDFC, "2026-11-22T19:29:00+05:30"))
        self.assertEqual(self.count("txns"), 1)  # the order keeps the only personal transaction
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM expenses WHERE status='linked'").fetchone()[0], 1)
        # a second alert of that price the same evening has no second order to match: a real second spend
        self.assertEqual(self.ingest(_alert("al2", HDFC, "2026-11-22T22:10:00+05:30")), 1)
        self.assertEqual(self.count("txns"), 2)

    def test_alert_for_an_ignored_order_is_ignored_and_rereads_cleanly(self):  # 395/405/413: order mail status 'ignored'
        self.order_mail()
        self.con.execute("UPDATE expenses SET status='ignored' WHERE id=1")
        for _ in range(2):
            self.assertEqual(self.ingest(_alert("al1", HDFC, "2026-11-22T19:29:00+05:30")), 0)
        self.assertEqual((self.count("txns"), self.count("expenses")), (1, 1))
        r = self.con.execute("SELECT status, detail FROM emails WHERE msg_id='al1'").fetchone()
        self.assertEqual(r["status"], "ignored")
        self.assertTrue(r["detail"].startswith("same payment as txn #1"))

    def test_same_alert_in_two_mailboxes_collapses(self):  # 367 -> 406
        a = _alert("m1", "alerts@hdfcbank.net", "2026-11-29T21:42:00+05:30", "5400.00", "ATOMX CORPORATION PRIV")
        b = _alert("m2", HDFC, "2026-11-29T21:42:00+05:30", "5400.00", "ATOMX CORPORATION PRIV")
        self.assertEqual(self.ingest(a, "one@x.com"), 1)
        self.assertEqual(self.ingest(b, "two@x.com"), 0)
        self.assertEqual((self.count("txns"), self.count("expenses")), (1, 1))

    def test_alerts_minutes_apart_without_reference_stay_two(self):  # 403/404
        a = _alert("s1", HDFC, "2026-11-28T10:32:00+05:30", "1.38", "ORACLESINGAPORE")
        b = _alert("s2", HDFC, "2026-11-28T10:35:00+05:30", "1.38", "ORACLESINGAPORE")
        self.assertEqual(self.ingest(a) + self.ingest(b), 2)

    def test_other_shop_or_amount_never_matches(self):
        self.order_mail()
        self.assertEqual(self.ingest(_alert("a1", HDFC, "2026-11-22T19:29:00+05:30", "224.00", "ZOMATO")), 1)
        self.assertEqual(self.ingest(_alert("a2", HDFC, "2026-11-22T19:30:00+05:30", "300.00", "SWIGGY")), 1)


if __name__ == "__main__":
    unittest.main()
