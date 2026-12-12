"""T-0545 (dedup on RFC Message-ID, content hash, bank-alert twins; per tenant) and T-0546 (signed relay, replay
protection, authenticated bank senders only)."""
import sqlite3
import time
from datetime import datetime
from unittest import mock

from app import config, control, db, gmail_client, ingest_guard, inbound, sync, tenancy
from tests.saas_fixture import SaasCase
from tests.test_inbound import AUTH_BAKERY, AUTH_HDFC, AUTH_OWNER, AUTO_FWD_ALERT, RECEIPT, SECRET, RelaySecret, signed

ALERT_TEXT = ("Dear Customer,\n\nRs. 645.00 has been debited from your HDFC Bank Credit Card ending 1111 towards BLINKIT"
              " on 20 Nov, 2026 at 18:39:12.\n\nWarm Regards,\nHDFC Bank\n")
ALERT_MS = int(datetime.fromisoformat("2026-11-20T18:40:00+05:30").timestamp() * 1000)
RECEIPT_MS = int(datetime.fromisoformat("2026-11-21T13:10:00+05:30").timestamp() * 1000)
RECEIPT_TEXT = RECEIPT.split(b"\n\n", 1)[1].decode()


def gmail_msg(gid, message_id, sender="HDFC Bank InstaAlerts <alerts@hdfcbank.net>",
              subject="Alert : Update on your HDFC Bank Credit Card", text=ALERT_TEXT, ms=ALERT_MS, auth=None):
    m = {"id": gid, "internal_ms": ms, "sender": sender, "subject": subject, "message_id": message_id,
         "channel": "gmail", "text": text, "html": "", "attachments": [], "labels": []}
    if auth is not None:
        m["auth"] = auth
    return m


class IntegrityCase(RelaySecret, SaasCase):
    def setUp(self):
        super().setUp()
        self.owner = self.make_owner()
        self.token = self.owner.get("/api/household").json()["inbound_address"].split("@")[0]
        with control.tx() as c:
            self.tid = c.execute("SELECT id FROM tenants").fetchone()[0]

    def post(self, raw, auth, token=None, client=None, headers=None):
        path = f"/inbound/{token or self.token}"
        hdrs = headers or signed(path, raw, auth)
        return (client or self.client("10.30.0.1")).post(path, content=raw,
                                                         headers={"Content-Type": "message/rfc822", **hdrs})

    def gmail(self, msg, account="a@gmail.com", tid=None):
        with tenancy.use(tid or self.tid):
            with db.tx() as con:
                return sync.ingest(con, msg, msg["id"], account, None, lambda: ("", []),
                                   {"created": 0, "ignored": 0, "failed": 0, "amount": 0}, lambda *_: None)

    def rows(self, sql, args=(), tid=None):
        with tenancy.use(tid or self.tid):
            con = db.connect()
            try:
                return [dict(r) for r in con.execute(sql, args)]
            finally:
                con.close()

    def spends(self, total, tid=None):
        return self.rows("SELECT id, status FROM expenses WHERE total=?", (total,), tid=tid)


class RelaySignatureTests(IntegrityCase):
    def test_replayed_request_is_refused(self):
        hdrs = signed(f"/inbound/{self.token}", RECEIPT, AUTH_BAKERY)
        self.assertEqual(self.post(RECEIPT, None, headers=hdrs).status_code, 200)
        r = self.post(RECEIPT, None, headers=hdrs)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("replay", r.text)

    def test_stale_timestamp_is_refused(self):
        old = int(time.time()) - inbound.SIG_MAX_SKEW - 5
        r = self.post(RECEIPT, None, headers=signed(f"/inbound/{self.token}", RECEIPT, AUTH_BAKERY, ts=old))
        self.assertEqual(r.status_code, 401)
        future = int(time.time()) + inbound.SIG_MAX_SKEW + 5
        self.assertEqual(self.post(RECEIPT, None, headers=signed(f"/inbound/{self.token}", RECEIPT, AUTH_BAKERY,
                                                                 ts=future)).status_code, 401)

    def test_bad_hmac_is_refused(self):
        path = f"/inbound/{self.token}"
        self.assertEqual(self.post(RECEIPT, None, headers=signed(path, RECEIPT, AUTH_BAKERY, secret="wrong")).status_code, 401)
        # a valid signature, but the verdict was changed on the way (forged DKIM pass): refused
        hdrs = signed(path, AUTO_FWD_ALERT, "mx.cloudflare.net; dkim=fail header.d=hdfcbank.net")
        hdrs["X-FS-Auth"] = AUTH_HDFC
        self.assertEqual(self.post(AUTO_FWD_ALERT, None, headers=hdrs).status_code, 401)
        # body swapped under a valid signature
        self.assertEqual(self.post(AUTO_FWD_ALERT, None, headers=signed(path, RECEIPT, AUTH_HDFC)).status_code, 401)
        # signed for another household's path
        self.assertEqual(self.post(RECEIPT, None, headers=signed("/inbound/" + "0" * 24, RECEIPT, AUTH_BAKERY)).status_code, 401)
        # missing headers / malformed nonce
        self.assertEqual(self.post(RECEIPT, None, headers={"X-FS-Timestamp": str(int(time.time()))}).status_code, 401)
        self.assertEqual(self.post(RECEIPT, None, headers=signed(path, RECEIPT, AUTH_BAKERY, nonce="short")).status_code, 401)
        self.assertEqual(self.spends(33500), [])


