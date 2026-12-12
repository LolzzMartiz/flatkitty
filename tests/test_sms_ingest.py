"""SBI UPI SMS parser, booking and /api/sms/ingest (app/sms.py). All messages are SYNTHETIC: made-up names,
accounts, amounts and reference numbers in the real SBI layout."""
import hashlib
import hmac
import json
import sqlite3
from unittest import mock
from datetime import datetime

import pytest

from app import config, control, db, sms, tenancy
from tests.saas_fixture import SaasCase

TAIL = " If not u? call-1800000000 for other services-18000000-SBI"
DEBIT = "Dear UPI user A/C X4417 debited by 845.50 on date 03Dec26 trf to Ravi Kumar Sethi Refno 612345678901" + TAIL
DEBIT_SHOP = "Dear UPI user A/C X4417 debited by 2310.00 on date 14Nov26 trf to Myntra 558812 Refno 698877665544" + TAIL
DEBIT_RS = "Dear UPI user A/C X4417 debited by Rs 99.00 on date 02Dec26 trf to Chai Point Refno 600011112222" + TAIL
CREDIT_FROM = "Dear UPI user A/C X4417 credited by 1500.00 on date 04Dec26 from Neha Verma Refno 677788899900" + TAIL
CREDIT_SBI = "Dear SBI UPI User, ur A/cX4417 credited by Rs750 on 05Dec26 by  (Ref no 634455667788)" + TAIL
REVERSAL = ("Dear UPI user, your txn of Rs 845.50 on 03Dec26 Refno 612345678901 has been reversed and credited "
            "back to A/C X4417" + TAIL)
FAILED = "Dear UPI user, txn of Rs 120.00 on 03Dec26 Refno 611122223333 failed. A/C X4417 not debited" + TAIL
OTP = "Dear Customer, OTP for your transaction is 482910. Do not share it with anyone -SBI"
SENDER = "JM-SBIUPI"


def _con():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    db.apply_schema(con)
    con.execute("INSERT INTO people(name, is_owner) VALUES('Owner A', 1)")
    return con


# ---------- sender headers ----------

@pytest.mark.parametrize("s", ["JM-SBIUPI", "AD-SBIUPI-S", "VM-SBIINB", "BZ-SBIPSG-T", "SBIUPI", "vk-cbssbi"])
def test_sbi_senders_accepted(s):
    assert sms.sender_ok(s)


@pytest.mark.parametrize("s", ["JM-HDFCBK", "SBIUPI1", "XX-SBIUPIX", "+919800000000", "JM-SBIUPI-Z", "", "AB-FAKSBI"])
def test_other_senders_rejected(s):
    assert not sms.sender_ok(s)


# ---------- parser ----------

def test_debit_person():
    p = sms.parse(DEBIT, SENDER)
    assert p["kind"] == "debit" and p["direction"] == "out" and p["amount"] == 84550
    assert p["counterparty"] == "Ravi Kumar Sethi" and p["last4"] == "4417" and p["ref"] == "612345678901"
    assert p["occurred_at"].startswith("2026-12-03")


def test_debit_merchant_with_code_and_rs_prefix():
    p = sms.parse(DEBIT_SHOP, SENDER)
    assert p["amount"] == 231000 and p["counterparty"] == "Myntra 558812" and p["ref"] == "698877665544"
    q = sms.parse(DEBIT_RS, SENDER)
    assert q["amount"] == 9900 and q["counterparty"] == "Chai Point"


def test_received_time_used_on_same_day():
    ms = int(datetime(2026, 12, 3, 19, 42).astimezone().timestamp() * 1000)
    assert "T19:42" in sms.parse(DEBIT, SENDER, ms)["occurred_at"]
    other_day = int(datetime(2026, 12, 6, 9, 0).astimezone().timestamp() * 1000)  # delivered late from the queue
    assert sms.parse(DEBIT, SENDER, other_day)["occurred_at"].startswith("2026-12-03T12:00")


def test_credit_variants():
    a = sms.parse(CREDIT_FROM, SENDER)
    assert a["kind"] == "credit" and a["direction"] == "in" and a["amount"] == 150000 and a["counterparty"] == "Neha Verma"
    b = sms.parse(CREDIT_SBI, SENDER)
    assert b["kind"] == "credit" and b["amount"] == 75000 and b["counterparty"] == "" and b["ref"] == "634455667788"


