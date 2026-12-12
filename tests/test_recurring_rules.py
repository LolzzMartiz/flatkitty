"""Unit tests for app.recurring_rules."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from app import recurring_rules


def _matches_backfill_query(query: str, sender: str, subject: str) -> bool:
    """Recursive-descent matcher for BACKFILL_QUERY clauses against (sender, subject)."""
    tokens = re.findall(r"from:|subject:|\(|\)|\bOR\b|\"[^\"]*\"|[^\s()]+", query)
    pos = 0
    s_low = (sender or "").lower()
    sub_low = (subject or "").lower()

    def _eval_term(field: str | None, tok: str) -> bool:
        val = tok[1:-1] if (len(tok) >= 2 and tok[0] == '"' and tok[-1] == '"') else tok
        needle = val.lower()
        if not needle:
            return True
        if field == "from":
            return needle in s_low
        if field == "subject":
            return needle in sub_low
        return needle in s_low or needle in sub_low

    def _parse_or(field: str | None = None) -> bool:
        res = _parse_and(field)
        nonlocal pos
        while pos < len(tokens) and tokens[pos] == "OR":
            pos += 1
            res = _parse_and(field) or res
        return res

    def _parse_and(field: str | None = None) -> bool:
        nonlocal pos
        parts: list[bool] = []
        while pos < len(tokens) and tokens[pos] not in (")", "OR"):
            tok = tokens[pos]
            if tok in ("from:", "subject:"):
                pos += 1
                sub_field = tok[:-1]
                if pos < len(tokens) and tokens[pos] == "(":
                    pos += 1
                    parts.append(_parse_or(sub_field))
                    if pos < len(tokens) and tokens[pos] == ")":
                        pos += 1
                elif pos < len(tokens):
                    parts.append(_eval_term(sub_field, tokens[pos]))
                    pos += 1
            elif tok == "(":
                pos += 1
                parts.append(_parse_or(field))
                if pos < len(tokens) and tokens[pos] == ")":
                    pos += 1
            else:
                parts.append(_eval_term(field, tok))
                pos += 1
        return all(parts) if parts else True

    return _parse_or(None)


class TestRecurringRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        fixture_path = (
            Path(__file__).resolve().parent / "fixtures" / "recurring" / "emails.json"
        )
        data = json.loads(fixture_path.read_text(encoding="utf-8"))
        cls.cases = data["cases"]
        cls.by_name = {c["name"]: c for c in cls.cases}

        real_path = (
            Path(__file__).resolve().parent / "fixtures" / "recurring" / "real_scrubbed.json"
        )
        cls.real_data = json.loads(real_path.read_text(encoding="utf-8"))
        cls.real_cases = cls.real_data["cases"]

    def test_fixture_cases(self) -> None:
        expected_keys = {
            "kind",
            "item_kind",
            "brand",
            "ref",
            "amount",
            "amount_rank",
            "min_due",
            "deposit",
            "due_on",
            "statement_on",
            "started_on",
            "due_day",
            "tenure_months",
            "cadence",
            "pay_method",
            "warning",
            "card_bank",
            "card_last4",
            "detail",
            "payment_received",
            "plan_change",
        }
        for case in self.cases:
            name = case["name"]
            with self.subTest(case=name):
                msg = {
                    "id": name,
                    "sender": case["sender"],
                    "subject": case["subject"],
                    "text": case["text"],
                    "date": case["date"],
                }
                signals = recurring_rules.parse(msg, case.get("attachment_text", ""))
                expect_list = case["expect"]
                self.assertEqual(len(signals), len(expect_list))
                for sig in signals:
                    self.assertEqual(set(sig.keys()), expected_keys)
                    self.assertLessEqual(len(sig["detail"]), 160)
                for sig, exp in zip(signals, expect_list):
                    for key, val in exp.items():
                        if key == "warning_contains":
                            self.assertIsNotNone(sig["warning"])
                            self.assertIn(val.lower(), sig["warning"].lower())
                        else:
                            self.assertEqual(sig[key], val)

    def test_brand_of(self) -> None:
        self.assertEqual(
            recurring_rules.brand_of("out:ava lifestyle products servic"),
            "rentickle",
        )
        self.assertEqual(recurring_rules.brand_of("Rentmojo"), "rentomojo")
        self.assertEqual(
            recurring_rules.brand_of("AVA LIFESTYLE PRODUCTS & SERVICES P L"),
            "rentickle",
        )
        self.assertIsNone(recurring_rules.brand_of("out:swiggy"))
        self.assertIsNone(recurring_rules.brand_of("furlencox"))
        self.assertEqual(
            recurring_rules.brand_of("Furlenco <noreply>"),
            "furlenco",
        )

    def test_is_card_payment_key(self) -> None:
        self.assertTrue(recurring_rules.is_card_payment_key("out:card bill sbi card"))
        self.assertTrue(recurring_rules.is_card_payment_key("out:dreamplug paytech"))
        self.assertTrue(recurring_rules.is_card_payment_key("pyu*dreamplug"))
        self.assertFalse(recurring_rules.is_card_payment_key("out:dreamplug service"))
        self.assertFalse(recurring_rules.is_card_payment_key("out:swiggy"))

    def test_card_ident(self) -> None:
        self.assertEqual(recurring_rules.card_ident("SBI Card"), ("SBI", None))
        self.assertEqual(recurring_rules.card_ident("HDFC Bank •9999"), ("HDFC", "9999"))
        self.assertEqual(recurring_rules.card_ident("Card XXXX-5511"), (None, "5511"))
        self.assertEqual(
            recurring_rules.card_ident("Axis card ending with 9876"),
            ("AXIS", "9876"),
        )
        self.assertEqual(
            recurring_rules.card_ident("consumer number XXXXXXXX5511"),
            (None, "5511"),
        )

    def test_needs_attachments(self) -> None:
        rmj = self.by_name["rentomojo_order_pdf"]
        tata = self.by_name["tata_annexure"]
        cred = self.by_name["cred_sbi_statement"]
        self.assertTrue(recurring_rules.needs_attachments(rmj["sender"], rmj["subject"]))
        self.assertTrue(recurring_rules.needs_attachments(tata["sender"], tata["subject"]))
        self.assertFalse(recurring_rules.needs_attachments(cred["sender"], cred["subject"]))
        self.assertFalse(
            recurring_rules.needs_attachments("Rentomojo", "Your card has been unlisted")
        )

    def test_backfill_query_excludes_broad_hdfc_bank_sender(self) -> None:
        self.assertNotIn('from:"HDFC Bank"', recurring_rules.BACKFILL_QUERY)
        self.assertIn("from:cred", recurring_rules.BACKFILL_QUERY)

    def test_malformed_and_empty_inputs(self) -> None:
        empty_res = recurring_rules.parse(
            {
                "id": "x",
                "sender": "",
                "subject": "",
                "text": "",
                "date": "2026-11-01T00:00+05:30",
            }
        )
        self.assertEqual(empty_res, [])

        garbage_res = recurring_rules.parse(
            {
                "id": "g",
                "sender": "CRED",
                "subject": "New bill for your SBI card XXXX-5511",
                "text": "Total amount due Rs. abc due date 99/99/9999",
                "date": "2026-11-01T00:00+05:30",
            }
        )
        self.assertEqual(len(garbage_res), 1)
        self.assertIsNone(garbage_res[0]["amount"])
        self.assertIsNone(garbage_res[0]["due_on"])

    def test_card_ident_bullets(self) -> None:
        self.assertEqual(recurring_rules.card_ident("HDFC Bank •••• 4821"), ("HDFC", "4821"))

    def test_backfill_query_covers_real_senders(self) -> None:
        for item in self.real_data.get("backfill_query_must_match", []):
            sender = item["sender"].replace("[at]", "@")
            subject = item["subject"].replace("[at]", "@")
            with self.subTest(sender=sender, subject=subject):
                self.assertTrue(
                    _matches_backfill_query(recurring_rules.BACKFILL_QUERY, sender, subject)
                )
        self.assertFalse(
            _matches_backfill_query(
                recurring_rules.BACKFILL_QUERY,
                "CRED <protect[at]cred.club>".replace("[at]", "@"),
                "Flat 50% off on your next order",
            )
        )

    def test_needs_attachments_real(self) -> None:
        for item in self.real_data.get("needs_attachments_true", []):
            sender = item["sender"].replace("[at]", "@")
            subject = item["subject"].replace("[at]", "@")
            with self.subTest(sender=sender, subject=subject):
                self.assertTrue(recurring_rules.needs_attachments(sender, subject))

    def test_real_formats(self) -> None:
        for case in self.real_cases:
            cid = case["id"]
            with self.subTest(id=cid):
                sender = case["sender"].replace("[at]", "@")
                subject = case["subject"].replace("[at]", "@")
                text = case["text"].replace("[at]", "@")
                att = case.get("attachment_text", "").replace("[at]", "@")
                msg = {
                    "id": cid,
                    "sender": sender,
                    "subject": subject,
                    "text": text,
                    "date": case["date"],
                }
                signals = recurring_rules.parse(msg, attachment_text=att)
                expect_list = case["expect"]
                self.assertEqual(len(signals), len(expect_list))
                for sig, exp in zip(signals, expect_list):
                    for key, val in exp.items():
                        if key == "detail_contains":
                            self.assertIn(val, sig["detail"])
                        elif key == "detail_not_contains":
                            self.assertNotIn(val, sig["detail"])
                        elif key == "warning_startswith":
                            self.assertIsNotNone(sig["warning"])
                            self.assertTrue(sig["warning"].startswith(val))
                        else:
                            self.assertEqual(sig[key], val)


if __name__ == "__main__":
    unittest.main()


class TestRentickleRealOrderLayout(unittest.TestCase):
    """The real Rentickle order mail (layout kept, values scrubbed): qty-inclusive subtotal, GST ₹0 on the free first
    month, so the monthly amount is subtotal × 1.18, never the per-item price."""

    TEXT = ("Your order #900000111\n Placed on October 2, 2026 9:25:19 AM IST\nItem\nSku\nQty\nPrice\nRefundable Deposit\n"
            "Protection Fee\nSofa 3 seater\nTenure\n 12 Months\nPayment Plan\n Monthly\nProtection Plan\n No Protect\n"
            "SOFA3-T12-monthly-no_protect\n2\n₹400.00\n per month\n₹500.00\n₹0.00\n Subtotal\n (Rent And Buy Subtotal)\n"
            "₹800.00\n Discount (FREE100 - 100% off on first month rent (min 6 months tenure))\n-₹800.00\n Total GST\n₹0.00\n"
            " Refundable Deposit\n₹1,000.00\nTotal Amount Collected\n₹1,000.00\n")

    def test_monthly_is_subtotal_plus_gst(self) -> None:
        msg = {"id": "x1", "sender": "Sales <support[at]rentickle.com>".replace("[at]", "@"),
               "subject": "Rentickle: New Order # 900000111", "text": self.TEXT, "date": "2026-10-02T09:25:00+05:30"}
        orders = [s for s in recurring_rules.parse(msg, attachment_text="") if s.get("kind") == "order"]
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].get("ref"), "900000111")
        self.assertEqual(orders[0].get("amount"), 94400)   # ₹800 × 1.18, not the ₹400 per-item price