class SpoofTests(IntegrityCase):
    def assert_unverified(self, r):
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "unverified", r.text)
        self.assertEqual(self.spends(64500), [])
        self.assertEqual(self.rows("SELECT * FROM txns WHERE amount=64500"), [])
        held = self.rows("SELECT status FROM inbound_queue WHERE msg_id=?", (r.json()["msg_id"],))
        self.assertEqual(held, [{"status": "unverified"}])
        self.assertEqual(self.rows("SELECT status FROM emails WHERE msg_id=?", (r.json()["msg_id"],)), [{"status": "unverified"}])

    def test_spoofed_bank_from_line_in_hand_forward(self):
        raw = b"""From: Stranger <someone@evil.example>
To: x@in.localhost
Subject: Fwd: alert
Date: Fri, 20 Nov 2026 19:05:00 +0530
Message-ID: <spoof-1@evil.example>
Content-Type: text/plain; charset="utf-8"

Begin forwarded message:

From: HDFC Bank InstaAlerts <alerts@hdfcbank.net>
Date: Fri, 20 Nov 2026 at 18:40
Subject: Alert : Update on your HDFC Bank Credit Card

""" + ALERT_TEXT.encode()
        self.assert_unverified(self.post(raw, "mx.cloudflare.net; dkim=pass header.d=evil.example; spf=pass"
                                              " smtp.mailfrom=someone@evil.example; dmarc=pass header.from=evil.example"))

    def test_spoofed_bank_header_from_without_bank_signature(self):
        raw = AUTO_FWD_ALERT.replace(b"Alert-77001", b"Alert-spoof-2")
        self.assert_unverified(self.post(raw, "mx.cloudflare.net; dkim=pass header.d=evil.example; spf=pass"
                                              " smtp.mailfrom=bounce@evil.example; dmarc=fail header.from=hdfcbank.net"))

    def test_another_banks_signature_does_not_count(self):
        raw = AUTO_FWD_ALERT.replace(b"Alert-77001", b"Alert-spoof-3")
        self.assert_unverified(self.post(raw, "mx.cloudflare.net; dkim=pass header.d=icicibank.com"))

    def test_spf_only_bank_is_unverified(self):
        raw = AUTO_FWD_ALERT.replace(b"Alert-77001", b"Alert-spf-only")
        self.assert_unverified(self.post(raw, "mx.cloudflare.net; spf=pass smtp.mailfrom=alerts@hdfcbank.net"))

    def test_misaligned_dkim_bank_is_unverified(self):
        raw = AUTO_FWD_ALERT.replace(b"Alert-77001", b"Alert-misaligned")
        self.assert_unverified(self.post(raw, "mx.cloudflare.net; dkim=pass header.d=hdfcbank.net.evil.example"))

    def test_no_verdict_from_the_relay_means_unverified(self):
        raw = AUTO_FWD_ALERT.replace(b"Alert-77001", b"Alert-spoof-4")
        self.assert_unverified(self.post(raw, ""))

    def test_planted_auth_header_in_comment_does_not_count(self):
        # parentheses are comments in Authentication-Results: a "dkim=pass header.d=hdfcbank.net" inside one is ignored
        raw = AUTO_FWD_ALERT.replace(b"Alert-77001", b"Alert-spoof-5")
        self.assert_unverified(self.post(raw, "mx.cloudflare.net; dkim=fail (dkim=pass header.d=hdfcbank.net)"
                                              " header.d=hdfcbank.net"))

    def test_hand_forward_from_non_member_is_unverified(self):
        raw = RECEIPT.replace(b"From: Orders <orders@corner-bakery.example>", b"From: Mallory <m@evil.example>") \
            .replace(b"Thanks for your order", b"---------- Forwarded message ---------\nFrom: Orders "
                     b"<orders@corner-bakery.example>\nSubject: Your order receipt #A1001\n\nThanks for your order")
        r = self.post(raw, "mx.cloudflare.net; dkim=pass header.d=evil.example")
        self.assertEqual(r.json()["status"], "unverified")

    def test_authentic_auto_forward_is_booked(self):
        r = self.post(AUTO_FWD_ALERT, AUTH_HDFC)
        self.assertIn(r.json()["status"], ("parsed", "review"), r.text)
        self.assertEqual(len(self.spends(64500)), 1)

    def test_gmail_bank_alert_with_failed_google_verdict_is_unverified(self):
        bad = ingest_guard.parse_auth_results("mx.google.com; dkim=none; spf=softfail smtp.mailfrom=x@evil.example;"
                                              " dmarc=fail header.from=hdfcbank.net")
        self.assertEqual(self.gmail(gmail_msg("g-spoof", "<s@evil.example>", auth=bad)), "unverified")
        good = ingest_guard.parse_auth_results("mx.google.com; dkim=pass header.i=@hdfcbank.net; dmarc=pass"
                                               " header.from=hdfcbank.net")
        self.assertIn(self.gmail(gmail_msg("g-ok", "<ok@hdfcbank.net>", auth=good)), ("parsed", "review"))