def test_reversal_and_failed():
    r = sms.parse(REVERSAL, SENDER)
    assert r["kind"] == "reversal" and r["direction"] == "in" and r["amount"] == 84550 and r["ref"] == "612345678901"
    assert sms.parse(FAILED, SENDER) is None


def test_needs_trailer_template_and_sender():
    assert sms.parse(DEBIT.replace("-SBI", "-XYZ"), SENDER) is None
    assert sms.parse(DEBIT, "JM-HDFCBK") is None
    assert sms.parse(OTP, SENDER) is None
    assert sms.parse("A/C X4417 debited by 10.00 on date 01Dec26 trf to X Refno 123" + TAIL, SENDER) is None  # short ref


# ---------- booking ----------

def test_debit_books_upi_expense_and_dedups():
    con = _con()
    assert sms.ingest(con, SENDER, DEBIT) == "booked"
    e = con.execute("SELECT * FROM expenses").fetchone()
    assert e["source"] == "sms" and e["payment_method"] == "UPI" and e["total"] == 84550 and e["kind"] == "payment_alert"
    t = con.execute("SELECT * FROM txns WHERE expense_id=?", (e["id"],)).fetchone()
    assert t["source"] == "sms" and t["method"] == "UPI" and t["instrument"] == "SBI A/c •4417"
    row = con.execute("SELECT * FROM sms_messages").fetchone()
    assert row["refno"] == "612345678901" and row["raw_text"] == DEBIT and row["expense_id"] == e["id"]
    assert sms.ingest(con, SENDER, DEBIT) == "duplicate"
    assert con.execute("SELECT COUNT(*) FROM expenses").fetchone()[0] == 1


def test_credit_and_reversal_are_personal_money_in():
    con = _con()
    sms.ingest(con, SENDER, DEBIT)
    assert sms.ingest(con, SENDER, CREDIT_FROM) == "booked"
    assert sms.ingest(con, SENDER, REVERSAL) == "booked"  # same Refno as the debit, different kind
    ins = con.execute("SELECT * FROM txns WHERE direction='in' ORDER BY id").fetchall()
    assert [r["amount"] for r in ins] == [150000, 84550] and all(r["source"] == "sms" for r in ins)
    assert con.execute("SELECT COUNT(*) FROM expenses").fetchone()[0] == 1  # money in never becomes a flat expense
    # SaaS: the reversal cancels the debit it undoes (T-0543)
    assert con.execute("SELECT status FROM expenses").fetchone()[0] == "ignored"


def test_unmatched_messages_store_nothing():
    con = _con()
    for sender, text in [(SENDER, OTP), ("JM-HDFCBK", DEBIT), (SENDER, FAILED), (SENDER, "hello")]:
        assert sms.ingest(con, sender, text) == "ignored"
    assert con.execute("SELECT COUNT(*) FROM sms_messages").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM txns").fetchone()[0] == 0


def test_sms_alert_links_to_later_invoice_email():
    from app import ledger
    con = _con()
    sms.ingest(con, SENDER, DEBIT_SHOP)
    alert = con.execute("SELECT id FROM expenses").fetchone()["id"]
    inv = ledger.create_expense(con, {"kind": "invoice", "merchant": "Myntra", "total": 231000,
                                      "occurred_at": con.execute("SELECT occurred_at FROM expenses").fetchone()[0]},
                                msg_id="m1")
    st = con.execute("SELECT status, linked_to FROM expenses WHERE id=?", (alert,)).fetchone()
    assert st["status"] == "linked" and st["linked_to"] == inv


# ---------- network guard ----------

def test_lan_only(monkeypatch):
    monkeypatch.setattr(config, "PUBLIC", False)
    assert sms.lan_only("192.168.1.23", {}) and sms.lan_only("10.0.0.5", {}) and sms.lan_only("127.0.0.1", {})
    assert not sms.lan_only("8.8.8.8", {}) and not sms.lan_only("203.0.113.9", {}) and not sms.lan_only("testclient", {})
    assert not sms.lan_only("127.0.0.1", {"x-forwarded-for": "1.2.3.4"})
    monkeypatch.setattr(config, "PUBLIC", True)
    assert not sms.lan_only("192.168.1.23", {})


