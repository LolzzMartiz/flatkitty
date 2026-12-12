"""Reconciliation fixes from the 2026-12-05 recurring audit (R2-R7, R9, reminders). Synthetic data only."""

from __future__ import annotations

import datetime
import sqlite3
import unittest

from app import db, recurring, recurring_rules as rules


def _fresh() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    db.apply_schema(con)
    return con


def _txn(con, txn_id, *, merchant="Merchant", merchant_key="out:merchant", category="Other",
         occurred_at="2026-11-01T10:00+05:30", amount=10000, method="UPI", instrument="", status="ok"):
    con.execute(
        """INSERT INTO txns(id, direction, merchant, merchant_key, category, occurred_at, amount, method,
                            instrument, status, source, created_at, updated_at)
           VALUES(?, 'out', ?, ?, ?, ?, ?, ?, ?, ?, 'email', ?, ?)""",
        (txn_id, merchant, merchant_key, category, occurred_at, amount, method, instrument, status,
         occurred_at, occurred_at),
    )


def _stmt_msg(msg_id, date, last4, total, due, received=None, bank="AXIS"):
    extra = f" Payments/Credits Received ₹{received:,.2f}." if received is not None else ""
    return {
        "id": msg_id,
        "sender": "Card Alerts <alerts@bank.example>",
        "subject": f"Your {bank} Credit Card Statement",
        "text": f"{bank} Credit Card ending {last4} monthly statement. Total Amount Due ₹{total:,.2f}. "
                f"Minimum Amount Due ₹{total / 20:,.2f}. Payment Due Date {due}.{extra}",
        "date": date,
    }


class CardStatementClosesPreviousCycle(unittest.TestCase):
    """R3: the next statement's 'payment received' closes the previous cycle when no payment email came."""

    def _apply(self, con, msg):
        for sig in rules.parse(msg):
            recurring.apply_signal(con, msg["id"], msg["date"], sig)

    def test_rule_reads_payment_received(self) -> None:
        sigs = rules.parse(_stmt_msg("m2", "2026-08-03T09:00+05:30", "4321", 2500, "21 Aug 2026", received=12345.0))
        self.assertEqual(len(sigs), 1)
        self.assertEqual(sigs[0]["payment_received"], 1234500)
        none = rules.parse(_stmt_msg("m1", "2026-07-03T09:00+05:30", "4321", 12345, "21 Jul 2026"))
        self.assertIsNone(none[0]["payment_received"])

    def test_previous_cycle_paid_from_statement(self) -> None:
        con = _fresh()
        self._apply(con, _stmt_msg("m1", "2026-07-03T09:00+05:30", "4321", 12345, "21 Jul 2026"))
        item = con.execute("SELECT * FROM recurring WHERE kind='card_bill'").fetchone()
        recurring.refresh_item(con, item["id"], today=datetime.date(2026, 7, 25))
        cyc = con.execute("SELECT * FROM recurring_cycles WHERE due_on='2026-07-21'").fetchone()
        self.assertEqual(cyc["status"], "overdue")

        self._apply(con, _stmt_msg("m2", "2026-08-03T09:00+05:30", "4321", 2500, "21 Aug 2026", received=12345.0))
        cyc = con.execute("SELECT * FROM recurring_cycles WHERE due_on='2026-07-21'").fetchone()
        self.assertEqual(cyc["status"], "paid")
        self.assertEqual(cyc["paid_amount"], 1234500)
        self.assertIsNone(cyc["paid_txn"])
        self.assertIn("next statement", cyc["note"])
        nxt = con.execute("SELECT * FROM recurring_cycles WHERE due_on='2026-08-21'").fetchone()
        self.assertNotEqual(nxt["status"], "paid")

    def test_small_payment_received_does_not_close(self) -> None:
        con = _fresh()
        self._apply(con, _stmt_msg("m1", "2026-07-03T09:00+05:30", "4321", 12345, "21 Jul 2026"))
        self._apply(con, _stmt_msg("m2", "2026-08-03T09:00+05:30", "4321", 2500, "21 Aug 2026", received=100.0))
        cyc = con.execute("SELECT * FROM recurring_cycles WHERE due_on='2026-07-21'").fetchone()
        self.assertNotIn(cyc["status"], {"paid", "partial"})


