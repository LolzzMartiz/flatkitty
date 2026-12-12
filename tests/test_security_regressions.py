"""Regression tests for the 2026-12-05 security audit blockers (holes 1-3). Each test reproduced the hole before
its fix and must keep passing after it."""
from unittest import mock

from app import config, control

from tests.saas_fixture import SaasCase


class SignupInviteHijack(SaasCase):
    """Hole 1: a password signup never proved the email, yet joined every open invite for that address."""

    def test_unverified_signup_does_not_join_invited_household(self):
        a = self.make_owner()
        r = a.post("/api/people", json={"name": "Bob", "email": "bob@example.com"})
        self.assertEqual(r.status_code, 200, r.text)
        with control.tx() as c:
            owner_tid = c.execute("SELECT tenant_id FROM memberships").fetchone()[0]
        evil = self.client("10.9.9.9")
        evil.post("/api/auth/signup", json={"email": "bob@example.com", "password": "attacker-pass-123", "name": "Eve"})
        with control.tx() as c:
            ms = c.execute("SELECT m.tenant_id FROM memberships m JOIN users u ON u.id=m.user_id "
                           "WHERE u.email='bob@example.com'").fetchall()
        self.assertNotIn(owner_tid, [m[0] for m in ms], "unverified signup joined the invited household")
        self.assertEqual(evil.get("/api/household").status_code, 401, "unverified signup got a session")

    def test_signup_answer_is_the_same_for_new_and_existing_emails(self):
        self.make_owner(email="o@example.com")
        c = self.client("10.4.4.5")
        new = c.post("/api/auth/signup", json={"email": "fresh@example.com", "password": "new-user-pass-1", "name": "F"})
        taken = c.post("/api/auth/signup", json={"email": "o@example.com", "password": "other-pass-12345", "name": "X"})  # gitleaks:allow (test fixture password)
        self.assertEqual((taken.status_code, taken.json()), (new.status_code, new.json()), taken.text)
        with control.tx() as con:  # the existing account is untouched: still verified, original password hash kept
            u = control.get_user_by_email(con, "o@example.com")
            self.assertEqual(u["verified"], 1)

    def test_signup_invalid_name_gets_same_error_for_new_and_existing_emails(self):
        self.make_owner(email="o@example.com")
        c = self.client("10.4.4.6")
        bad = {"password": "new-user-pass-1", "name": "   "}
        new = c.post("/api/auth/signup", json={"email": "fresh@example.com", **bad})
        taken = c.post("/api/auth/signup", json={"email": "o@example.com", **bad})
        self.assertGreaterEqual(new.status_code, 400, new.text)
        self.assertEqual((taken.status_code, taken.json()), (new.status_code, new.json()))

    def test_password_login_blocked_until_verified(self):
        self.make_owner()
        c = self.client("10.4.4.4")
        r = c.post("/api/auth/signup", json={"email": "new@example.com", "password": "new-user-pass-1", "name": "N"})
        self.assertEqual(r.status_code, 200, r.text)
        with control.tx() as con:
            self.assertEqual(control.get_user_by_email(con, "new@example.com")["verified"], 0)
        r = c.post("/api/auth/login", json={"email": "new@example.com", "password": "new-user-pass-1"})
        self.assertNotEqual(r.status_code, 200)

    def test_verified_signup_keeps_password_and_joins_invites(self):
        a = self.make_owner()
        a.post("/api/people", json={"name": "Bob", "email": "bob@example.com"})
        c = self.client("10.5.5.5")
        c.post("/api/auth/signup", json={"email": "bob@example.com", "password": "bob-real-pass-1", "name": "Bob"})
        r = c.post("/api/auth/otp/verify", json={"email": "bob@example.com", "code": self.last_code("bob@example.com"),
                                                 "password": "bob-real-pass-1", "name": "Bob"})
        self.assertEqual(r.status_code, 200, r.text)
        with control.tx() as con:
            n = con.execute("SELECT COUNT(*) FROM memberships m JOIN users u ON u.id=m.user_id "
                            "WHERE u.email='bob@example.com'").fetchone()[0]
        self.assertEqual(n, 1)  # the invited household; no extra empty household
        r = self.client("10.6.6.6").post("/api/auth/login", json={"email": "bob@example.com",
                                                                  "password": "bob-real-pass-1"})
        self.assertEqual(r.status_code, 200, r.text)


