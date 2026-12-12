"""Item d/e: inbound forwarding through the existing parsers; rules first, the LLM in the worker, timeouts to review."""
import secrets
import time
from pathlib import Path
from unittest import mock

from app import ai, config, control, extract, inbound, tenancy, worker
from tests.saas_fixture import SaasCase

FIX = Path(__file__).parent / "fixtures" / "inbound"
RECEIPT = b"""From: Orders <orders@corner-bakery.example>
To: x@in.localhost
Subject: Your order receipt #A1001
Date: Sat, 21 Nov 2026 13:10:00 +0530
Message-ID: <synthetic-receipt-0002@example.com>
Content-Type: text/plain; charset="utf-8"

Thanks for your order at Corner Bakery.
2 x Sourdough loaf  Rs 240.00
1 x Croissant       Rs 95.00
Order total: Rs 335.00
Paid by UPI.
"""


SECRET = "test-relay-secret"
AUTH_BAKERY = ("mx.cloudflare.net; dkim=pass header.d=corner-bakery.example header.s=s1;"
               " spf=pass smtp.mailfrom=orders@corner-bakery.example; dmarc=pass header.from=corner-bakery.example")
AUTH_HDFC = ("mx.cloudflare.net; dkim=pass (2048-bit key) header.d=hdfcbank.net header.s=sel;"
             " spf=fail smtp.mailfrom=owner+caf_=fwd@example.com; dmarc=pass (p=REJECT) header.from=hdfcbank.net")
AUTH_OWNER = ("mx.cloudflare.net; dkim=pass header.d=example.com; spf=pass smtp.mailfrom=owner@example.com;"
              " dmarc=pass header.from=example.com")
# A Gmail filter's auto-forward keeps the bank's headers and DKIM signature (no "Forwarded message" block).
AUTO_FWD_ALERT = b"""From: HDFC Bank InstaAlerts <alerts@hdfcbank.net>
To: owner@example.com
Subject: Alert : Update on your HDFC Bank Credit Card
Date: Fri, 20 Nov 2026 18:40:00 +0530
Message-ID: <Alert-77001@hdfcbank.net>
Content-Type: text/plain; charset="utf-8"

Dear Customer,

Rs. 645.00 has been debited from your HDFC Bank Credit Card ending 1111 towards BLINKIT on 20 Nov, 2026 at 18:39:12.

Warm Regards,
HDFC Bank
"""


def signed(path, body, auth="", envelope="sender@example.com", secret=SECRET, ts=None, nonce=None):
    """The headers the Cloudflare worker sends (deploy/cf-email-worker.js)."""
    ts = str(int(time.time()) if ts is None else ts)
    nonce = nonce or secrets.token_hex(16)
    return {"X-FS-Timestamp": ts, "X-FS-Nonce": nonce, "X-FS-Envelope-From": envelope, "X-FS-Auth": auth,
            "X-FS-Signature": inbound.relay_signature(secret, ts, nonce, path, envelope, auth, body)}


def auth_for(raw: bytes) -> str:
    if raw.startswith(b"From: HDFC"):
        return AUTH_HDFC
    if raw.startswith(b"From: Test Owner"):
        return AUTH_OWNER
    return AUTH_BAKERY


class RelaySecret:
    """Mixin: the relay secret is set and requests are signed, as in production."""
    def setUp(self):
        super().setUp()
        p = mock.patch.object(inbound, "SECRET", SECRET)
        p.start()
        self.addCleanup(p.stop)


def fake_extraction(*_a, **_k):
    return extract.Extraction(merchant="Corner Bakery", occurred_at="2026-11-21T13:10", total_paid=335.0,
                              carts=[extract.Cart(label="Corner Bakery", subtotal=335.0, items=[])],
                              payment_method="UPI", notes="", summary="bakery order", category="Food & Dining",
                              kind="invoice", is_spend=True)