class PlanAmountVsAddons(unittest.TestCase):
    """R4: top-ups and partial invoices never overwrite the plan amount; price change needs proof."""

    def _sig(self, con, msg_id, at, **kw):
        base = {"item_kind": "subscription", "brand": "rentickle", "ref": "70001", "cadence": "monthly"}
        base.update(kw)
        return recurring.apply_signal(con, msg_id, at, base)

    def test_small_recharge_is_addon_on_yearly_plan(self) -> None:
        con = _fresh()
        recurring.apply_signal(con, "y1", "2026-03-10T10:00+05:30", {
            "kind": "started", "item_kind": "utility", "brand": "tata play fiber", "ref": "ACC900",
            "amount": 900000, "amount_rank": 4, "started_on": "2026-03-10", "cadence": "yearly"})
        msg = {"id": "y2", "sender": "Tata Play Fiber <notifications@tataplayfiber.com>",
               "subject": "Payment Invoice for your Tata Play Fiber account", "date": "2026-04-18T10:00+05:30",
               "text": "Your Tata Play Fiber account ACC900 has been credited with a recharge of 120.00."}
        for sig in rules.parse(msg):
            recurring.apply_signal(con, msg["id"], msg["date"], sig)
        item = con.execute("SELECT * FROM recurring").fetchone()
        self.assertEqual(item["amount"], 900000)
        self.assertIsNone(item["note"])
        kinds = {r["msg_id"]: r["kind"] for r in con.execute("SELECT msg_id, kind FROM recurring_signals")}
        self.assertEqual(kinds["y2"], "addon")
        view = recurring.item_view(con, item, today=datetime.date(2026, 4, 20))
        self.assertEqual([a["amount"] for a in view["addons"]], [12000])

    def test_rounding_is_not_a_price_change(self) -> None:
        con = _fresh()
        self._sig(con, "r1", "2026-03-01T10:00+05:30", kind="mandate", amount=115876)
        item_id = self._sig(con, "r2", "2026-03-20T10:00+05:30", kind="order", amount=115900, amount_rank=4)
        item = con.execute("SELECT * FROM recurring WHERE id=?", (item_id,)).fetchone()
        self.assertEqual(item["amount"], 115900)
        self.assertIsNone(item["note"])

    def test_price_change_needs_two_cycles(self) -> None:
        con = _fresh()
        item_id = self._sig(con, "p1", "2026-03-01T10:00+05:30", kind="order", amount=100000, amount_rank=2)
        self._sig(con, "p2", "2026-04-20T10:00+05:30", kind="reminder", amount=120000, due_on="2026-04-27")
        item = con.execute("SELECT * FROM recurring WHERE id=?", (item_id,)).fetchone()
        self.assertEqual(item["amount"], 100000)
        self.assertIsNone(item["note"])
        self._sig(con, "p3", "2026-05-20T10:00+05:30", kind="reminder", amount=120000, due_on="2026-05-27")
        item = con.execute("SELECT * FROM recurring WHERE id=?", (item_id,)).fetchone()
        self.assertEqual(item["amount"], 120000)
        self.assertEqual(item["note"], "Price changed from ₹1,000")

    def test_explicit_plan_change_email(self) -> None:
        con = _fresh()
        item_id = self._sig(con, "c1", "2026-03-01T10:00+05:30", kind="order", amount=100000, amount_rank=4)
        msg = {"id": "c2", "sender": "Rentickle <care@rentickle.com>", "subject": "Rent revision for your plan",
               "date": "2026-04-02T10:00+05:30",
               "text": "Your revised monthly rent ₹1,300.00 applies from next cycle."}
        sigs = rules.parse(msg)
        self.assertEqual(sigs[0]["kind"], "plan_change")
        self.assertTrue(sigs[0]["plan_change"])
        for sig in sigs:
            recurring.apply_signal(con, msg["id"], msg["date"], sig)
        item = con.execute("SELECT * FROM recurring WHERE id=?", (item_id,)).fetchone()
        self.assertEqual(item["amount"], 130000)
        self.assertEqual(item["note"], "Price changed from ₹1,000")