class DedupTests(IntegrityCase):
    def test_same_mail_via_gmail_and_forwarding(self):
        self.assertIn(self.gmail(gmail_msg("g1", "<Alert-77001@HDFCBANK.net>")), ("parsed", "review"))
        r = self.post(AUTO_FWD_ALERT, AUTH_HDFC)  # the same mail, auto-forwarded: Message-ID <Alert-77001@hdfcbank.net>
        self.assertEqual(r.json()["status"], "duplicate", r.text)
        self.assertEqual(len(self.spends(64500)), 1)

    def test_same_mail_via_forwarding_then_gmail(self):
        self.assertIn(self.post(AUTO_FWD_ALERT, AUTH_HDFC).json()["status"], ("parsed", "review"))
        self.assertEqual(self.gmail(gmail_msg("g1", " <alert-77001@hdfcbank.net> ")), "duplicate")
        self.assertEqual(len(self.spends(64500)), 1)

    def test_hand_forward_of_a_receipt_already_read_by_gmail(self):
        self.gmail(gmail_msg("g-r", "<r1@corner-bakery.example>", sender="Orders <orders@corner-bakery.example>",
                             subject="Your order receipt #A1001", text=RECEIPT_TEXT, ms=RECEIPT_MS))
        raw = (b"From: Test Owner <owner@example.com>\nTo: x@in.localhost\nSubject: Fwd: Your order receipt #A1001\n"
               b"Date: Sat, 21 Nov 2026 14:00:00 +0530\nMessage-ID: <fw-9@example.com>\nContent-Type: text/plain\n\n"
               b"fyi\n\n---------- Forwarded message ---------\nFrom: Orders <orders@corner-bakery.example>\n"
               b"Date: Sat, 21 Nov 2026 at 13:10\nSubject: Your order receipt #A1001\nTo: <owner@example.com>\n\n"
               + RECEIPT_TEXT.encode())
        r = self.post(raw, AUTH_OWNER)
        self.assertEqual(r.json()["status"], "duplicate", r.text)
        self.assertEqual(len(self.spends(33500)), 1)

    def test_two_connected_accounts(self):
        self.assertIn(self.gmail(gmail_msg("a-1", "<Alert-5@hdfcbank.net>"), account="a@gmail.com"), ("parsed", "review"))
        self.assertEqual(self.gmail(gmail_msg("b-1", "<alert-5@hdfcbank.net>"), account="b@gmail.com"), "duplicate")
        self.assertEqual(len(self.spends(64500)), 1)
        row = self.rows("SELECT status, detail, dedup_key FROM emails WHERE msg_id='b-1'")[0]
        self.assertEqual(row["status"], "duplicate")
        self.assertIn("a-1", row["detail"])
        self.assertIsNone(row["dedup_key"])
        # re-reading account b's copy (a later sync) is still a duplicate, never a second expense
        self.assertEqual(self.gmail(gmail_msg("b-1", "<alert-5@hdfcbank.net>"), account="b@gmail.com"), "duplicate")
        self.assertEqual(len(self.spends(64500)), 1)

    def test_bank_resend_with_same_reference_is_a_twin(self):
        text = ALERT_TEXT.replace("18:39:12.", "18:39:12. UPI Ref No 512345678901.")
        self.gmail(gmail_msg("r-1", "<one@hdfcbank.net>", text=text))
        later = gmail_msg("r-2", "<two@hdfcbank.net>", text=text.replace("Dear Customer", "Corrected alert. Dear Customer"),
                          ms=ALERT_MS + 6 * 3600 * 1000)
        self.assertEqual(self.gmail(later, account="b@gmail.com"), "duplicate")
        self.assertEqual(len(self.spends(64500)), 1)

    def test_same_card_and_amount_within_two_minutes_is_a_twin(self):
        self.gmail(gmail_msg("c-1", "<c1@hdfcbank.net>"))
        near = gmail_msg("c-2", "<c2@hdfcbank.net>", text=ALERT_TEXT.replace("Dear Customer", "Hello"), ms=ALERT_MS + 90_000)
        self.assertEqual(self.gmail(near), "duplicate")
        far = gmail_msg("c-3", "<c3@hdfcbank.net>", text=ALERT_TEXT.replace("Dear Customer", "Hi"), ms=ALERT_MS + 600_000)
        self.assertIn(self.gmail(far), ("parsed", "review"))  # 10 minutes later: a second, real payment
        self.assertEqual(len(self.spends(64500)), 2)

    def test_unique_per_tenant(self):
        other = self.make_owner("b@example.com", name="Owner B", household="Flat B", ip="10.0.0.2")
        with control.tx() as c:
            tid_b = c.execute("SELECT id FROM tenants WHERE id<>?", (self.tid,)).fetchone()[0]
        token_b = other.get("/api/household").json()["inbound_address"].split("@")[0]
        self.assertIn(self.post(AUTO_FWD_ALERT, AUTH_HDFC).json()["status"], ("parsed", "review"))
        self.assertIn(self.post(AUTO_FWD_ALERT, AUTH_HDFC, token=token_b).json()["status"], ("parsed", "review"))
        self.assertEqual(len(self.spends(64500)), 1)
        self.assertEqual(len(self.spends(64500, tid=tid_b)), 1)
        with tenancy.use(self.tid):
            con = db.connect()
            try:
                with self.assertRaises(sqlite3.IntegrityError):
                    con.execute("INSERT INTO emails(msg_id, dedup_key) VALUES('x', 'mid:alert-77001@hdfcbank.net')")
            finally:
                con.close()

    def test_unverified_copy_does_not_block_the_genuine_one(self):
        hand = inbound.parse_raw(AUTO_FWD_ALERT)
        self.assertEqual(self.post(AUTO_FWD_ALERT, "mx.cloudflare.net; dkim=fail header.d=hdfcbank.net").json()["status"],
                         "unverified")
        self.assertIn(self.gmail(gmail_msg("g-real", hand["message_id"])), ("parsed", "review"))