class InboundTests(RelaySecret, SaasCase):
    def setUp(self):
        super().setUp()
        self.owner = self.make_owner()
        addr = self.owner.get("/api/household").json()["inbound_address"]
        self.token = addr.split("@")[0]

    def post_eml(self, raw, token=None, auth=None, **kw):
        path = f"/inbound/{token or self.token}"
        hdrs = signed(path, raw, auth if auth is not None else auth_for(raw))
        return self.client("10.20.0.1").post(path, content=raw, headers={"Content-Type": "message/rfc822", **hdrs, **kw})

    def test_hand_forwarded_bank_alert_is_held_unverified(self):
        # Even from the owner: a "From: alerts@hdfcbank.net" line in a body proves nothing (audit P04).
        r = self.post_eml((FIX / "forwarded_bank_alert.eml").read_bytes())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "unverified")
        self.assertIsNone(r.json()["expense_id"])
        self.assertEqual([e for e in self.owner.get("/api/expenses?month=2026-11").json() if e["total"] == 64500], [])

    def test_auto_forwarded_bank_alert_becomes_an_expense(self):
        raw = AUTO_FWD_ALERT
        r = self.post_eml(raw)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(r.json()["status"], ("parsed", "review"))
        self.assertTrue(r.json()["expense_id"])
        exps = self.owner.get("/api/expenses?month=2026-11").json()
        hit = [e for e in exps if e["total"] == 64500]
        self.assertEqual(len(hit), 1, exps)
        self.assertIn("BLINKIT", hit[0]["merchant"].upper())
        # the same mail again is a duplicate, not a second expense
        self.assertEqual(self.post_eml(raw).json()["status"], "duplicate")
        self.assertEqual(len([e for e in self.owner.get("/api/expenses?month=2026-11").json() if e["total"] == 64500]), 1)

    def test_unwrap_forwarded_header_block(self):
        p = inbound.unwrap_forwarded(inbound.parse_raw((FIX / "forwarded_bank_alert.eml").read_bytes()))
        self.assertIn("alerts@hdfcbank.net", p["sender"])
        self.assertTrue(p["subject"].startswith("Alert"))
        self.assertNotIn("Sharing this one", p["text"])

    def test_unknown_token_and_size_limit(self):
        self.assertEqual(self.post_eml(RECEIPT, token="0" * 24).status_code, 404)
        with mock.patch.object(inbound, "MAX_BYTES", 100):
            self.assertEqual(self.post_eml(RECEIPT).status_code, 413)

    def test_relay_secret(self):
        c = self.client("10.20.0.1")
        path = f"/inbound/{self.token}"
        self.assertEqual(c.post(path, content=RECEIPT, headers={"Content-Type": "message/rfc822"}).status_code, 401)
        # the old static header alone is no longer accepted
        self.assertEqual(c.post(path, content=RECEIPT, headers={"X-Inbound-Secret": SECRET}).status_code, 401)
        self.assertEqual(self.post_eml(RECEIPT).status_code, 200)

    def test_json_relay_with_to_address(self):
        import json as _json
        body = _json.dumps({"to": f"{self.token}@{config.INBOUND_DOMAIN}", "raw": AUTO_FWD_ALERT.decode()}).encode()
        r = self.client().post("/inbound", content=body,
                               headers={"Content-Type": "application/json", **signed("/inbound", body, AUTH_HDFC)})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["expense_id"])

    def test_mail_lands_only_in_its_household(self):
        other = self.make_owner("b@example.com", name="Owner B", household="Flat B", ip="10.0.0.2")
        self.post_eml((FIX / "forwarded_bank_alert.eml").read_bytes())
        self.assertEqual([e for e in other.get("/api/expenses?month=2026-11").json() if e["total"] == 64500], [])

    def _set_provider(self, provider):
        with control.tx() as c:
            tid = c.execute("SELECT id FROM tenants").fetchone()[0]
        from app import db
        with tenancy.use(tid):
            with db.tx() as con:
                con.execute("UPDATE settings SET value=? WHERE key='ai_provider'", (provider,))
        return tid

    def test_llm_off_saves_for_review_inline(self):
        self._set_provider("off")
        r = self.post_eml(RECEIPT)
        self.assertEqual(r.json()["status"], "review")

    def test_needs_llm_is_queued_then_read_by_the_worker(self):
        self._set_provider("openai")
        r = self.post_eml(RECEIPT)
        self.assertEqual(r.status_code, 202)
        self.assertEqual(r.json()["status"], "queued")
        with mock.patch.object(ai, "openai_chat", side_effect=fake_extraction):
            n = worker.one_pass(say=lambda *_: None)
        self.assertEqual(n, 1)
        exps = self.owner.get("/api/expenses?month=2026-11").json()
        self.assertTrue(any(e["merchant"] == "Corner Bakery" and e["total"] == 33500 for e in exps), exps)

    def test_llm_timeout_means_needs_review(self):
        self._set_provider("openai")
        self.post_eml(RECEIPT)
        with mock.patch.object(ai, "openai_chat", side_effect=ai.LLMTimeout("timed out")):
            worker.one_pass(say=lambda *_: None)
        exps = self.owner.get("/api/expenses?month=2026-11").json()
        row = next(e for e in exps if e["total"] == 33500)
        self.assertEqual(row["status"], "review")

    def test_llm_down_retries_then_falls_back_to_review(self):
        self._set_provider("openai")
        self.post_eml(RECEIPT)
        with mock.patch.object(ai, "openai_chat", side_effect=ai.LLMDown("unreachable")):
            for _ in range(3):
                worker.one_pass(say=lambda *_: None)
        exps = self.owner.get("/api/expenses?month=2026-11").json()
        self.assertTrue(any(e["total"] == 33500 and e["status"] == "review" for e in exps), exps)