class YearlyDueDateSingleSource(unittest.TestCase):
    """R5: an email-stated renewal date drives due_day, ends_on, next_due and the cycles."""

    def test_annexure_date_wins_everywhere(self) -> None:
        con = _fresh()
        recurring.apply_signal(con, "a1", "2026-01-25T10:00+05:30", {
            "kind": "started", "item_kind": "utility", "brand": "tata play fiber", "ref": "ACC77",
            "amount": 600000, "amount_rank": 4, "started_on": "2026-01-25", "cadence": "yearly",
            "tenure_months": 12})
        recurring.apply_signal(con, "a2", "2026-01-25T12:00+05:30", {
            "kind": "order", "item_kind": "utility", "brand": "tata play fiber", "ref": "ACC77",
            "due_on": "2027-01-20", "started_on": "2026-01-25", "tenure_months": 12, "cadence": "yearly"})
        item_id = con.execute("SELECT id FROM recurring").fetchone()["id"]
        recurring.refresh_item(con, item_id, today=datetime.date(2026, 6, 1))
        item = con.execute("SELECT * FROM recurring WHERE id=?", (item_id,)).fetchone()
        dues = [r["due_on"] for r in con.execute("SELECT due_on FROM recurring_cycles ORDER BY due_on")]
        self.assertEqual(dues, ["2027-01-20"])
        self.assertEqual(item["next_due"], "2027-01-20")
        self.assertEqual(item["due_day"], 20)
        self.assertEqual(item["ends_on"], "2027-01-20")

        # 15-day renewal heads-up
        recurring.refresh_item(con, item_id, today=datetime.date(2027, 1, 7))
        cyc = con.execute("SELECT status FROM recurring_cycles WHERE due_on='2027-01-20'").fetchone()
        self.assertEqual(cyc["status"], "due_soon")

        # A missed renewal stays visible (overdue), the item does not silently end
        recurring.refresh_item(con, item_id, today=datetime.date(2027, 2, 10))
        item = con.execute("SELECT * FROM recurring WHERE id=?", (item_id,)).fetchone()
        self.assertEqual(item["status"], "active")
        cyc = con.execute("SELECT status FROM recurring_cycles WHERE due_on='2027-01-20'").fetchone()
        self.assertEqual(cyc["status"], "overdue")
        self.assertNotIn("2027-01-25", [r["due_on"] for r in con.execute("SELECT due_on FROM recurring_cycles")])


class RentHintPayees(unittest.TestCase):
    """R6: the rent suggestion gets the person paid in the 1st-5th window in 2+ months as payee."""

    def test_rent_hint_attaches_repeat_window_payee(self) -> None:
        con = _fresh()
        _txn(con, 1, merchant="Typed Rent", merchant_key="out:typed rent", category="Rent & Home",
             occurred_at="2026-05-02T12:00+05:30", amount=3000000)
        _txn(con, 2, merchant="Synth Owner", merchant_key="out:synth.owner@upi", category="Money to People",
             occurred_at="2026-04-03T12:00+05:30", amount=3000000)
        _txn(con, 3, merchant="Synth Owner", merchant_key="out:synth.owner@upi", category="Money to People",
             occurred_at="2026-05-04T12:00+05:30", amount=3000000)
        _txn(con, 4, merchant="One Off Friend", merchant_key="out:friend@upi", category="Money to People",
             occurred_at="2026-05-03T12:00+05:30", amount=900000)
        item_id = recurring.rent_hint(con, today=datetime.date(2026, 5, 20))
        self.assertIsNotNone(item_id)
        keys = [r["merchant_key"] for r in con.execute(
            "SELECT merchant_key FROM recurring_payees WHERE recurring_id=?", (item_id,))]
        self.assertEqual(keys, ["out:synth.owner@upi"])

    def test_existing_payeeless_suggestion_gets_payee_later(self) -> None:
        con = _fresh()
        con.execute(
            """INSERT INTO recurring(name, kind, category, status, source, confidence, cadence, due_day,
                                     due_window_end, amount, ref, created_at, updated_at)
               VALUES('Rent','rent','Rent & Home','suggested','pattern','low','monthly',1,5,3000000,
                      'pattern:rent-hint','2026-04-01','2026-04-01')""")
        for i, d in enumerate(("2026-04-02", "2026-05-02"), start=1):
            _txn(con, i, merchant="Synth Owner", merchant_key="out:synth.owner@upi",
                 category="Money to People", occurred_at=f"{d}T12:00+05:30", amount=3000000)
        self.assertIsNone(recurring.rent_hint(con, today=datetime.date(2026, 5, 20)))
        n = con.execute("SELECT COUNT(*) FROM recurring_payees").fetchone()[0]
        self.assertEqual(n, 1)


