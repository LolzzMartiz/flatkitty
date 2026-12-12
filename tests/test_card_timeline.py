"""Card bill statement → due → paid timeline (recurring.card_timeline) and the uncapped Coming-up list."""

from __future__ import annotations

import datetime
import sqlite3
import unittest

from app import db, recurring


def _fresh() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    db.apply_schema(con)
    return con


def _card(con: sqlite3.Connection, name: str, due_day: int) -> int:
    now = "2026-09-01T00:00:00+05:30"
    r = con.execute(
        """INSERT INTO recurring(name, kind, category, status, source, cadence, due_day, created_at, updated_at, seen)
           VALUES(?, 'card_bill', 'Bills & Utilities', 'active', 'email', 'monthly', ?, ?, ?, 1)""",
        (name, due_day, now, now),
    )
    return int(r.lastrowid)


def _cycle(con, rid, due_on, *, opened_on=None, amount=None, status="upcoming", paid_on=None, estimated=0):
    con.execute(
        """INSERT INTO recurring_cycles(recurring_id, due_on, amount, status, paid_on, paid_amount, opened_on, estimated)
           VALUES(?,?,?,?,?,?,?,?)""",
        (rid, due_on, amount, status, paid_on, amount if status == "paid" else None, opened_on, estimated),
    )


def _current(con, rid, due_on):
    return dict(con.execute("SELECT * FROM recurring_cycles WHERE recurring_id=? AND due_on=?", (rid, due_on)).fetchone())