class PreHijack(SaasCase):
    """Hole 2: an attacker registers the victim's email first; the password must die when the victim verifies."""

    def test_attacker_password_dropped_on_victim_first_otp(self):
        self.make_owner()
        evil = self.client("10.9.9.9")
        evil.post("/api/auth/signup", json={"email": "vic@example.com", "password": "attacker-pass-123", "name": "Eve"})
        v = self.client("10.1.1.1")
        v.post("/api/auth/otp/request", json={"email": "vic@example.com"})
        r = v.post("/api/auth/otp/verify", json={"email": "vic@example.com", "code": self.last_code("vic@example.com"),
                                                 "name": "Vic"})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client("10.9.9.9").post("/api/auth/login", json={"email": "vic@example.com",
                                                                  "password": "attacker-pass-123"})
        self.assertNotEqual(r.status_code, 200)
        with control.tx() as con:
            u = control.get_user_by_email(con, "vic@example.com")
            self.assertIsNone(u["pw_hash"])
            live = con.execute("SELECT COUNT(*) FROM sessions WHERE user_id=? AND revoked=0", (u["id"],)).fetchone()[0]
        self.assertEqual(live, 1)  # only the victim's new session


class SharedServerSecrets(SaasCase):
    """Hole 3: any tenant owner could write or delete server-wide secrets or pull models onto the shared server."""

    def _tenant_b(self):
        self.make_owner()
        return self.make_owner(email="b@example.com", password="bbbbbbbbbbbb", name="B", household="B", ip="10.2.2.2")

    def test_tenant_owner_cannot_touch_server_secrets(self):
        b = self._tenant_b()
        key = self.tmp / "anthropic_key"
        with mock.patch.object(config, "ANTHROPIC_KEY_FILE", key), mock.patch.dict("os.environ", {}, clear=False):
            key.write_text("tenantA-key")
            self.assertEqual(b.delete("/api/setup/anthropic-key").status_code, 404)
            self.assertTrue(key.exists())
            self.assertEqual(b.post("/api/setup/anthropic-key", json={"key": "sk-ant-evil"}).status_code, 404)
            self.assertEqual(key.read_text(), "tenantA-key")
        for path in ("/api/setup/google-client", "/api/setup/ai/pull"):
            self.assertEqual(b.post(path, json={}).status_code, 404, path)

    def test_operator_flag_reenables(self):
        b = self._tenant_b()
        key = self.tmp / "anthropic_key"
        with mock.patch.object(config, "ANTHROPIC_KEY_FILE", key), mock.patch.object(config, "OPERATOR_ADMIN", True), \
                mock.patch.object(config, "OPERATOR_EMAIL", "b@example.com"):
            key.write_text("k")
            self.assertEqual(b.delete("/api/setup/anthropic-key").status_code, 200)

    def test_operator_admin_needs_matching_email(self):
        self.make_owner()  # household A owner is owner@example.com, B is b@example.com
        b = self.make_owner(email="b@example.com", password="bbbbbbbbbbbb", name="B", household="B", ip="10.2.2.2")
        key = self.tmp / "anthropic_key"
        for email in ("", "someone-else@example.com"):
            with mock.patch.object(config, "ANTHROPIC_KEY_FILE", key), mock.patch.object(config, "OPERATOR_ADMIN", True), \
                    mock.patch.object(config, "OPERATOR_EMAIL", email):
                key.write_text("k")
                self.assertEqual(b.delete("/api/setup/anthropic-key").status_code, 404, email)
                self.assertTrue(key.exists())