class PrepaidAndInvoiceOnly(unittest.TestCase):
    """R7: prepaid plans (one recharge, validity notices) and invoice-only monthly subscriptions."""

    def test_single_prepaid_recharge_suggests_plan(self) -> None:
        con = _fresh()
        _txn(con, 1, merchant="Reliance Jio", merchant_key="out:reliance jio", category="Bills & Utilities",
             occurred_at="2026-03-01T10:00+05:30", amount=66600)
        _txn(con, 2, merchant="Reliance Jio", merchant_key="out:reliance jio", category="Bills & Utilities",
             occurred_at="2026-03-20T10:00+05:30", amount=3900)  # data add-on: ignored
        ids = recurring.detect_prepaid(con, today=datetime.date(2026, 4, 1))
        self.assertEqual(len(ids), 1)
        item = con.execute("SELECT * FROM recurring WHERE id=?", (ids[0],)).fetchone()
        self.assertEqual((item["status"], item["cadence"], item["every_days"]), ("suggested", "days", 84))
        self.assertEqual(item["amount"], 66600)
        self.assertEqual(item["next_due"], "2026-05-24")
        self.assertEqual(recurring.detect_prepaid(con, today=datetime.date(2026, 4, 1)), [])  # idempotent

    def test_validity_notice_creates_prepaid_suggestion_with_cycle(self) -> None:
        con = _fresh()
        msg = {"id": "v1", "sender": "Jio <care@jio.com>", "subject": "Your plan is expiring soon",
               "date": "2026-05-20T10:00+05:30",
               "text": "Your Jio plan expires on 24 May 2026. Recharge with ₹666 to stay connected."}
        sigs = rules.parse(msg)
        self.assertEqual(sigs[0]["kind"], "validity")
        self.assertEqual(sigs[0]["due_on"], "2026-05-24")
        for sig in sigs:
            recurring.apply_signal(con, msg["id"], msg["date"], sig)
        item = con.execute("SELECT * FROM recurring").fetchone()
        self.assertEqual((item["status"], item["cadence"], item["every_days"]), ("suggested", "days", 84))
        self.assertEqual(item["name"], "Jio prepaid")
        cyc = con.execute("SELECT due_on, amount FROM recurring_cycles").fetchone()
        self.assertEqual((cyc["due_on"], cyc["amount"]), ("2026-05-24", 66600))

    def _invoice(self, msg_id, ym, date, amount="₹1,250.00"):
        return {"id": msg_id, "sender": "Synth Cloud <billing@synthcloud.example>",
                "subject": f"Your {ym} invoice is available", "date": date,
                "text": f"Hello, your invoice for {ym} is ready. Total {amount}. It was charged to your card on file."}

    def test_invoice_only_needs_two_months(self) -> None:
        con = _fresh()
        m1 = self._invoice("i1", "2026-03", "2026-04-01T08:00+05:30")
        sig1 = rules.parse(m1)
        self.assertEqual(sig1[0]["kind"], "invoice")
        self.assertEqual(sig1[0]["ref"], "invoice:synthcloud")
        self.assertIsNone(recurring.apply_signal(con, m1["id"], m1["date"], sig1[0]))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM recurring").fetchone()[0], 0)

        m2 = self._invoice("i2", "2026-04", "2026-05-01T08:00+05:30", amount="₹1,310.00")
        item_id = recurring.apply_signal(con, m2["id"], m2["date"], rules.parse(m2)[0])
        self.assertIsNotNone(item_id)
        item = con.execute("SELECT * FROM recurring WHERE id=?", (item_id,)).fetchone()
        self.assertEqual(item["status"], "suggested")
        self.assertIn("Invoice-only", item["note"])
        cycles = {r["due_on"]: r for r in con.execute("SELECT * FROM recurring_cycles WHERE recurring_id=?", (item_id,))}
        self.assertEqual(set(cycles), {"2026-04-01", "2026-05-01"})
        self.assertTrue(all(c["status"] == "paid" for c in cycles.values()))
        self.assertEqual(cycles["2026-04-01"]["amount"], 125000)

    def test_order_invoice_without_period_is_ignored(self) -> None:
        msg = {"id": "o1", "sender": "Shop <orders@shop.example>", "subject": "Invoice for your order #4471",
               "date": "2026-04-01T08:00+05:30", "text": "Total ₹499.00"}
        self.assertEqual(rules.parse(msg), [])