class UnitTests(SaasCase):
    def test_message_id_normalisation(self):
        self.assertEqual(ingest_guard.norm_msgid(" <ABC.1@Mail.Example>\r\n "), "abc.1@mail.example")
        self.assertEqual(ingest_guard.norm_msgid("abc.1@mail.example"), "abc.1@mail.example")
        self.assertEqual(ingest_guard.norm_msgid(""), "")
        self.assertEqual(ingest_guard.norm_msgid("<no-at-sign>"), "")

    def test_content_hash_fallback_without_message_id(self):
        m = gmail_msg("x", "")
        meta = ingest_guard.prepare(m)
        self.assertTrue(meta["dedup_key"].startswith("h:"))
        fwd = {**m, "subject": "Fwd: " + m["subject"], "text": "> " + m["text"].replace("\n", "\n> ")}
        self.assertEqual(ingest_guard.content_hash(fwd), meta["content_hash"])
        other_day = {**m, "internal_ms": m["internal_ms"] + 2 * 86400 * 1000}
        self.assertNotEqual(ingest_guard.content_hash(other_day), meta["content_hash"])

    def test_parse_auth_results(self):
        a = ingest_guard.parse_auth_results(AUTH_HDFC)
        self.assertEqual(a["authserv"], "mx.cloudflare.net")
        self.assertEqual(a["verified"], ["hdfcbank.net"])  # spf failed: the forwarder's envelope is not counted
        self.assertEqual(a["dmarc"], "pass")

    def test_gmail_uses_googles_header_only(self):
        hdrs = [{"name": "Authentication-Results", "value": "mx.google.com; dkim=fail header.d=hdfcbank.net"},
                {"name": "Authentication-Results", "value": "mx.google.com; dkim=pass header.d=hdfcbank.net"}]
        self.assertEqual(gmail_client.gmail_auth(hdrs)["verified"], [])
        self.assertIsNone(gmail_client.gmail_auth([{"name": "Authentication-Results",
                                                    "value": "evil.example; dkim=pass header.d=hdfcbank.net"}]))


