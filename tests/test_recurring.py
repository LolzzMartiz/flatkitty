"""Unit tests for app.recurring engine (signals, patterns, cycles, summaries, notifications)."""

from __future__ import annotations

import copy
import datetime
import json
import sqlite3
import unittest
from pathlib import Path

from app import db, recurring, recurring_rules as rules

FIXTURES_PATH = Path(__file__).parent / "fixtures" / "recurring" / "emails.json"
REAL_SCRUBBED_PATH = Path(__file__).parent / "fixtures" / "recurring" / "real_scrubbed.json"


def _fresh() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    db.apply_schema(con)
    return con


def _iso_to_ms(iso_str: str) -> int:
    dt = datetime.datetime.fromisoformat(iso_str)
    return int(dt.timestamp() * 1000)


def _make_msg(
    msg_id: str,
    iso_str: str,
    sender: str,
    subject: str,
    text: str,
    html: str = "",
) -> dict:
    return {
        "id": msg_id,
        "internal_ms": _iso_to_ms(iso_str),
        "sender": sender,
        "subject": subject,
        "text": text,
        "html": html,
        "attachments": [],
    }


def _insert_txn(
    con: sqlite3.Connection,
    txn_id: int,
    *,
    msg_id: str | None = None,
    direction: str = "out",
    merchant: str = "Merchant",
    merchant_key: str = "out:merchant",
    category: str = "Shopping",
    occurred_at: str = "2026-11-01T10:00+05:30",
    amount: int = 10000,
    method: str = "UPI",
    instrument: str = "HDFC A/c •6622",
    summary: str = "",
    note: str = "",
    status: str = "ok",
    linked_to: int | None = None,
    source: str = "email",
) -> None:
    con.execute(
        """INSERT INTO txns(
               id, msg_id, account, expense_id, direction, merchant, merchant_key,
               category, category_source, occurred_at, amount, method, instrument,
               summary, note, status, linked_to, source, created_at, updated_at
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            txn_id,
            msg_id,
            "owner-account",
            None,
            direction,
            merchant,
            merchant_key,
            category,
            "rule",
            occurred_at,
            amount,
            method,
            instrument,
            summary,
            note,
            status,
            linked_to,
            source,
            occurred_at,
            occurred_at,
        ),
    )


class TestDateHelpers(unittest.TestCase):
    def test_clamp_day(self) -> None:
        self.assertEqual(recurring.clamp_day(2026, 11, 31), datetime.date(2026, 11, 30))
        self.assertEqual(recurring.clamp_day(2026, 2, 31), datetime.date(2026, 2, 28))
        self.assertEqual(recurring.clamp_day(2024, 2, 30), datetime.date(2024, 2, 29))
        self.assertEqual(recurring.clamp_day(2026, 12, 15), datetime.date(2026, 12, 15))

    def test_add_months(self) -> None:
        self.assertEqual(
            recurring.add_months(datetime.date(2026, 1, 31), 1),
            datetime.date(2026, 2, 28),
        )
        self.assertEqual(
            recurring.add_months(datetime.date(2026, 2, 28), 1, day=31),
            datetime.date(2026, 3, 31),
        )
        self.assertEqual(
            recurring.add_months(datetime.date(2026, 11, 15), -2),
            datetime.date(2026, 9, 15),
        )

    def test_next_monthly(self) -> None:
        self.assertEqual(
            recurring.next_monthly(27, datetime.date(2026, 11, 26)),
            datetime.date(2026, 11, 27),
        )
        self.assertEqual(
            recurring.next_monthly(27, datetime.date(2026, 11, 27)),
            datetime.date(2026, 11, 27),
        )
        self.assertEqual(
            recurring.next_monthly(5, datetime.date(2026, 11, 26)),
            datetime.date(2026, 12, 5),
        )
        self.assertEqual(
            recurring.next_monthly(31, datetime.date(2026, 11, 10)),
            datetime.date(2026, 11, 30),
        )

    def test_day_distance(self) -> None:
        self.assertEqual(recurring.day_distance(30, 2), 2)
        self.assertEqual(recurring.day_distance(1, 31), 1)
        self.assertEqual(recurring.day_distance(5, 5), 0)
        self.assertEqual(recurring.day_distance(1, 16), 15)


class TestCollapse(unittest.TestCase):
    def test_four_rows_within_one_minute_collapse(self) -> None:
        con = _fresh()
        for idx in range(1, 5):
            _insert_txn(
                con,
                idx,
                msg_id=f"m{idx}",
                merchant="Furlenco",
                merchant_key="out:furlenco",
                occurred_at="2026-10-25T14:10+05:30",
                amount=68340,
            )
        rows = con.execute("SELECT * FROM txns").fetchall()
        payments = recurring.collapse(rows)
        self.assertEqual(len(payments), 1)
        self.assertEqual(payments[0]["amount"], 68340)
        self.assertEqual(payments[0]["txn_ids"], [1, 2, 3, 4])

    def test_two_rows_one_day_apart_do_not_collapse(self) -> None:
        con = _fresh()
        _insert_txn(
            con,
            1,
            msg_id="m1",
            merchant="Landlord",
            merchant_key="out:landlord",
            occurred_at="2026-11-03T10:00+05:30",
            amount=5000000,
        )
        _insert_txn(
            con,
            2,
            msg_id="m2",
            merchant="Landlord",
            merchant_key="out:landlord",
            occurred_at="2026-11-04T10:00+05:30",
            amount=5000000,
        )
        rows = con.execute("SELECT * FROM txns").fetchall()
        payments = recurring.collapse(rows)
        self.assertEqual(len(payments), 2)


class TestPatternsAndRentHint(unittest.TestCase):
    def test_two_month_rent_payee_creates_suggestion(self) -> None:
        con = _fresh()
        today = datetime.date(2026, 11, 26)
        _insert_txn(
            con,
            1,
            merchant="Arjun Nair",
            merchant_key="out:arjun nair",
            category="Rent & Home",
            occurred_at="2026-10-02T09:00+05:30",
            amount=3500000,
        )
        _insert_txn(
            con,
            2,
            merchant="Arjun Nair",
            merchant_key="out:arjun nair",
            category="Rent & Home",
            occurred_at="2026-11-02T09:30+05:30",
            amount=3500000,
        )
        created = recurring.detect_patterns(con, today=today)
        self.assertEqual(len(created), 1)
        item = con.execute("SELECT * FROM recurring WHERE id=?", (created[0],)).fetchone()
        self.assertEqual(item["status"], "suggested")
        self.assertEqual(item["kind"], "rent")
        self.assertEqual(item["amount"], 3500000)

    def test_payments_one_day_apart_not_suggested(self) -> None:
        con = _fresh()
        today = datetime.date(2026, 11, 26)
        _insert_txn(
            con,
            1,
            merchant="OneOff",
            merchant_key="out:oneoff",
            category="Money to People",
            occurred_at="2026-11-03T09:00+05:30",
            amount=8500000,
        )
        _insert_txn(
            con,
            2,
            merchant="OneOff",
            merchant_key="out:oneoff",
            category="Money to People",
            occurred_at="2026-11-04T09:00+05:30",
            amount=8500000,
        )
        self.assertEqual(recurring.detect_patterns(con, today=today), [])

    def test_busy_food_merchant_excluded(self) -> None:
        con = _fresh()
        today = datetime.date(2026, 11, 26)
        for i in range(90):
            day = datetime.date(2026, 9, 1) + datetime.timedelta(days=i % 80)
            _insert_txn(
                con,
                i + 1,
                merchant="Swiggy",
                merchant_key="out:swiggy",
                category="Food & Dining",
                occurred_at=f"{day.isoformat()}T20:00+05:30",
                amount=35000,
            )
        self.assertEqual(recurring.detect_patterns(con, today=today), [])

    def test_payee_switch_bucket_and_month_end_wrap(self) -> None:
        con = _fresh()
        today = datetime.date(2026, 11, 26)
        _insert_txn(
            con,
            1,
            merchant="Old Landlord",
            merchant_key="out:old landlord",
            category="Money to People",
            occurred_at="2026-09-30T11:00+05:30",
            amount=4000000,
        )
        _insert_txn(
            con,
            2,
            merchant="New Landlord",
            merchant_key="out:new landlord",
            category="Money to People",
            occurred_at="2026-11-02T11:00+05:30",
            amount=4100000,
        )
        created = recurring.detect_patterns(con, today=today)
        self.assertEqual(len(created), 1)
        item = con.execute("SELECT * FROM recurring WHERE id=?", (created[0],)).fetchone()
        self.assertEqual(item["ref"], "pattern:bucket:rent")
        self.assertEqual(item["name"], "Rent")
        self.assertEqual(item["status"], "suggested")

    def test_self_transfer_card_bill_and_dismissed_dedupe(self) -> None:
        con = _fresh()
        today = datetime.date(2026, 11, 26)
        _insert_txn(
            con,
            1,
            merchant="Own Account",
            merchant_key="out:own account",
            category="Self Transfer",
            occurred_at="2026-10-05T10:00+05:30",
            amount=2500000,
        )
        _insert_txn(
            con,
            2,
            merchant="Own Account",
            merchant_key="out:own account",
            category="Self Transfer",
            occurred_at="2026-11-05T10:00+05:30",
            amount=2500000,
        )
        _insert_txn(
            con,
            3,
            merchant="CRED Club",
            merchant_key="out:cred club",
            category="Bills & Utilities",
            occurred_at="2026-10-15T10:00+05:30",
            amount=2000000,
            method="Card bill",
        )
        _insert_txn(
            con,
            4,
            merchant="CRED Club",
            merchant_key="out:cred club",
            category="Bills & Utilities",
            occurred_at="2026-11-15T10:00+05:30",
            amount=2000000,
            method="Card bill",
        )
        self.assertEqual(recurring.detect_patterns(con, today=today), [])

        # Dismissed suggestion is not recreated on second refresh
        _insert_txn(
            con,
            5,
            merchant="Gym Club",
            merchant_key="out:gym club",
            category="Health",
            occurred_at="2026-10-10T08:00+05:30",
            amount=250000,
        )
        _insert_txn(
            con,
            6,
            merchant="Gym Club",
            merchant_key="out:gym club",
            category="Health",
            occurred_at="2026-11-10T08:00+05:30",
            amount=250000,
        )
        first = recurring.detect_patterns(con, today=today)
        self.assertEqual(len(first), 1)
        con.execute("UPDATE recurring SET status='dismissed' WHERE id=?", (first[0],))
        recurring.refresh(con, today=today, notify=False)
        rows = con.execute("SELECT * FROM recurring WHERE ref='pattern:out:gym club'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "dismissed")

    def test_rent_hint_and_no_false_positive_on_rentickle(self) -> None:
        con = _fresh()
        today = datetime.date(2026, 11, 26)
        # Rentickle word must not trigger rent_hint
        _insert_txn(
            con,
            1,
            merchant="Rentickle",
            merchant_key="out:rentickle",
            category="Rent & Home",
            occurred_at="2026-10-25T10:00+05:30",
            amount=600000,
            summary="Rentickle furniture",
        )
        self.assertIsNone(recurring.rent_hint(con, today=today))

        # Manual Nov Rent ₹40,000 + old landlord ₹85,000 & ₹50,000 on 3-4 Nov
        _insert_txn(
            con,
            2,
            merchant="Nov Rent",
            merchant_key="out:nov rent",
            category="Rent & Home",
            occurred_at="2026-10-05T12:00+05:30",
            amount=4000000,
            source="manual",
        )
        _insert_txn(
            con,
            3,
            merchant="Old Landlord",
            merchant_key="out:old landlord",
            category="Money to People",
            occurred_at="2026-11-03T12:00+05:30",
            amount=8500000,
        )
        _insert_txn(
            con,
            4,
            merchant="Old Landlord",
            merchant_key="out:old landlord",
            category="Money to People",
            occurred_at="2026-11-04T12:00+05:30",
            amount=5000000,
        )
        recurring.refresh(con, today=today, notify=False)
        items = con.execute("SELECT * FROM recurring").fetchall()
        self.assertEqual(len(items), 1)
        rent = items[0]
        self.assertEqual(rent["name"], "Rent")
        self.assertEqual(rent["amount"], 4000000)
        self.assertEqual(rent["due_day"], 1)
        self.assertEqual(rent["due_window_end"], 5)
        self.assertEqual(rent["confidence"], "low")
        for it in items:
            self.assertNotIn(it["amount"], (13500000, 8500000))


class TestObserveAndSignals(unittest.TestCase):
    def test_order_mandate_ecs_sequence_and_idempotency(self) -> None:
        con = _fresh()
        today = datetime.date(2026, 11, 26)
        fixtures = {
            c["name"]: c
            for c in json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))["cases"]
        }

        c_ord = fixtures["rentickle_order"]
        m_ord = _make_msg("m_ord", c_ord["date"], c_ord["sender"], c_ord["subject"], c_ord["text"])
        rec_copy = {"status": "ignored", "nested": [1, 2]}
        rec_before = copy.deepcopy(rec_copy)
        recurring.observe(con, m_ord, rec=rec_copy, today=today)
        self.assertEqual(rec_copy, rec_before)

        c_man = fixtures["nach_accepted"]
        m_man = _make_msg("m_man", c_man["date"], c_man["sender"], c_man["subject"], c_man["text"])
        recurring.observe(con, m_man, today=today)

        c_ecs = fixtures["rentickle_ecs_reminder"]
        m_ecs = _make_msg("m_ecs", c_ecs["date"], c_ecs["sender"], c_ecs["subject"], c_ecs["text"])
        recurring.observe(con, m_ecs, today=today)

        # Re-observing same message changes nothing
        recurring.observe(con, m_ecs, today=today)

        items = con.execute("SELECT * FROM recurring").fetchall()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["amount"], 182203)
        self.assertEqual(items[0]["pay_method"], "auto-debit")
        cycs = con.execute("SELECT * FROM recurring_cycles").fetchall()
        self.assertEqual(len(cycs), 1)
        self.assertEqual(cycs[0]["due_on"], "2026-12-27")

    def test_two_orders_same_brand_rejected_mandate_renewed_cancelled(self) -> None:
        con = _fresh()
        today = datetime.date(2026, 11, 26)
        fixtures = {
            c["name"]: c
            for c in json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))["cases"]
        }

        c1 = fixtures["rentickle_order"]
        recurring.observe(
            con,
            _make_msg("o1", c1["date"], c1["sender"], c1["subject"], c1["text"]),
            today=today,
        )
        m2 = _make_msg(
            "o2",
            "2026-10-23T10:00+05:30",
            "Rentickle",
            "New Order # 700200311",
            "New Order # 700200311\nTenure 12 Months\nPayment Plan Monthly\n₹777.00 per month\nRefundable Deposit ₹900",
        )
        recurring.observe(con, m2, today=today)

        c_rej = fixtures["nach_rejected"]
        recurring.observe(
            con,
            _make_msg("r1", c_rej["date"], c_rej["sender"], c_rej["subject"], c_rej["text"]),
            today=today,
        )

        items = con.execute("SELECT * FROM recurring ORDER BY id ASC").fetchall()
        self.assertEqual(len(items), 2)
        self.assertEqual(items[1]["pay_method"], "link")
        self.assertIn("signature mismatch", (items[1]["warning"] or "").lower())

        # Furlenco active -> renewed -> cancelled
        c_fa = fixtures["furlenco_active"]
        recurring.observe(
            con,
            _make_msg("fa", c_fa["date"], c_fa["sender"], c_fa["subject"], c_fa["text"]),
            today=today,
        )
        c_fr = fixtures["furlenco_renewed"]
        recurring.observe(
            con,
            _make_msg("fr", c_fr["date"], c_fr["sender"], c_fr["subject"], c_fr["text"]),
            today=today,
        )
        fur = con.execute("SELECT * FROM recurring WHERE name LIKE 'Furlenco%'").fetchone()
        cyc = con.execute(
            "SELECT * FROM recurring_cycles WHERE recurring_id=? AND due_on='2026-12-14'",
            (fur["id"],),
        ).fetchone()
        self.assertEqual(cyc["status"], "paid")

        c_can = fixtures["rentomojo_closure"]
        c_rmj = fixtures["rentomojo_order_pdf"]
        recurring.observe(
            con,
            _make_msg("rm1", c_rmj["date"], c_rmj["sender"], c_rmj["subject"], c_rmj["text"]),
            files=lambda: (c_rmj["attachment_text"], None),
            today=today,
        )
        recurring.observe(
            con,
            _make_msg("rm2", c_can["date"], c_can["sender"], c_can["subject"], c_can["text"]),
            today=today,
        )
        rmj = con.execute("SELECT * FROM recurring WHERE name LIKE 'Rentomojo%'").fetchone()
        self.assertEqual(rmj["status"], "ended")

    def test_safe_observe_swallows_error_and_preserves_transaction(self) -> None:
        con = _fresh()
        con.execute("INSERT INTO settings VALUES('marker', 'kept')")
        bad_msg = {"id": "broken_1", "sender": "Test", "subject": "Hi"}  # missing internal_ms
        out = recurring.safe_observe(con, bad_msg, log=lambda _: None)
        self.assertEqual(out, [])
        row = con.execute("SELECT value FROM settings WHERE key='marker'").fetchone()
        self.assertEqual(row["value"], "kept")


class TestFrozenClockScenarioAndCycles(unittest.TestCase):
    def test_frozen_clock_2026_11_26_full_scenario(self) -> None:
        con = _fresh()
        today = datetime.date(2026, 11, 26)

        # 1. Rental A (Rentickle #700200300, ₹1,822.03, mandate accepted, ECS due 2026-11-27)
        recurring.observe(
            con,
            _make_msg(
                "ra1",
                "2026-10-23T09:30+05:30",
                "Rentickle",
                "New Order # 700200300",
                "New Order # 700200300\nTenure 12 Months\nPayment Plan Monthly\n₹1,544.09 per month + GST\nRefundable Deposit ₹2,150",
            ),
            today=today,
        )
        recurring.observe(
            con,
            _make_msg(
                "ra2",
                "2026-10-26T12:00+05:30",
                "HDFC Bank InstaAlerts",
                "NACH Debit Mandate Update",
                "NACH Debit Mandate Update: UMRN HDFC7000000012345678 Issued to AVA LIFESTYLE PRODUCTS & SERVICES P L for maximum value of Rs. 1822.03 has been Accepted.",
            ),
            today=today,
        )
        recurring.observe(
            con,
            _make_msg(
                "ra3",
                "2026-11-22T10:00+05:30",
                "Rentickle",
                "Upcoming ECS auto-debit reminder",
                "Upcoming ECS auto-debit for order 700200300 dated 27/11/2026 of Rs 1,822.03.",
            ),
            today=today,
        )

        # 2. Rental B (Rentickle #700200311, ₹777, mandate rejected, due 2026-11-27, paid 20 Nov across 3 rows)
        recurring.observe(
            con,
            _make_msg(
                "rb1",
                "2026-10-23T09:35+05:30",
                "Rentickle",
                "New Order # 700200311",
                "New Order # 700200311\nTenure 12 Months\nPayment Plan Monthly\n₹777.00 per month\nRefundable Deposit ₹900",
            ),
            today=today,
        )
        recurring.observe(
            con,
            _make_msg(
                "rb2",
                "2026-10-27T12:00+05:30",
                "HDFC Bank InstaAlerts",
                "NACH Debit Mandate Update",
                "NACH Debit Mandate Update: UMRN HDFC7000000087654321 Issued to AVA LIFESTYLE PRODUCTS & SERVICES P L for maximum value of Rs. 777.00 has been Rejected. Reason: Signature mismatch.",
            ),
            today=today,
        )
        recurring.observe(
            con,
            _make_msg(
                "rb3",
                "2026-11-20T09:00+05:30",
                "Rentickle",
                "Payment due for order 700200311",
                "Rs 777.00/- is due for your order 700200311 on 27 November 2026.",
            ),
            today=today,
        )
        for tid in (101, 102, 103):
            _insert_txn(
                con,
                tid,
                msg_id=f"pay_rb_{tid}",
                merchant="AVA LIFESTYLE PRODUCTS SERVIC",
                merchant_key="out:ava lifestyle products servic",
                category="Rent & Home",
                occurred_at="2026-11-20T15:00+05:30",
                amount=77700,
            )

        # 3. Furlenco (started 25 Oct, first payment ₹683.40 as 4 rows on 25 Oct, reminder 27 Nov ₹925.50, paid 19 Nov)
        recurring.observe(
            con,
            _make_msg(
                "fu1",
                "2026-10-25T15:00+05:30",
                "Furlenco",
                "Your new subscription is active!",
                "Your new subscription is active! Subscription ID FUR-55102, started on 25 Oct 2026. Monthly rent: ₹925.50.",
            ),
            today=today,
        )
        recurring.observe(
            con,
            _make_msg(
                "fu2",
                "2026-11-18T09:00+05:30",
                "Furlenco",
                "Your Furlenco subscription renews soon",
                "Your next billing date is 2026-11-27. We will charge ₹925.50.",
            ),
            today=today,
        )
        for idx in range(4):
            _insert_txn(
                con,
                200 + idx,
                msg_id=f"fu_init_{idx}",
                merchant="Furlenco",
                merchant_key="out:furlenco",
                category="Rent & Home",
                occurred_at="2026-10-25T16:00+05:30",
                amount=68340,
            )
        _insert_txn(
            con,
            210,
            msg_id="fu_nov_pay",
            merchant="Furlenco",
            merchant_key="out:furlenco",
            category="Rent & Home",
            occurred_at="2026-11-19T12:00+05:30",
            amount=92550,
        )

        # 4. SBI card •5511 (due 2026-11-28, paid 15 Nov ₹23,456; ₹1 test row on 16 Nov ignored)
        recurring.observe(
            con,
            _make_msg(
                "sbi1",
                "2026-11-07T09:10+05:30",
                "CRED",
                "New bill for your SBI card XXXX-5511",
                "Total amount due ₹23,456.00 Minimum due ₹1,180.00 Due date November 28, 2026 Bill generated on Nov 07",
            ),
            today=today,
        )
        _insert_txn(
            con,
            301,
            msg_id="sbi_pay",
            merchant="Card bill · SBI Card",
            merchant_key="out:card bill sbi card",
            category="Self Transfer",
            occurred_at="2026-11-15T14:00+05:30",
            amount=2345600,
            method="Card bill",
            instrument="SBI Card",
        )
        _insert_txn(
            con,
            302,
            msg_id="sbi_test_1rs",
            merchant="Card bill · SBI",
            merchant_key="out:card bill sbi",
            category="Self Transfer",
            occurred_at="2026-11-16T14:00+05:30",
            amount=100,
            method="Card bill",
            instrument="SBI •5511",
        )

        # 5. HDFC card •9021 (Oct bill paid via duplicate->linked_to Dreamplug row; Nov bill ₹8,765 overdue)
        recurring.observe(
            con,
            _make_msg(
                "hdfc_oct",
                "2026-10-03T08:00+05:30",
                "CRED",
                "New bill for your HDFC Bank card XXXX-9021",
                "total amount due ₹12,345.00 minimum due ₹600.00 due date Oct 21, 2026 bill generated on Oct 03",
            ),
            today=today,
        )
        recurring.observe(
            con,
            _make_msg(
                "hdfc_nov",
                "2026-11-03T08:00+05:30",
                "CRED",
                "New bill for your HDFC Bank card XXXX-9021",
                "total amount due ₹8,765.00 minimum due ₹440.00 due date Nov 21, 2026 bill generated on Nov 03",
            ),
            today=today,
        )
        _insert_txn(
            con,
            401,
            msg_id="dp_kept",
            merchant="Dreamplug Paytech",
            merchant_key="out:dreamplug paytech",
            category="Self Transfer",
            occurred_at="2026-10-16T11:00+05:30",
            amount=1234500,
            method="Debit Card",
            instrument="HDFC Debit",
            status="ok",
        )
        _insert_txn(
            con,
            402,
            msg_id="dp_dupe",
            merchant="CRED",
            merchant_key="out:cred club",
            category="Self Transfer",
            occurred_at="2026-10-16T11:01+05:30",
            amount=1234500,
            method="Card bill",
            instrument="HDFC Bank •9021",
            status="duplicate",
            linked_to=401,
        )

        # 6. Rentomojo (order 22 Oct ₹3,210/mo on 5th, deposit 22 Oct, odd payment 8 Nov)
        recurring.observe(
            con,
            _make_msg(
                "rmj1",
                "2026-10-22T00:45+05:30",
                "Rentomojo",
                "Order Confirmed - RMJ-88231",
                "Order Confirmed! Your order RMJ-88231 is confirmed.",
            ),
            files=lambda: (
                "Order ID RMJ-88231\nTotal Rent : Rs 3210/mo\nRefundable Deposit : Rs 2800\nAUTO-DEBIT: on the 5th of every month.",
                None,
            ),
            today=today,
        )
        _insert_txn(
            con,
            501,
            msg_id="rmj_dep",
            merchant="Rentomojo",
            merchant_key="out:rentomojo",
            category="Rent & Home",
            occurred_at="2026-10-22T01:00+05:30",
            amount=280000,
        )
        _insert_txn(
            con,
            502,
            msg_id="rmj_odd",
            merchant="Rentomojo",
            merchant_key="out:rentomojo",
            category="Rent & Home",
            occurred_at="2026-11-08T10:00+05:30",
            amount=114219,
        )

        # 7. Tata Play Fiber yearly
        recurring.observe(
            con,
            _make_msg(
                "tata1",
                "2026-10-20T18:00+05:30",
                "Tata Play Fiber",
                "Plan annexure for your account 1009988776",
                "Invoice for account 1009988776. 12M Lite Plan. Total Amount Payable ₹11,328.00",
            ),
            files=lambda: (
                "Account 1009988776\n20/10/2026 19/11/2026 12M Lite Plan 944.00\n20/09/2027 19/10/2027 12M Lite Plan 944.00",
                None,
            ),
            today=today,
        )

        before_snapshot = [
            (r["id"], r["amount"], r["status"], r["category"])
            for r in con.execute("SELECT id, amount, status, category FROM txns ORDER BY id").fetchall()
        ]

        recurring.refresh(con, today=today, notify=False)

        after_snapshot = [
            (r["id"], r["amount"], r["status"], r["category"])
            for r in con.execute("SELECT id, amount, status, category FROM txns ORDER BY id").fetchall()
        ]
        self.assertEqual(before_snapshot, after_snapshot)

        items_by_ref = {
            (r["ref"] or r["name"]): recurring.item_view(con, r, today=today)
            for r in con.execute("SELECT * FROM recurring").fetchall()
        }

        ra = items_by_ref["700200300"]
        self.assertEqual(ra["state"], "due_soon")
        self.assertEqual(ra["due_in_days"], 1)
        self.assertEqual(ra["pay_method"], "auto-debit")

        rb = items_by_ref["700200311"]
        self.assertEqual(rb["state"], "paid")
        self.assertEqual(rb["last_paid"]["on"], "2026-11-20")
        linked_rb = con.execute(
            "SELECT id FROM txns WHERE recurring_id=?", (rb["id"],)
        ).fetchall()
        self.assertEqual(len(linked_rb), 1)

        fur = items_by_ref["FUR-55102"]
        self.assertEqual(fur["state"], "paid")
        fur_oct = con.execute(
            "SELECT 1 FROM recurring_cycles WHERE recurring_id=? AND due_on LIKE '2026-10-%'",
            (fur["id"],),
        ).fetchone()
        self.assertIsNone(fur_oct)

        sbi = items_by_ref["5511"]
        self.assertEqual(sbi["state"], "paid")
        self.assertEqual(sbi["last_paid"]["on"], "2026-11-15")
        self.assertEqual(sbi["last_paid"]["txn"], 301)

        hdfc = items_by_ref["9021"]
        self.assertEqual(hdfc["state"], "overdue")
        oct_cyc = con.execute(
            "SELECT * FROM recurring_cycles WHERE recurring_id=? AND due_on='2026-10-21'",
            (hdfc["id"],),
        ).fetchone()
        self.assertEqual(oct_cyc["status"], "paid")
        self.assertEqual(oct_cyc["paid_txn"], 401)

        rmj = items_by_ref["RMJ-88231"]
        self.assertEqual(rmj["state"], "upcoming")
        self.assertEqual(rmj["next_due"], "2026-12-05")
        rmj_nov = con.execute(
            "SELECT 1 FROM recurring_cycles WHERE recurring_id=? AND due_on LIKE '2026-11-%'",
            (rmj["id"],),
        ).fetchone()
        self.assertIsNone(rmj_nov)

        tata = items_by_ref["1009988776"]
        self.assertEqual(tata["cadence"], "yearly")

        summ = recurring.summary(con, today=today)
        self.assertEqual(summ["overdue"], 1)
        self.assertEqual(summ["due_soon"], 1)
        self.assertEqual(summ["upcoming"][0]["id"], hdfc["id"])
        self.assertEqual(summ["upcoming"][0]["state"], "overdue")
        self.assertEqual(summ["month_total"], 182203 + 77700 + 92550 + 321000)
        self.assertEqual(summ["cards_due"], 876500)

        # Second refresh on 2026-12-10: Furlenco email due_on (27 Nov) overrides started_on day (25)
        recurring.refresh(con, today=datetime.date(2026, 12, 10), notify=False)
        fur_dec_27 = con.execute(
            "SELECT 1 FROM recurring_cycles WHERE recurring_id=? AND due_on='2026-12-27'",
            (fur["id"],),
        ).fetchone()
        fur_dec_25 = con.execute(
            "SELECT 1 FROM recurring_cycles WHERE recurring_id=? AND due_on='2026-12-25'",
            (fur["id"],),
        ).fetchone()
        self.assertIsNotNone(fur_dec_27)
        self.assertIsNone(fur_dec_25)


class TestGraceEarlyAndPartial(unittest.TestCase):
    def test_auto_debit_grace_and_early_window(self) -> None:
        con = _fresh()
        now = "2026-11-01T10:00+05:30"
        cur = con.execute(
            """INSERT INTO recurring(
                   name, kind, category, status, source, confidence, cadence, due_day,
                   amount, amount_tolerance, pay_method, started_on, remind_days, created_at, updated_at
               ) VALUES('AutoSub','subscription','Rent & Home','active','email','high','monthly',10,
                        100000,10000,'auto-debit','2026-10-01',3,?,?)""",
            (now, now),
        )
        item_id = int(cur.lastrowid)
        con.execute(
            "INSERT INTO recurring_payees VALUES(?,'out:autosub','autosub',1,'2026-10-01',NULL)",
            (item_id,),
        )

        # 1 day after due (11 Nov): within 2-day auto-debit grace -> still due_soon
        recurring.refresh_item(con, item_id, today=datetime.date(2026, 11, 11))
        cyc = con.execute(
            "SELECT status FROM recurring_cycles WHERE recurring_id=? AND due_on='2026-11-10'",
            (item_id,),
        ).fetchone()
        self.assertEqual(cyc["status"], "due_soon")

        # 3 days after due (13 Nov): past grace -> overdue
        recurring.refresh_item(con, item_id, today=datetime.date(2026, 11, 13))
        cyc = con.execute(
            "SELECT status FROM recurring_cycles WHERE recurring_id=? AND due_on='2026-11-10'",
            (item_id,),
        ).fetchone()
        self.assertEqual(cyc["status"], "overdue")

        # Payment 25 days before due (16 Oct for 10 Nov) does NOT match
        _insert_txn(
            con,
            1,
            merchant="AutoSub",
            merchant_key="out:autosub",
            occurred_at="2026-10-16T10:00+05:30",
            amount=100000,
        )
        recurring.refresh_item(con, item_id, today=datetime.date(2026, 11, 13))
        cyc = con.execute(
            "SELECT status FROM recurring_cycles WHERE recurring_id=? AND due_on='2026-11-10'",
            (item_id,),
        ).fetchone()
        self.assertEqual(cyc["status"], "overdue")

        # Payment 15 days before due (26 Oct for 10 Nov) DOES match
        _insert_txn(
            con,
            2,
            merchant="AutoSub",
            merchant_key="out:autosub",
            occurred_at="2026-10-26T10:00+05:30",
            amount=100000,
        )
        recurring.refresh_item(con, item_id, today=datetime.date(2026, 11, 13))
        cyc = con.execute(
            "SELECT status, paid_txn FROM recurring_cycles WHERE recurring_id=? AND due_on='2026-11-10'",
            (item_id,),
        ).fetchone()
        self.assertEqual(cyc["status"], "paid")
        self.assertEqual(cyc["paid_txn"], 2)

    def test_partial_card_payment(self) -> None:
        con = _fresh()
        today = datetime.date(2026, 11, 25)
        recurring.observe(
            con,
            _make_msg(
                "c1",
                "2026-11-05T08:00+05:30",
                "CRED",
                "New bill for your HDFC Bank card XXXX-9021",
                "total amount due ₹10,000.00 minimum due ₹500.00 due date Nov 20, 2026 bill generated on Nov 05",
            ),
            today=today,
        )
        _insert_txn(
            con,
            10,
            merchant="CRED",
            merchant_key="out:cred club",
            category="Self Transfer",
            occurred_at="2026-11-18T12:00+05:30",
            amount=200000,
            method="Card bill",
            instrument="HDFC Bank •9021",
        )
        recurring.refresh(con, today=today, notify=False)
        item = con.execute("SELECT * FROM recurring WHERE ref='9021'").fetchone()
        view = recurring.item_view(con, item, today=today)
        self.assertEqual(view["state"], "partial")


class TestNotifications(unittest.TestCase):
    def test_notify_gating_argv_safety_and_dedupe(self) -> None:
        con = _fresh()
        today = datetime.date(2026, 11, 26)
        now = "2026-11-20T10:00+05:30"
        evil_name = 'Rentickle " & do shell script "x'
        cur = con.execute(
            """INSERT INTO recurring(
                   name, kind, category, status, source, confidence, cadence, due_day,
                   amount, amount_tolerance, started_on, remind_days, created_at, updated_at
               ) VALUES(?, 'subscription', 'Rent & Home', 'active', 'email', 'high', 'monthly', 27,
                        182203, 18220, '2026-10-01', 3, ?, ?)""",
            (evil_name, now, now),
        )
        recurring.refresh_item(con, int(cur.lastrowid), today=today)

        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))

        # Off by default
        self.assertEqual(recurring.notify(con, today=today, run=fake_run, platform="darwin"), 0)
        self.assertEqual(calls, [])

        # Enable setting, non-darwin -> 0
        con.execute("INSERT OR REPLACE INTO settings VALUES('recurring_notify', '1')")
        self.assertEqual(recurring.notify(con, today=today, run=fake_run, platform="linux"), 0)
        self.assertEqual(calls, [])

        # Enabled + darwin -> sends once with safe argv
        sent = recurring.notify(con, today=today, run=fake_run, platform="darwin")
        self.assertEqual(sent, 1)
        self.assertEqual(len(calls), 1)
        cmd = calls[0]
        end_idx = cmd.index("end run")
        script_tokens = cmd[: end_idx + 1]
        argv_tokens = cmd[end_idx + 1 :]
        for tok in script_tokens:
            self.assertNotIn(evil_name, tok)
        self.assertEqual(argv_tokens[0], "FlatSplit")
        self.assertIn(evil_name, argv_tokens[1])

        # Second call same day -> 0
        self.assertEqual(recurring.notify(con, today=today, run=fake_run, platform="darwin"), 0)
        self.assertEqual(len(calls), 1)


def _restore_at(val: str | None) -> str:
    return (val or "").replace("[at]", "@")


def _load_scrubbed_cases() -> list[dict]:
    data = json.loads(REAL_SCRUBBED_PATH.read_text(encoding="utf-8"))
    cases = []
    for c in data["cases"]:
        copied = copy.deepcopy(c)
        for field in ("sender", "subject", "text", "attachment_text"):
            if field in copied and copied[field] is not None:
                copied[field] = _restore_at(copied[field])
        cases.append(copied)
    cases.sort(key=lambda c: c.get("date") or "")
    return cases


class TestEngineFixesForRealData(unittest.TestCase):
    def test_real_scrubbed_scenario(self) -> None:
        con = _fresh()
        today = datetime.date(2026, 11, 26)
        cases = _load_scrubbed_cases()

        for c in cases:
            if c["id"] == "cred_due_reminder_cardless":
                continue
            parsed_msg = {
                "id": c["id"],
                "sender": c["sender"],
                "subject": c["subject"],
                "text": c["text"],
                "date": c["date"],
            }
            sigs = rules.parse(parsed_msg, attachment_text=c.get("attachment_text") or "")
            for sig in sigs:
                recurring.apply_signal(
                    con,
                    msg_id=c["id"],
                    at=c["date"],
                    sig=sig,
                    today=today,
                )

        recurring.refresh(con, today=today, notify=False)

        all_rows = con.execute("SELECT * FROM recurring ORDER BY id ASC").fetchall()
        self.assertEqual(len(all_rows), 5)

        views = [recurring.item_view(con, r, today=today) for r in all_rows]
        rentickle_active = [
            v
            for v in views
            if v["status"] == "active" and recurring._item_brand(con, con.execute("SELECT * FROM recurring WHERE id=?", (v["id"],)).fetchone()) == "rentickle"
        ]
        self.assertEqual(len(rentickle_active), 2)

        by_ref = {v["ref"]: v for v in views if v["ref"]}

        r101 = by_ref["800555101"]
        self.assertEqual(r101["amount"], 121500)
        self.assertEqual(r101["pay_method"], "auto-debit")
        self.assertEqual(r101["due_day"], 27)
        self.assertEqual(r101["next_due"], "2026-11-27")
        self.assertEqual(r101["state"], "due_soon")

        r104 = by_ref["800555104"]
        self.assertEqual(r104["amount"], 72216)
        self.assertEqual(r104["pay_method"], "link")
        self.assertTrue((r104["warning"] or "").startswith("Auto-debit failed"))
        self.assertEqual(r104["next_due"], "2026-11-27")

        rmj = by_ref["105999001"]
        self.assertEqual(rmj["amount"], 448400)
        self.assertEqual(rmj["due_day"], 5)
        self.assertEqual(rmj["next_due"], "2026-12-05")
        self.assertEqual(rmj["pay_method"], "link")
        self.assertTrue(bool(rmj["warning"]))

        tata = by_ref["BA4000000001"]
        self.assertEqual(tata["kind"], "utility")
        self.assertEqual(tata["cadence"], "yearly")
        self.assertEqual(tata["amount"], 1062000)
        self.assertEqual(tata["next_due"], "2027-10-20")

        card = by_ref["4821"]
        self.assertEqual(card["kind"], "card_bill")
        self.assertEqual(card["state"], "overdue")
        c_nov = con.execute(
            "SELECT * FROM recurring_cycles WHERE recurring_id=? AND due_on='2026-11-21'",
            (card["id"],),
        ).fetchone()
        self.assertIsNotNone(c_nov)
        self.assertEqual(c_nov["amount"], 1734200)
        self.assertEqual(c_nov["status"], "overdue")

        c_oct = con.execute(
            "SELECT * FROM recurring_cycles WHERE recurring_id=? AND due_on='2026-10-21'",
            (card["id"],),
        ).fetchone()
        self.assertIsNotNone(c_oct)
        self.assertEqual(c_oct["amount"], 12456000)

        summ = recurring.summary(con, today=today)
        self.assertEqual(summ["upcoming"][0]["id"], card["id"])
        self.assertEqual(summ["upcoming"][0]["state"], "overdue")

    def test_cardless_reminder_attaches_to_single_card(self) -> None:
        con = _fresh()
        cases = {c["id"]: c for c in _load_scrubbed_cases()}
        c_stmt = cases["cred_smart_statement_oct"]
        c_rem = cases["cred_due_reminder_cardless"]

        for sig in rules.parse(
            {
                "id": c_stmt["id"],
                "sender": c_stmt["sender"],
                "subject": c_stmt["subject"],
                "text": c_stmt["text"],
                "date": c_stmt["date"],
            }
        ):
            recurring.apply_signal(con, c_stmt["id"], c_stmt["date"], sig)

        items_before = con.execute("SELECT * FROM recurring").fetchall()
        self.assertEqual(len(items_before), 1)
        card_id = int(items_before[0]["id"])

        for sig in rules.parse(
            {
                "id": c_rem["id"],
                "sender": c_rem["sender"],
                "subject": c_rem["subject"],
                "text": c_rem["text"],
                "date": c_rem["date"],
            }
        ):
            recurring.apply_signal(con, c_rem["id"], c_rem["date"], sig)

        items_after = con.execute("SELECT * FROM recurring").fetchall()
        self.assertEqual(len(items_after), 1)
        sig_row = con.execute(
            "SELECT recurring_id FROM recurring_signals WHERE msg_id=?",
            (c_rem["id"],),
        ).fetchone()
        self.assertIsNotNone(sig_row)
        self.assertEqual(sig_row["recurring_id"], card_id)

    def test_cardless_reminder_adopted_when_card_appears_later(self) -> None:
        con = _fresh()
        cases = {c["id"]: c for c in _load_scrubbed_cases()}
        c_rem = cases["cred_due_reminder_cardless"]
        c_stmt = cases["cred_smart_statement_oct"]

        for sig in rules.parse(
            {
                "id": c_rem["id"],
                "sender": c_rem["sender"],
                "subject": c_rem["subject"],
                "text": c_rem["text"],
                "date": c_rem["date"],
            }
        ):
            recurring.apply_signal(con, c_rem["id"], c_rem["date"], sig)

        self.assertEqual(con.execute("SELECT COUNT(*) FROM recurring").fetchone()[0], 0)
        unlinked = con.execute(
            "SELECT recurring_id FROM recurring_signals WHERE msg_id=?",
            (c_rem["id"],),
        ).fetchone()
        self.assertIsNotNone(unlinked)
        self.assertIsNone(unlinked["recurring_id"])

        for sig in rules.parse(
            {
                "id": c_stmt["id"],
                "sender": c_stmt["sender"],
                "subject": c_stmt["subject"],
                "text": c_stmt["text"],
                "date": c_stmt["date"],
            }
        ):
            recurring.apply_signal(con, c_stmt["id"], c_stmt["date"], sig)

        card_row = con.execute("SELECT id FROM recurring WHERE ref='4821'").fetchone()
        self.assertIsNotNone(card_row)
        adopted = con.execute(
            "SELECT recurring_id FROM recurring_signals WHERE msg_id=?",
            (c_rem["id"],),
        ).fetchone()
        self.assertEqual(adopted["recurring_id"], card_row["id"])

    def test_mandate_links_by_closest_amount(self) -> None:
        con = _fresh()
        cases = {c["id"]: c for c in _load_scrubbed_cases()}
        c_ord_a = cases["rentickle_order_a"]
        c_ord_b = cases["rentickle_order_b"]
        c_man_a = cases["hdfc_mandate_accepted_a"]
        c_man_b = cases["hdfc_mandate_rejected_b"]

        for c in (c_ord_a, c_ord_b):
            for sig in rules.parse(
                {
                    "id": c["id"],
                    "sender": c["sender"],
                    "subject": c["subject"],
                    "text": c["text"],
                    "date": c["date"],
                }
            ):
                recurring.apply_signal(con, c["id"], c["date"], sig)

        self.assertEqual(con.execute("SELECT COUNT(*) FROM recurring").fetchone()[0], 2)

        for sig in rules.parse(
            {
                "id": c_man_a["id"],
                "sender": c_man_a["sender"],
                "subject": c_man_a["subject"],
                "text": c_man_a["text"],
                "date": c_man_a["date"],
            }
        ):
            recurring.apply_signal(con, c_man_a["id"], c_man_a["date"], sig)

        for sig in rules.parse(
            {
                "id": c_man_b["id"],
                "sender": c_man_b["sender"],
                "subject": c_man_b["subject"],
                "text": c_man_b["text"],
                "date": c_man_b["date"],
            }
        ):
            recurring.apply_signal(con, c_man_b["id"], c_man_b["date"], sig)

        self.assertEqual(con.execute("SELECT COUNT(*) FROM recurring").fetchone()[0], 2)

        item_a = con.execute("SELECT * FROM recurring WHERE ref='800555101'").fetchone()
        item_b = con.execute("SELECT * FROM recurring WHERE ref='800555104'").fetchone()
        self.assertEqual(item_a["pay_method"], "auto-debit")
        self.assertEqual(item_a["amount"], 121500)
        self.assertEqual(item_b["pay_method"], "link")
        self.assertEqual(item_b["amount"], 72216)

    def test_amount_rank_priority(self) -> None:
        con = _fresh()
        brand = "rentickle"
        # 1. Order rank 1 amount 115876
        recurring.apply_signal(
            con,
            "s1",
            "2026-10-23T09:00+05:30",
            {
                "kind": "order",
                "item_kind": "subscription",
                "brand": brand,
                "ref": "99001",
                "amount": 115876,
                "amount_rank": 1,
                "cadence": "monthly",
            },
        )
        item_id = con.execute("SELECT id FROM recurring WHERE ref='99001'").fetchone()["id"]
        self.assertEqual(
            con.execute("SELECT amount FROM recurring WHERE id=?", (item_id,)).fetchone()["amount"],
            115876,
        )

        # 2. Reminder rank 2 amount 115900 -> takes 115900
        recurring.apply_signal(
            con,
            "s2",
            "2026-11-15T09:00+05:30",
            {
                "kind": "reminder",
                "item_kind": "subscription",
                "brand": brand,
                "ref": "99001",
                "amount": 115900,
                "amount_rank": 2,
                "due_on": "2026-11-27",
            },
        )
        self.assertEqual(
            con.execute("SELECT amount FROM recurring WHERE id=?", (item_id,)).fetchone()["amount"],
            115900,
        )

        # 3. Later order signal rank 1 amount 49100 -> stays 115900
        recurring.apply_signal(
            con,
            "s3",
            "2026-11-20T09:00+05:30",
            {
                "kind": "order",
                "item_kind": "subscription",
                "brand": brand,
                "ref": "99001",
                "amount": 49100,
                "amount_rank": 1,
            },
        )
        self.assertEqual(
            con.execute("SELECT amount FROM recurring WHERE id=?", (item_id,)).fetchone()["amount"],
            115900,
        )

        # 4. Stated total rank 4 -> takes 125000
        recurring.apply_signal(
            con,
            "s4",
            "2026-11-21T09:00+05:30",
            {
                "kind": "order",
                "item_kind": "subscription",
                "brand": brand,
                "ref": "99001",
                "amount": 125000,
                "amount_rank": 4,
            },
        )
        self.assertEqual(
            con.execute("SELECT amount FROM recurring WHERE id=?", (item_id,)).fetchone()["amount"],
            125000,
        )

    def test_next_due_from_due_day_without_cycles(self) -> None:
        con = _fresh()
        today = datetime.date(2026, 11, 26)
        now = "2026-11-25T10:00+05:30"
        cur = con.execute(
            """INSERT INTO recurring(
                   name, kind, category, status, source, confidence, cadence, due_day,
                   amount, amount_tolerance, started_on, remind_days, created_at, updated_at
               ) VALUES('Manual Bill','utility','Bills & Utilities','active','manual','high','monthly',5,
                        50000,5000,'2026-11-01',3,?,?)""",
            (now, now),
        )
        item_id = int(cur.lastrowid)
        # Prevent cycle creation during this test by deleting cycles after refresh_item
        recurring.refresh_item(con, item_id, today=today)
        con.execute("DELETE FROM recurring_cycles WHERE recurring_id=?", (item_id,))
        # Simulate current is None even with no cycles by calling refresh_item when due_day set
        recurring.refresh_item(con, item_id, today=today)
        row = con.execute("SELECT next_due FROM recurring WHERE id=?", (item_id,)).fetchone()
        self.assertIsNotNone(row["next_due"])
        self.assertEqual(row["next_due"], "2026-12-05")

    def test_summary_upcoming_paid_last(self) -> None:
        con = _fresh()
        today = datetime.date(2026, 11, 26)
        now = "2026-11-01T10:00+05:30"

        def _mk_active(name: str, due_day: int, amt: int, mkey: str, started_on: str) -> int:
            r = con.execute(
                """INSERT INTO recurring(
                       name, kind, category, status, source, confidence, cadence, due_day,
                       amount, amount_tolerance, started_on, remind_days, created_at, updated_at
                   ) VALUES(?,'subscription','Rent & Home','active','email','high','monthly',?,
                            ?,1000,?,3,?,?)""",
                (name, due_day, amt, started_on, now, now),
            )
            iid = int(r.lastrowid)
            con.execute(
                "INSERT INTO recurring_payees VALUES(?,?,?,1,'2026-10-01',NULL)",
                (iid, mkey, mkey),
            )
            return iid

        # Email items: the first cycle falls on the first due day after started_on + 20 days.
        # Paid item: due 27 Nov (earlier than the due-soon item's 28 Nov), paid on 25 Nov -> state paid.
        id_paid = _mk_active("Paid Earlier", 27, 10000, "out:paid_earlier", "2026-11-01")
        _insert_txn(
            con,
            901,
            merchant="Paid Earlier",
            merchant_key="out:paid_earlier",
            occurred_at="2026-11-25T10:00+05:30",
            amount=10000,
        )
        # Upcoming item (15 Dec)
        id_up = _mk_active("Upcoming Item", 15, 20000, "out:upcoming_item", "2026-11-01")
        # Due soon item (28 Nov -> 2 days away, remind_days=3)
        id_soon = _mk_active("Due Soon Item", 28, 30000, "out:due_soon_item", "2026-11-01")
        # Overdue item (18 Nov, unpaid)
        id_over = _mk_active("Overdue Item", 18, 40000, "out:overdue_item", "2026-10-25")

        recurring.refresh(con, today=today, notify=False)
        summ = recurring.summary(con, today=today)
        self.assertEqual([u["state"] for u in summ["upcoming"]], ["overdue", "due_soon", "upcoming", "paid"])
        ordered_ids = [u["id"] for u in summ["upcoming"]]
        self.assertEqual(ordered_ids, [id_over, id_soon, id_up, id_paid])


if __name__ == "__main__":
    unittest.main()