class CardReissueLink(unittest.TestCase):
    """R9: an old card's last statement then a new same-bank card's first, same limit -> suggest, never merge."""

    def _stmt(self, con, msg_id, date, last4, due, limit=None, bank="AXIS"):
        lim = f" Credit Limit ₹{limit:,.2f}." if limit else ""
        msg = _stmt_msg(msg_id, date, last4, 5000, due, bank=bank)
        msg["text"] += lim
        for sig in rules.parse(msg):
            recurring.apply_signal(con, msg_id, date, sig)

    def test_suggests_link_and_does_not_merge(self) -> None:
        con = _fresh()
        self._stmt(con, "o1", "2026-05-03T09:00+05:30", "1111", "21 May 2026", limit=200000)
        self._stmt(con, "o2", "2026-06-03T09:00+05:30", "1111", "21 Jun 2026", limit=200000)
        self._stmt(con, "n1", "2026-07-03T09:00+05:30", "2222", "21 Jul 2026", limit=200000)
        sugg = recurring.reissue_suggestions(con)
        self.assertEqual(len(sugg), 1)
        old_id = con.execute("SELECT id FROM recurring WHERE ref='1111'").fetchone()["id"]
        new_id = con.execute("SELECT id FROM recurring WHERE ref='2222'").fetchone()["id"]
        self.assertEqual((sugg[0]["old_id"], sugg[0]["new_id"]), (old_id, new_id))
        self.assertTrue(sugg[0]["same_limit"])
        statuses = [r["status"] for r in con.execute("SELECT status FROM recurring")]
        self.assertEqual(statuses, ["active", "active"])  # no auto-merge
        item = con.execute("SELECT * FROM recurring WHERE id=?", (new_id,)).fetchone()
        self.assertEqual(recurring.item_view(con, item, today=datetime.date(2026, 7, 5))["reissue"][0]["old_id"], old_id)

    def test_no_link_on_different_limit_bank_or_both_live(self) -> None:
        con = _fresh()
        self._stmt(con, "o1", "2026-06-03T09:00+05:30", "1111", "21 Jun 2026", limit=200000)
        self._stmt(con, "n1", "2026-07-03T09:00+05:30", "2222", "21 Jul 2026", limit=90000)
        self._stmt(con, "x1", "2026-07-03T09:00+05:30", "3333", "21 Jul 2026", bank="SBI")
        self.assertEqual(recurring.reissue_suggestions(con), [])
        con2 = _fresh()
        self._stmt(con2, "o1", "2026-06-03T09:00+05:30", "1111", "21 Jun 2026")
        self._stmt(con2, "n1", "2026-07-03T09:00+05:30", "2222", "21 Jul 2026")
        self._stmt(con2, "o2", "2026-07-04T09:00+05:30", "1111", "22 Jul 2026")  # old card still billed
        self.assertEqual(recurring.reissue_suggestions(con2), [])