class TestCardTimeline(unittest.TestCase):
    def setUp(self):
        self.con = _fresh()
        # SBI-like: statement on the 7th, due on the 28th (21-day gap), two paid months
        self.sbi = _card(self.con, "Card A", 28)
        _cycle(self.con, self.sbi, "2026-10-28", opened_on="2026-10-07", amount=1952000, status="paid", paid_on="2026-10-10")
        _cycle(self.con, self.sbi, "2026-11-28", opened_on="2026-11-07", amount=7433800, status="paid", paid_on="2026-11-15")
        # HDFC-like: statement at month end (30th / 31st), due on the 21st
        self.hdfc = _card(self.con, "Card B", 21)
        _cycle(self.con, self.hdfc, "2026-10-21", opened_on="2026-09-30", amount=13168100, status="paid", paid_on="2026-10-16")
        _cycle(self.con, self.hdfc, "2026-11-21", opened_on="2026-10-31", amount=1590900, status="paid", paid_on="2026-11-28")

    def test_before_statement_shows_expected_statement_date(self):
        _cycle(self.con, self.sbi, "2026-12-28", estimated=1)
        tl = recurring.card_timeline(self.con, self.sbi, _current(self.con, self.sbi, "2026-12-28"), datetime.date(2026, 11, 29))
        self.assertEqual(tl["phase"], "statement")
        self.assertTrue(tl["statement_expected"])
        self.assertEqual(tl["statement_on"], "2026-12-07")
        self.assertEqual(tl["statement_day"], 7)
        self.assertEqual(tl["due_day"], 28)
        self.assertEqual(tl["gap_days"], 21)
        self.assertFalse(tl["statement_late"])
        self.assertTrue(0 < tl["progress"] < 0.5)
        self.assertEqual(tl["prev"]["paid_on"], "2026-11-15")

    def test_month_end_statement_day(self):
        _cycle(self.con, self.hdfc, "2026-12-21", estimated=1)
        tl = recurring.card_timeline(self.con, self.hdfc, _current(self.con, self.hdfc, "2026-12-21"), datetime.date(2026, 11, 29))
        self.assertEqual(tl["statement_on"], "2026-11-30")
        self.assertEqual(tl["statement_day"], 30)
        self.assertEqual(tl["due_day"], 21)

    def test_statement_late_when_expected_date_passed(self):
        _cycle(self.con, self.sbi, "2026-12-28", estimated=1)
        tl = recurring.card_timeline(self.con, self.sbi, _current(self.con, self.sbi, "2026-12-28"), datetime.date(2026, 12, 10))
        self.assertEqual(tl["phase"], "statement")
        self.assertTrue(tl["statement_late"])
        self.assertEqual(tl["progress"], 0.5)

    def test_statement_in_moves_to_due_phase(self):
        _cycle(self.con, self.sbi, "2026-12-28", opened_on="2026-12-07", amount=500000)
        tl = recurring.card_timeline(self.con, self.sbi, _current(self.con, self.sbi, "2026-12-28"), datetime.date(2026, 12, 17))
        self.assertEqual(tl["phase"], "due")
        self.assertFalse(tl["statement_expected"])
        self.assertEqual(tl["statement_on"], "2026-12-07")
        # 10 of 21 days between statement and due have passed
        self.assertAlmostEqual(tl["progress"], round(0.5 + 0.5 * 10 / 21, 3))

    def test_amount_without_statement_date_uses_usual_gap(self):
        _cycle(self.con, self.sbi, "2026-12-28", amount=500000)
        tl = recurring.card_timeline(self.con, self.sbi, _current(self.con, self.sbi, "2026-12-28"), datetime.date(2026, 12, 9))
        self.assertEqual(tl["phase"], "due")
        self.assertEqual(tl["statement_on"], "2026-12-07")

    def test_paid_phase(self):
        _cycle(self.con, self.sbi, "2026-12-28", opened_on="2026-12-07", amount=500000, status="paid", paid_on="2026-12-20")
        tl = recurring.card_timeline(self.con, self.sbi, _current(self.con, self.sbi, "2026-12-28"), datetime.date(2026, 12, 21))
        self.assertEqual(tl["phase"], "paid")
        self.assertEqual(tl["progress"], 1.0)
        self.assertEqual(tl["paid_on"], "2026-12-20")

    def test_no_history_still_works(self):
        rid = _card(self.con, "New card", 5)
        _cycle(self.con, rid, "2026-12-05", estimated=1)
        tl = recurring.card_timeline(self.con, rid, _current(self.con, rid, "2026-12-05"), datetime.date(2026, 11, 29))
        self.assertEqual(tl["phase"], "statement")
        self.assertIsNone(tl["statement_on"])
        self.assertIsNone(tl["gap_days"])
        self.assertIsNone(recurring.card_timeline(self.con, rid, None, datetime.date(2026, 11, 29)))

    def test_item_view_and_summary_carry_timeline(self):
        today = datetime.date(2026, 11, 29)
        _cycle(self.con, self.sbi, "2026-12-28", estimated=1)
        _cycle(self.con, self.hdfc, "2026-12-21", estimated=1)
        summ = recurring.summary(self.con, today=today)
        by_id = {u["id"]: u for u in summ["upcoming"]}
        self.assertEqual(by_id[self.sbi]["timeline"]["statement_on"], "2026-12-07")
        self.assertEqual(by_id[self.hdfc]["timeline"]["statement_on"], "2026-11-30")


class TestComingUpUncapped(unittest.TestCase):
    def test_summary_lists_every_active_item(self):
        con = _fresh()
        now = "2026-11-01T00:00:00+05:30"
        for i in range(7):
            con.execute(
                """INSERT INTO recurring(name, kind, status, source, cadence, due_day, amount, created_at, updated_at, seen)
                   VALUES(?, 'subscription', 'active', 'manual', 'monthly', ?, 10000, ?, ?, 1)""",
                (f"Sub {i}", 10 + i, now, now),
            )
        con.execute(
            """INSERT INTO recurring(name, kind, status, source, cadence, due_day, amount, created_at, updated_at, seen)
               VALUES('Maybe rent', 'rent', 'suggested', 'pattern', 'monthly', 1, 10000, ?, ?, 0)""",
            (now, now),
        )
        today = datetime.date(2026, 11, 29)
        recurring.refresh(con, today=today, notify=False)
        summ = recurring.summary(con, today=today)
        self.assertEqual(len(summ["upcoming"]), 7)
        self.assertEqual(summ["suggestions"], 1)
        self.assertTrue(all(u["timeline"] is None for u in summ["upcoming"]))


if __name__ == "__main__":
    unittest.main()
