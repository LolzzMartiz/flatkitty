"""Inbound: token before parse, hostile MIME rejected fast, trust check before queueing and before the LLM budget."""
import time
from unittest import mock

from app import control, db, inbound, quota, tenancy, worker
from tests.saas_fixture import SaasCase
from tests.test_inbound import AUTH_BAKERY, RECEIPT, RelaySecret, auth_for, signed


def _flat_parts(n):
    return b"From: a@b.c\nSubject: x\nContent-Type: multipart/mixed; boundary=B\n\n" + \
        b"--B\nContent-Type: text/plain\n\nhi\n" * n


def _nested(n):
    raw = b"From: a@b.c\nSubject: x\nContent-Type: multipart/mixed; boundary=b0\n\n"
    return raw + b"".join(f"--b{i}\nContent-Type: multipart/mixed; boundary=b{i + 1}\n\n".encode() for i in range(n))


ATTACH = RECEIPT.replace(b"Content-Type: text/plain; charset=\"utf-8\"\n\n",
                         b"Content-Type: multipart/mixed; boundary=B\n\n--B\nContent-Type: text/plain\n\n") \
    .replace(b"Paid by UPI.\n", b"Paid by UPI.\n--B\nContent-Type: application/pdf\nContent-Disposition: attachment;"
             b" filename=r.pdf\n\n%PDF-1.4 fake\n--B--\n").replace(b"synthetic-receipt-0002", b"synthetic-att-7777")


class InboundBase(RelaySecret, SaasCase):
    def setUp(self):
        super().setUp()
        self.owner = self.make_owner()
        self.token = self.owner.get("/api/household").json()["inbound_address"].split("@")[0]

    def post_eml(self, raw, token=None, auth=None):
        path = f"/inbound/{token or self.token}"
        hdrs = signed(path, raw, auth if auth is not None else auth_for(raw))
        return self.client("10.20.0.1").post(path, content=raw, headers={"Content-Type": "message/rfc822", **hdrs})


class HostileMimeTests(InboundBase):
    def test_many_parts_rejected_fast(self):
        t = time.time()
        r = self.post_eml(_flat_parts(50000), auth=AUTH_BAKERY)
        self.assertTrue(400 <= r.status_code < 500, r.status_code)
        self.assertLess(time.time() - t, 1.5)

    def test_deep_nesting_rejected_fast(self):
        t = time.time()
        r = self.post_eml(_nested(3000), auth=AUTH_BAKERY)
        self.assertTrue(400 <= r.status_code < 500, r.status_code)
        self.assertLess(time.time() - t, 1.5)

    def test_huge_header_block_rejected(self):
        r = self.post_eml(b"From: a@b.c\n" + b"X-H: v\n" * 40000 + b"\nbody", auth=AUTH_BAKERY)
        self.assertTrue(400 <= r.status_code < 500, r.status_code)

    def test_unknown_token_is_refused_before_any_parse(self):
        with mock.patch.object(inbound, "parse_raw", side_effect=AssertionError("parsed for an unknown token")):
            self.assertEqual(self.post_eml(RECEIPT, token="0" * 24).status_code, 404)

    def test_normal_mail_still_parses(self):
        self.assertEqual(self.post_eml(RECEIPT).status_code, 200)


class TrustBeforeQueueTests(InboundBase):
    def test_untrusted_attachment_mail_is_not_queued(self):
        r = self.post_eml(ATTACH, auth="")  # no relay verdict: the sender is unproven
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "unverified")
        with control.tx() as c:
            tid = c.execute("SELECT id FROM tenants").fetchone()[0]
        with tenancy.use(tid), db.tx() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM inbound_queue WHERE status='queued'").fetchone()[0], 0)

    def test_trusted_attachment_mail_is_still_queued(self):
        r = self.post_eml(ATTACH, auth=AUTH_BAKERY)
        self.assertEqual((r.status_code, r.json()["status"]), (202, "queued"))

    def test_drain_does_not_charge_llm_for_untrusted_mail(self):
        with control.tx() as c:
            tid = c.execute("SELECT id FROM tenants").fetchone()[0]
        msg = inbound.to_msg(inbound.parse_raw(ATTACH), None)  # no verdict
        with tenancy.use(tid):
            with db.tx() as con:
                inbound._queue(con, msg, "forced")
            with mock.patch.object(quota, "charge_llm", side_effect=AssertionError("charged for untrusted mail")):
                inbound.drain_queue(log=lambda *_: None)
            with db.tx() as con:
                self.assertEqual(con.execute("SELECT COUNT(*) FROM inbound_queue WHERE status='queued'").fetchone()[0], 0)
