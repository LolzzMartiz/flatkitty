"""T-0594 quotas/retention/throttles and T-0591 forwarding confirmation + held-mail screen."""
import sqlite3
from datetime import datetime, timedelta
from unittest import mock

from app import db, held_mail, inbound, ingest_guard, quota, tenancy
from tests.saas_fixture import SaasCase
from tests.test_inbound import AUTH_BAKERY, FIX, RECEIPT, RelaySecret, auth_for, signed

CONFIRM = b"""From: Gmail Team <forwarding-noreply@google.com>
To: tok@in.localhost
Subject: Gmail Forwarding Confirmation - Receive Mail from owner@example.com
Date: Sat, 21 Nov 2026 13:10:00 +0530
Message-ID: <synthetic-gfc-1@google.com>
Content-Type: text/plain; charset="utf-8"

owner@example.com has requested to automatically forward mail to your email address tok@in.localhost.
Confirmation code: 123456789
To allow owner@example.com to automatically forward mail to your address, please click the link below to confirm the request:
https://mail-settings.google.com/mail/vf-%5BANGjdJ%5D-abc123
https://evil.example.com/phish
"""


class Base(RelaySecret, SaasCase):
    def setUp(self):
        super().setUp()
        self.owner = self.make_owner()
        self.token = self.owner.get("/api/household").json()["inbound_address"].split("@")[0]

    def post(self, raw, **kw):
        path = f"/inbound/{self.token}"
        return self.client("10.20.0.1").post(path, content=raw, headers={
            "Content-Type": "message/rfc822", **signed(path, raw, auth_for(raw))}, **kw)


class QuotaTests(Base):
    def test_mails_per_day_429(self):
        with mock.patch.object(quota, "MAILS_PER_DAY", 1):
            self.assertEqual(self.post(RECEIPT).status_code, 200)
            r = self.post(RECEIPT.replace(b"A1001", b"A1002").replace(b"0002@", b"0003@"))
        self.assertEqual(r.status_code, 429)
        self.assertIn("daily limit", r.json()["detail"])

    def test_bytes_per_day_and_payload_size(self):
        with mock.patch.object(quota, "BYTES_PER_DAY", len(RECEIPT) + 10):
            self.assertEqual(self.post(RECEIPT).status_code, 200)
            self.assertEqual(self.post(RECEIPT).status_code, 429)
        with mock.patch.object(quota, "MAX_PAYLOAD", 50):
            self.assertEqual(self.post(RECEIPT).status_code, 413)

    def test_llm_budget_exhausted_means_review(self):
        from app import control
        with control.tx() as c:
            tid = c.execute("SELECT id FROM tenants").fetchone()[0]
        msg = inbound.to_msg(inbound.parse_raw(RECEIPT), ingest_guard.parse_auth_results(AUTH_BAKERY))
        with tenancy.use(tid):
            with db.tx() as con:
                inbound._queue(con, msg, "waiting for the local model")
            with mock.patch.object(quota, "LLM_PER_DAY", 0), mock.patch.object(inbound.ai, "resolve") as res:
                self.assertEqual(inbound.drain_queue(), 1)
                res.assert_not_called()  # the model was never asked
            with db.tx() as con:
                self.assertEqual(con.execute("SELECT COUNT(*) FROM inbound_queue").fetchone()[0], 0)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM emails").fetchone()[0], 1)

    def test_endpoint_throttle(self):
        with mock.patch.dict(quota.THROTTLES, {"rescan": (2, 3600)}):
            codes = [self.owner.post("/api/money/rescan").status_code for _ in range(3)]
        self.assertNotEqual(codes[1], 429)
        self.assertEqual(codes[2], 429)

    def test_purge_retention(self):
        from app import control
        with control.tx() as c:
            tid = c.execute("SELECT id FROM tenants").fetchone()[0]
        old = lambda d: (datetime.now() - timedelta(days=d)).isoformat()
        with tenancy.use(tid), db.tx() as con:
            for mid, st, d in (("a", "unverified", 31), ("b", "unverified", 5), ("c", "queued", 91), ("d", "queued", 40)):
                con.execute("INSERT INTO inbound_queue(msg_id,payload,received_at,status) VALUES(?,?,?,?)", (mid, "{}", old(d), st))
            self.assertEqual(quota.purge(con), 2)
            self.assertEqual({r[0] for r in con.execute("SELECT msg_id FROM inbound_queue")}, {"b", "d"})


class HeldMailTests(Base):
    def test_gmail_confirmation_shown_not_booked(self):
        r = self.post(CONFIRM)
        self.assertEqual(r.json()["status"], "forwarding_confirmation")
        c = self.owner.get("/api/forwarding/confirmations").json()["confirmations"]
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0]["code"], "123456789")
        self.assertTrue(c[0]["link"].startswith("https://mail-settings.google.com/"))
        self.assertEqual(self.owner.get("/api/held-mail").json()["held"], [])
        self.owner.post(f"/api/forwarding/confirmations/{c[0]['id']}/dismiss")
        self.assertEqual(self.owner.get("/api/forwarding/confirmations").json()["confirmations"], [])

    def test_lookalike_google_domains_are_not_verified(self):
        for dom, want in (("google.com", 1), ("mail.google.com", 1), ("evilgoogle.com", 0), ("google.com.evil.io", 0)):
            with self.subTest(dom=dom):
                con = sqlite3.connect(":memory:")
                held_mail.ensure(con)
                held_mail.store(con, {"requester": "", "code": "1", "link": ""}, {"verified": [dom]})
                self.assertEqual(con.execute("SELECT relay_verified FROM forwarding_confirmations").fetchone()[0], want)
        self.assertIsNone(held_mail._safe_link("https://evilgoogle.com/x"))

    def test_failed_booking_keeps_mail_held(self):
        mid = self._hold()
        with mock.patch.object(inbound, "process", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.owner.post(f"/api/held-mail/{mid}/approve")
        self.assertEqual(len(self.owner.get("/api/held-mail").json()["held"]), 1)

    def test_non_google_sender_not_detected(self):
        self.assertIsNone(held_mail.detect(inbound.parse_raw(CONFIRM.replace(b"forwarding-noreply@google.com", b"x@evil.com"))))

    def _hold(self):
        raw = (FIX / "forwarded_bank_alert.eml").read_bytes()
        self.assertEqual(self.post(raw).json()["status"], "unverified")
        held = self.owner.get("/api/held-mail").json()["held"]
        self.assertEqual(len(held), 1)
        return held[0]["msg_id"]

    def test_approve_books_once_and_audits(self):
        mid = self._hold()
        r = self.owner.post(f"/api/held-mail/{mid}/approve")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(r.json()["status"], ("parsed", "review"))
        self.assertEqual(self.owner.get("/api/held-mail").json()["held"], [])
        self.assertEqual(self.owner.post(f"/api/held-mail/{mid}/approve").status_code, 404)
        hits = [e for e in self.owner.get("/api/expenses?month=2026-11").json() if e["total"] == 64500]
        self.assertEqual(len(hits), 1)
        from app import control
        with control.tx() as c:
            tid = c.execute("SELECT id FROM tenants").fetchone()[0]
        with tenancy.use(tid), db.tx() as con:
            a = con.execute("SELECT action, msg_id FROM held_mail_audit").fetchall()
        self.assertEqual([tuple(x) for x in a], [("approve", mid)])

    def test_discard(self):
        mid = self._hold()
        self.assertEqual(self.owner.post(f"/api/held-mail/{mid}/discard").status_code, 200)
        self.assertEqual(self.owner.get("/api/held-mail").json()["held"], [])