class OpenAIClientTests(RelaySecret, SaasCase):
    def test_request_shape_and_timeout(self):
        import requests
        sent = {}

        class R:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {"choices": [{"message": {"content": fake_extraction().model_dump_json()}}]}

        def post(url, json=None, headers=None, timeout=None):
            sent.update(url=url, body=json, timeout=timeout)
            return R()
        with mock.patch.object(requests, "post", post):
            x = ai.openai_chat({"provider": "openai", "model": "m", "url": "http://llm:8080/v1"}, "sys", "user",
                               extract.Extraction, timeout=7)
        self.assertEqual(x.merchant, "Corner Bakery")
        self.assertEqual(sent["url"], "http://llm:8080/v1/chat/completions")
        self.assertEqual(sent["timeout"], (config.LLM_CONNECT_TIMEOUT, 7))
        self.assertEqual(sent["body"]["response_format"]["type"], "json_schema")
        with mock.patch.object(requests, "post", side_effect=requests.Timeout()):
            with self.assertRaises(ai.LLMTimeout):
                ai.openai_chat({"provider": "openai"}, "s", "u", extract.Extraction)
        with mock.patch.object(requests, "post", side_effect=requests.ConnectionError()):
            with self.assertRaises(ai.LLMDown):
                ai.openai_chat({"provider": "openai"}, "s", "u", extract.Extraction)

        class Empty(R):  # a "thinking" model that spent its tokens and left content empty
            def json(self):
                return {"choices": [{"message": {"content": "", "reasoning": "..."}}]}
        with mock.patch.object(requests, "post", lambda *a, **k: Empty()):
            with self.assertRaises(ai.LLMUnusable):
                ai.openai_chat({"provider": "openai"}, "s", "u", extract.Extraction)

    def test_unusable_reply_means_needs_review(self):
        owner = self.make_owner()
        token = owner.get("/api/household").json()["inbound_address"].split("@")[0]
        with control.tx() as c:
            tid = c.execute("SELECT id FROM tenants").fetchone()[0]
        from app import db
        with tenancy.use(tid):
            with db.tx() as con:
                con.execute("UPDATE settings SET value='openai' WHERE key='ai_provider'")
        self.client().post(f"/inbound/{token}", content=RECEIPT,
                           headers={"Content-Type": "message/rfc822", **signed(f"/inbound/{token}", RECEIPT, AUTH_BAKERY)})
        with mock.patch.object(ai, "openai_chat", side_effect=ai.LLMUnusable("empty")):
            worker.one_pass(say=lambda *_: None)
        exps = owner.get("/api/expenses?month=2026-11").json()
        self.assertTrue(any(e["total"] == 33500 and e["status"] == "review" for e in exps), exps)

    def test_defaults_are_local_and_cloud_is_off(self):
        self.assertFalse(config.ALLOW_CLOUD_LLM)
        self.assertNotIn("anthropic", config.LLM_URL)
        self.assertIn("3b", config.env("LLM_MODEL", "qwen2.5-3b-instruct-q4_k_m"))


class InboundAudit(RelaySecret, SaasCase):
    def test_saas_startup_requires_inbound_secret(self):
        with mock.patch.object(inbound, "SECRET", ""):
            with self.assertRaises(RuntimeError) as cm:
                inbound.require_secret()
            self.assertIn("INBOUND_SECRET", str(cm.exception))
        with mock.patch.object(inbound, "SECRET", "x" * 24):
            inbound.require_secret()
        for weak in ("s3cret", "change-me-long-random", "Change-Me-" + "x" * 30, "x" * 23):
            with mock.patch.object(inbound, "SECRET", weak):
                with self.assertRaises(RuntimeError, msg=weak):
                    inbound.require_secret()
        with mock.patch.object(inbound, "SECRET", ""), mock.patch.object(config, "MODE", "single"):
            inbound.require_secret()

    def test_mail_with_attachment_is_queued_not_parsed_in_request(self):
        owner = self.make_owner(email="att@example.com", password="aaaaaaaaaaaa", name="Att", household="Att", ip="10.7.7.7")
        token = owner.get("/api/household").json()["inbound_address"].split("@")[0]
        raw = RECEIPT.replace(b"Content-Type: text/plain; charset=\"utf-8\"\n\n", b"Content-Type: multipart/mixed; boundary=B\n\n--B\nContent-Type: text/plain\n\n") \
            .replace(b"Paid by UPI.\n", b"Paid by UPI.\n--B\nContent-Type: application/pdf\nContent-Disposition: attachment; filename=r.pdf\n\n%PDF-1.4 fake\n--B--\n") \
            .replace(b"synthetic-receipt-0002", b"synthetic-att-0009")
        with mock.patch.object(inbound, "attachment_reader", side_effect=AssertionError("parsed PDF in request")), \
                mock.patch.object(inbound.sync, "ingest", side_effect=AssertionError("ingested in request")):
            r = self.client("10.20.0.2").post(f"/inbound/{token}", content=raw, headers={
                "Content-Type": "message/rfc822", **signed(f"/inbound/{token}", raw, AUTH_BAKERY)})
        self.assertEqual(r.status_code, 202, r.text)
        self.assertEqual(r.json()["status"], "queued")