class SmarterReminders(unittest.TestCase):
    """T-0559: auto-debit heads-up, statement arrival, did-you-pay with candidates, renewal heads-up."""

    def _item(self, con, name, *, due_day, amount, pay_method=None, cadence="monthly", kind="subscription",
              started_on="2026-01-01", warning=None):
        cur = con.execute(
            """INSERT INTO recurring(name, kind, category, status, source, confidence, cadence, due_day, amount,
                                     amount_tolerance, pay_method, started_on, remind_days, warning,
                                     created_at, updated_at)
               VALUES(?, ?, 'Other', 'active', 'manual', 'high', ?, ?, ?, ?, ?, ?, 3, ?, '2026-06-01', '2026-06-01')""",
            (name, kind, cadence, due_day, amount, recurring.default_tolerance(amount), pay_method, started_on,
             warning),
        )
        return int(cur.lastrowid)

    def test_auto_debit_heads_up_and_no_overdue_nag(self) -> None:
        con = _fresh()
        item_id = self._item(con, "Synth Rental", due_day=10, amount=150000, pay_method="auto-debit")
        recurring.refresh_item(con, item_id, today=datetime.date(2026, 6, 8))
        self.assertEqual(recurring.reminders(con, today=datetime.date(2026, 6, 8)), [])  # 2 days out: quiet
        recurring.refresh_item(con, item_id, today=datetime.date(2026, 6, 9))
        rems = recurring.reminders(con, today=datetime.date(2026, 6, 9))
        self.assertEqual(len(rems), 1)
        self.assertIn("will auto-debit on 2026-06-10, keep balance", rems[0]["body"])
        recurring.refresh_item(con, item_id, today=datetime.date(2026, 6, 20))
        self.assertEqual(recurring.reminders(con, today=datetime.date(2026, 6, 20)), [])
        con.execute("UPDATE recurring SET warning='Auto-debit failed: mandate rejected' WHERE id=?", (item_id,))
        rems = recurring.reminders(con, today=datetime.date(2026, 6, 20))
        self.assertEqual([r["key"] for r in rems], [f"{item_id}:failed"])

    def test_did_you_pay_names_candidate(self) -> None:
        con = _fresh()
        item_id = self._item(con, "Synth Gym", due_day=3, amount=200000)
        con.execute(
            """INSERT INTO recurring_payees(recurring_id, merchant_key, label, active) VALUES(?, 'out:synth gym', 'Synth Gym', 1)""",
            (item_id,))
        recurring.refresh_item(con, item_id, today=datetime.date(2026, 6, 20))
        # Paid 13 days late: outside the matcher's window, still a likely candidate (within 20 days)
        _txn(con, 1, merchant="Synth Gym", merchant_key="out:synth gym", occurred_at="2026-06-18T10:00+05:30",
             amount=190000)
        con.execute("UPDATE txns SET occurred_at='2026-06-21T10:00+05:30'")
        con.execute("UPDATE txns SET status='ok'")
        rems = recurring.reminders(con, today=datetime.date(2026, 6, 22))
        bodies = [r["body"] for r in rems]
        self.assertTrue(any(b.startswith("Did you pay Synth Gym?") and "2026-06-21" in b for b in bodies), bodies)

    def test_statement_arrival_alert_once_per_statement(self) -> None:
        con = _fresh()
        msg = _stmt_msg("s1", "2026-06-03T09:00+05:30", "4321", 8000, "21 Jun 2026")
        msg["text"] += " Statement Date 03 Jun 2026."
        for sig in rules.parse(msg):
            recurring.apply_signal(con, msg["id"], msg["date"], sig)
        item_id = con.execute("SELECT id FROM recurring").fetchone()["id"]
        con.execute("UPDATE recurring_cycles SET opened_on='2026-06-03'")
        recurring.refresh_item(con, item_id, today=datetime.date(2026, 6, 4))
        rems = recurring.reminders(con, today=datetime.date(2026, 6, 4))
        stmt = [r for r in rems if r["key"].endswith(":stmt")]
        self.assertEqual(len(stmt), 1)
        self.assertIn("due 2026-06-21", stmt[0]["body"])
        self.assertEqual(stmt[0]["stamp"], "2026-06-21")

    def test_yearly_renewal_heads_up(self) -> None:
        con = _fresh()
        item_id = self._item(con, "Synth Fiber", due_day=None, amount=900000, cadence="yearly",
                             started_on="2025-07-01")
        recurring.refresh_item(con, item_id, today=datetime.date(2026, 6, 20))
        rems = recurring.reminders(con, today=datetime.date(2026, 6, 20))
        self.assertEqual(len(rems), 1)
        self.assertIn("renews in 11 days", rems[0]["body"])

    def test_notify_delivers_reminders_once(self) -> None:
        con = _fresh()
        item_id = self._item(con, "Synth Rental", due_day=10, amount=150000, pay_method="auto-debit")
        recurring.refresh_item(con, item_id, today=datetime.date(2026, 6, 9))
        con.execute("INSERT OR REPLACE INTO settings VALUES('recurring_notify', '1')")
        calls = []
        sent = recurring.notify(con, today=datetime.date(2026, 6, 9), run=lambda cmd, **kw: calls.append(cmd),
                                platform="darwin")
        self.assertEqual(sent, 1)
        self.assertIn("keep balance", calls[0][-1])
        self.assertEqual(recurring.notify(con, today=datetime.date(2026, 6, 9), run=lambda c, **k: None,
                                          platform="darwin"), 0)


if __name__ == "__main__":
    unittest.main()