class MigrationTests(SaasCase):
    def test_backfill_existing_rows(self):
        path = config.DATA_DIR / "legacy.sqlite"
        con = sqlite3.connect(path)
        con.executescript("""
            CREATE TABLE emails(msg_id TEXT PRIMARY KEY, account TEXT, received_at TEXT, sender TEXT, subject TEXT,
                status TEXT, parser TEXT, detail TEXT, processed_at TEXT, amount INT, merchant TEXT, expense_id INT);
            INSERT INTO emails VALUES('old-1','a@gmail.com','2026-11-20T18:40+05:30','HDFC <alerts@hdfcbank.net>',
                'Alert','parsed','rule:bank_alert','','2026-11-20T18:41+05:30',64500,'BLINKIT',1);
            INSERT INTO emails VALUES('old-2','b@gmail.com','2026-11-20T18:40+05:30','HDFC <alerts@hdfcbank.net>',
                'Alert','parsed','rule:bank_alert','','2026-11-20T18:41+05:30',64500,'BLINKIT',2);
            INSERT INTO emails VALUES('old-3','a@gmail.com',NULL,'x','y','error','','boom',NULL,NULL,NULL,NULL);
        """)
        con.commit()
        con.close()
        with mock.patch.object(config, "MODE", "single"), mock.patch.dict(config.__dict__, {"DB_PATH": path}):
            db.init()
            db.init()  # idempotent
            con = sqlite3.connect(path)
            con.row_factory = sqlite3.Row
            rows = {r["msg_id"]: dict(r) for r in con.execute("SELECT * FROM emails")}
            idx = {r[1] for r in con.execute("PRAGMA index_list(emails)")}
            con.close()
        self.assertEqual(set(rows), {"old-1", "old-2", "old-3"})  # nothing deleted
        self.assertEqual(rows["old-1"]["status"], "parsed")
        self.assertEqual(rows["old-1"]["internal_ms"], ALERT_MS)
        self.assertEqual(rows["old-1"]["auth"], "legacy")
        self.assertIsNone(rows["old-1"]["dedup_key"])
        self.assertIsNone(rows["old-3"]["internal_ms"])
        self.assertIn("ux_emails_dedup", idx)

    def test_backfilled_card_key_catches_a_resend(self):
        with tenancy.use(control_tenant(self)):
            with db.tx() as con:
                con.execute("INSERT INTO emails(msg_id, account, received_at, sender, status, amount) VALUES"
                            "('legacy-1','a@gmail.com','2026-11-20T18:40+05:30','HDFC <alerts@hdfcbank.net>','parsed',64500)")
                con.execute("INSERT INTO txns(msg_id, amount, instrument) VALUES('legacy-1', 64500, 'HDFC Credit Card •1111')")
                con.execute("UPDATE emails SET internal_ms=NULL")
                ingest_guard.backfill(con)
                row = con.execute("SELECT alert_card_key, internal_ms FROM emails WHERE msg_id='legacy-1'").fetchone()
                self.assertEqual(row["alert_card_key"], "hdfc|64500|1111")
                st = sync.ingest(con, gmail_msg("new-1", "<new@hdfcbank.net>", ms=ALERT_MS + 30_000), "new-1", "b@gmail.com",
                                 None, lambda: ("", []), {"created": 0, "ignored": 0, "failed": 0, "amount": 0},
                                 lambda *_: None)
                self.assertEqual(st, "duplicate")


def control_tenant(case):
    case.make_owner()
    with control.tx() as c:
        return c.execute("SELECT id FROM tenants").fetchone()[0]