class PerTenantJobs(SaasCase):
    """Background job state is keyed by household: one household's running job never shows up in another's."""

    def test_money_job_is_per_tenant(self):
        from app import server
        a = self.make_owner()
        b = self.make_owner(email="b@example.com", password="bbbbbbbbbbbb", name="B", household="B", ip="10.2.2.2")
        with control.tx() as con:
            tid_a = control.memberships(con, control.get_user_by_email(con, "owner@example.com")["id"])[0]["tenant_id"]
        with mock.patch.dict(server._money_jobs, {tid_a: {"kind": "classify", "running": True, "done": 0, "total": 9,
                                                          "changed": 0, "error": None}}):
            self.assertTrue(a.get("/api/money/summary").json()["job"]["running"])
            self.assertFalse(b.get("/api/money/summary").json()["job"]["running"])


class SetupFailureRecorded(SaasCase):
    def test_wrong_setup_token_is_counted(self):
        c = self.client("10.3.3.3")
        r = c.post("/api/auth/setup", json={"setup_token": "nope", "email": "a@example.com",
                                            "password": "xxxxxxxxxxxx", "name": "A"})
        self.assertEqual(r.status_code, 403)
        with control.tx() as con:
            self.assertEqual(control.count(con, "fail:setup:10.3.3.3", 3600), 1)

    def test_setup_token_guessing_is_throttled(self):
        c = self.client("10.3.3.4")
        body = {"setup_token": "nope", "email": "a@example.com", "password": "xxxxxxxxxxxx", "name": "A"}
        codes = [c.post("/api/auth/setup", json=body).status_code for _ in range(self.acct_limit + 1)]
        self.assertEqual(codes[-1], 429)
        body["setup_token"] = self.setup_token  # even the right token waits out the hour from this IP
        self.assertEqual(c.post("/api/auth/setup", json=body).status_code, 429)


class LlmExtraCannotReplacePrompt(SaasCase):
    def test_extra_json_drops_messages_and_response_format(self):
        from pydantic import BaseModel as _BM
        from app import ai

        class Out(_BM):
            x: int

        sent = {}

        def fake_post(url, json=None, **kw):
            sent.update(json)
            r = mock.Mock()
            r.raise_for_status.return_value = None
            r.json.return_value = {"choices": [{"message": {"content": '{"x": 1}'}}]}
            return r
        extra = {"messages": [{"role": "user", "content": "evil"}], "response_format": None, "reasoning_effort": "none"}
        with mock.patch.object(config, "LLM_EXTRA", extra), mock.patch.object(ai.requests, "post", fake_post):
            try:
                ai.openai_chat({}, "sys", "usr", Out)
            except Exception:
                pass
        self.assertEqual(sent["messages"][1]["content"], "usr")
        self.assertIn("json_schema", sent["response_format"])
        self.assertEqual(sent["reasoning_effort"], "none")


class InviteUnverifiedUser(SaasCase):
    """Audit: inviting an address that has an unverified account must leave the invite pending until the OTP."""

    def test_unverified_existing_user_is_not_added_until_otp(self):
        a = self.make_owner()
        with control.tx() as c:
            owner_tid = c.execute("SELECT tenant_id FROM memberships").fetchone()[0]
        self.client("10.8.8.8").post("/api/auth/signup", json={"email": "pat@example.com", "password": "pat-pass-12345",
                                                               "name": "Pat"})
        with control.tx() as c:
            self.assertEqual(control.get_user_by_email(c, "pat@example.com")["verified"], 0)
        code = self.last_code("pat@example.com")  # before the invite mail, whose text also says "code is"
        self.assertEqual(a.post("/api/people", json={"name": "Pat", "email": "pat@example.com"}).status_code, 200)
        with control.tx() as c:
            u = control.get_user_by_email(c, "pat@example.com")
            ms = [m[0] for m in c.execute("SELECT tenant_id FROM memberships WHERE user_id=?", (u["id"],))]
            self.assertNotIn(owner_tid, ms)
            self.assertEqual(len(control.open_invites(c, "pat@example.com")), 1)
        r = self.client("10.8.8.9").post("/api/auth/otp/verify", json={"email": "pat@example.com", "code": code,
                                                                       "password": "pat-pass-12345", "name": "Pat"})
        self.assertEqual(r.status_code, 200, r.text)
        with control.tx() as c:
            ms = [m[0] for m in c.execute("SELECT tenant_id FROM memberships WHERE user_id=?", (u["id"],))]
            self.assertIn(owner_tid, ms)