# ---------- API (SaaS: per-household token + key) ----------

def _sig(secret, body):
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class SmsSaasApi(SaasCase):
    def _setup(self):
        owner = self.make_owner()
        r = owner.post("/api/household/sms")
        self.assertEqual(r.status_code, 200, r.text)
        return owner, r.json()

    def _post(self, url, secret, payload, client=None):
        body = json.dumps(payload).encode()
        return (client or self.client()).post(url, content=body, headers={"Content-Type": "application/json",
                                                                          "X-Signature": _sig(secret, body)})

    def test_owner_gets_key_and_ingest_books_into_own_household(self):
        owner, k = self._setup()
        self.assertTrue(k["url"].startswith("/api/sms/ingest/") and len(k["hmac_key"]) == 64)
        r = self._post(k["url"], k["hmac_key"], {"from": SENDER, "text": DEBIT, "receivedStamp": 0})
        self.assertEqual(r.json()["result"], "booked", r.text)
        self.assertEqual(self._post(k["url"], k["hmac_key"], {"from": SENDER, "text": DEBIT}).json()["result"], "duplicate")
        with control.tx() as c:
            tid = c.execute("SELECT id FROM tenants").fetchone()[0]
        with tenancy.use(tid):
            con = db.connect()
            row = con.execute("SELECT source, payment_method, total FROM expenses").fetchone()
            con.close()
        self.assertEqual(tuple(row), ("sms", "UPI", 84550))

    def test_bad_signature_unknown_token_and_rotation(self):
        owner, k = self._setup()
        self.assertEqual(self._post(k["url"], "wrong", {"from": SENDER, "text": DEBIT}).status_code, 401)
        self.assertEqual(self._post("/api/sms/ingest/" + "0" * 32, k["hmac_key"], {"from": SENDER, "text": DEBIT}).status_code, 404)
        k2 = owner.post("/api/household/sms").json()
        self.assertEqual(self._post(k["url"], k["hmac_key"], {"from": SENDER, "text": DEBIT}).status_code, 404)
        self.assertEqual(self._post(k2["url"], k2["hmac_key"], {"from": SENDER, "text": DEBIT}).status_code, 200)
        self.assertEqual(owner.delete("/api/household/sms").status_code, 200)
        self.assertEqual(self._post(k2["url"], k2["hmac_key"], {"from": SENDER, "text": DEBIT}).status_code, 404)

    def test_huge_amount_and_bad_stamp_are_400_and_failures_rate_limited(self):
        owner, k = self._setup()
        big = DEBIT.replace("845.50", "99999999999.00")
        self.assertEqual(self._post(k["url"], k["hmac_key"], {"from": SENDER, "text": big}).status_code, 400)
        for stamp in (10**30, -5, "abc", 4102444800000 * 10):
            r = self._post(k["url"], k["hmac_key"], {"from": SENDER, "text": DEBIT, "receivedStamp": stamp})
            self.assertEqual(r.status_code, 400, (stamp, r.text))
        with mock.patch.object(sms, "FAIL_PER_HOUR", 3):
            codes = [self._post(k["url"], "wrong", {"from": SENDER, "text": DEBIT}).status_code for _ in range(5)]
            self.assertEqual(codes, [401, 401, 401, 429, 429])
            self.assertEqual(self._post(k["url"], k["hmac_key"], {"from": SENDER, "text": DEBIT}).status_code, 429)

    def test_key_endpoint_needs_owner_and_single_route_off_in_saas(self):
        self.make_owner()
        self.assertIn(self.client().post("/api/household/sms").status_code, (401, 403))
        body = json.dumps({"from": SENDER, "text": DEBIT}).encode()
        self.assertEqual(self.client().post("/api/sms/ingest", content=body).status_code, 404)

    def test_households_are_isolated(self):
        _, ka = self._setup()
        ob = self.make_owner(email="b@example.com", household="Flat B", ip="10.0.0.2")
        kb = ob.post("/api/household/sms").json()
        self.assertNotEqual(ka["url"], kb["url"])
        self.assertEqual(self._post(kb["url"], ka["hmac_key"], {"from": SENDER, "text": DEBIT}).status_code, 401)
