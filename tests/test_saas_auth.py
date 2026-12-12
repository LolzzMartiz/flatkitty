"""Item c: setup token, email + password (argon2), email OTP, sessions and devices, rate limits, no public names."""
from datetime import datetime, timedelta

from app import config, control, mailer
from tests.saas_fixture import SaasCase

PW = "correct horse battery"


class SetupTests(SaasCase):
    def test_fresh_install_lists_no_names_and_needs_setup(self):
        b = self.client().get("/api/bootstrap").json()
        self.assertEqual(b["people"], [])
        self.assertTrue(b["setup_required"])
        self.assertFalse(b["signup_open"])

    def test_setup_needs_the_logged_token(self):
        c = self.client()
        body = {"setup_token": "wrong", "email": "o@example.com", "password": PW, "name": "O"}
        self.assertEqual(c.post("/api/auth/setup", json=body).status_code, 403)
        # signup is refused until setup is done
        self.assertEqual(c.post("/api/auth/signup", json={**body, "setup_token": None}).status_code, 403)
        body["setup_token"] = self.setup_token
        self.assertEqual(c.post("/api/auth/setup", json=body).status_code, 200)
        self.assertEqual(c.get("/api/me").json()["name"], "O")
        self.assertEqual(c.post("/api/auth/setup", json=body).status_code, 409)  # one time only
        self.assertIsNone(control.ensure_setup_token(log=lambda *_: None))

    def test_password_is_argon2_and_policy(self):
        c = self.client()
        r = c.post("/api/auth/setup", json={"setup_token": self.setup_token, "email": "o@example.com",
                                            "password": "short", "name": "O"})
        self.assertEqual(r.status_code, 400)
        self.make_owner("o@example.com")
        with control.tx() as con:
            h = con.execute("SELECT pw_hash FROM users").fetchone()[0]
        self.assertTrue(h.startswith("$argon2id$"))

    def test_legacy_pin_routes_are_off(self):
        c = self.client()
        self.assertEqual(c.post("/api/login", json={"person_id": 1, "pin": "1234"}).status_code, 404)
        self.assertEqual(c.post("/api/setup/first-pin", json={"pin": "1234"}).status_code, 404)


class LoginTests(SaasCase):
    acct_limit = 3

    def setUp(self):
        super().setUp()
        self.make_owner("o@example.com")

    def test_login_logout(self):
        c = self.client("10.1.1.1")
        self.assertEqual(c.post("/api/auth/login", json={"email": "O@Example.com", "password": PW}).status_code, 200)
        self.assertEqual(c.get("/api/me").json()["email"], "o@example.com")
        c.post("/api/auth/logout")
        self.assertEqual(c.get("/api/me").status_code, 401)

    def test_wrong_password_and_unknown_user_look_the_same(self):
        c = self.client("10.1.1.2")
        a = c.post("/api/auth/login", json={"email": "o@example.com", "password": "nope nope nope"})
        b = c.post("/api/auth/login", json={"email": "ghost@example.com", "password": "nope nope nope"})
        self.assertEqual((a.status_code, a.json()), (b.status_code, b.json()))

    def test_account_limit_does_not_lock_out_the_owner_elsewhere(self):
        bad = self.client("10.6.6.6")
        for _ in range(3):
            self.assertEqual(bad.post("/api/auth/login", json={"email": "o@example.com", "password": "x" * 12}).status_code, 401)
        self.assertEqual(bad.post("/api/auth/login", json={"email": "o@example.com", "password": PW}).status_code, 429)
        good = self.client("10.2.2.2")  # the real owner, from home
        self.assertEqual(good.post("/api/auth/login", json={"email": "o@example.com", "password": PW}).status_code, 200)

    def test_sessions_list_and_revoke(self):
        laptop, phone = self.client("10.3.3.3"), self.client("10.4.4.4")
        for c in (laptop, phone):
            self.assertEqual(c.post("/api/auth/login", json={"email": "o@example.com", "password": PW}).status_code, 200)
        devices = laptop.get("/api/auth/sessions").json()["sessions"]
        self.assertGreaterEqual(len(devices), 3)  # setup + laptop + phone
        self.assertEqual(sum(d["current"] for d in devices), 1)
        phone_id = next(d["id"] for d in phone.get("/api/auth/sessions").json()["sessions"] if d["current"])
        self.assertEqual(laptop.delete(f"/api/auth/sessions/{phone_id}").status_code, 200)
        self.assertEqual(phone.get("/api/me").status_code, 401)
        self.assertEqual(laptop.delete("/api/auth/sessions/nope").status_code, 404)
        laptop.post("/api/auth/sessions/revoke-others")
        self.assertEqual(len(laptop.get("/api/auth/sessions").json()["sessions"]), 1)

    def test_session_tokens_are_stored_hashed(self):
        c = self.client("10.5.5.5")
        c.post("/api/auth/login", json={"email": "o@example.com", "password": PW})
        tok = c.cookies.get("fs_session")
        with control.tx() as con:
            hashes = [r[0] for r in con.execute("SELECT token_hash FROM sessions")]
        self.assertNotIn(tok, hashes)
        self.assertIn(control.sha(tok), hashes)


class IpLimitTests(SaasCase):
    ip_limit = 4

    def test_per_ip_limit(self):
        c = self.client("10.9.9.9")
        codes = [c.post("/api/auth/login", json={"email": f"u{i}@example.com", "password": "x" * 12}).status_code
                 for i in range(6)]
        self.assertIn(429, codes)
        self.assertEqual(codes[0], 401)

    def test_forwarded_header_ignored_without_trust_proxy(self):
        from unittest import mock
        from app import config
        with mock.patch.object(config, "TRUST_PROXY", False):
            codes = [self.client(f"10.8.8.{i}").post("/api/auth/login",
                                                    json={"email": "a@example.com", "password": "x" * 12}).status_code
                     for i in range(6)]
        self.assertIn(429, codes)  # all came from the same real client despite different X-Real-IP


class OtpTests(SaasCase):
    def setUp(self):
        super().setUp()
        self.owner = self.make_owner("o@example.com")

    def test_otp_login(self):
        c = self.client("10.7.0.1")
        self.assertEqual(c.post("/api/auth/otp/request", json={"email": "o@example.com"}).status_code, 200)
        code = self.last_code("o@example.com")
        self.assertIsNotNone(code)
        self.assertEqual(c.post("/api/auth/otp/verify", json={"email": "o@example.com", "code": "000000" if code != "000000" else "111111"}).status_code, 401)
        self.assertEqual(c.post("/api/auth/otp/verify", json={"email": "o@example.com", "code": code}).status_code, 200)
        self.assertEqual(c.get("/api/me").json()["is_owner"], True)
        # one use only
        self.assertEqual(self.client("10.7.0.2").post("/api/auth/otp/verify", json={"email": "o@example.com", "code": code}).status_code, 401)

    def test_otp_request_does_not_reveal_accounts(self):
        from unittest import mock
        from app import config
        with mock.patch.object(config, "FEATURE_SIGNUP", False):
            a = self.client().post("/api/auth/otp/request", json={"email": "o@example.com"})
            b = self.client().post("/api/auth/otp/request", json={"email": "nobody@example.com"})
        self.assertEqual(a.json(), b.json())
        self.assertIsNone(self.last_code("nobody@example.com"))

    def test_invited_flatmate_joins_by_code_and_is_not_owner(self):
        r = self.owner.post("/api/people", json={"name": "Kiran", "email": "kiran@example.com"})
        self.assertTrue(r.json()["invited"])
        self.assertTrue(any(m["to"] == "kiran@example.com" and "invited" in m["subject"] for m in mailer.outbox))
        k = self.client("10.7.0.3")
        k.post("/api/auth/otp/request", json={"email": "kiran@example.com"})
        self.assertEqual(k.post("/api/auth/otp/verify", json={"email": "kiran@example.com",
                                                              "code": self.last_code("kiran@example.com")}).status_code, 200)
        me = k.get("/api/me").json()
        self.assertEqual((me["name"], me["is_owner"]), ("Kiran", False))
        self.assertEqual(k.get("/api/summary").status_code, 403)   # owner-only
        self.assertEqual(k.get("/api/my").status_code, 200)        # own statement
        # removing the flatmate ends their access at once
        self.owner.patch(f"/api/people/{me['id']}", json={"active": False})
        self.assertEqual(k.get("/api/me").status_code, 401)

    def test_otp_wrong_guesses_are_capped_per_email_and_ip(self):
        c = self.client("10.7.0.4")
        c.post("/api/auth/otp/request", json={"email": "o@example.com"})
        code = self.last_code("o@example.com")
        wrong = "123456" if code != "123456" else "654321"
        for i in range(control.OTP_MAX_ATTEMPTS):  # one network burns only its own guesses
            self.client("10.7.1.9").post("/api/auth/otp/verify", json={"email": "o@example.com", "code": wrong})
        r = self.client("10.7.1.9").post("/api/auth/otp/verify", json={"email": "o@example.com", "code": code})
        self.assertIn(r.status_code, (401, 429))  # that network is locked out even with the right code
        r = self.client("10.7.2.1").post("/api/auth/otp/verify", json={"email": "o@example.com", "code": code})
        self.assertEqual(r.status_code, 200, r.text)  # the victim, from their own network, still gets in

    def test_distributed_guessing_burns_the_code_after_ten(self):
        with control.tx() as con:
            code = control.new_otp(con, "o@example.com")
            wrong = "000000" if code != "000000" else "111111"
            for i in range(control.OTP_ROW_MAX_ATTEMPTS):  # each guess from a fresh network
                self.assertFalse(control.check_otp(con, "o@example.com", wrong, f"10.9.0.{i}"))
            self.assertFalse(control.check_otp(con, "o@example.com", code, "10.9.1.1"))  # code is gone
        self.assertLessEqual(control.OTP_ROW_MAX_ATTEMPTS, 10)

    def test_per_email_daily_wrong_code_ceiling(self):
        with control.tx() as con:
            for i in range(control.OTP_EMAIL_FAILS_PER_DAY):
                control.record(con, "otpfail:o@example.com")
            code = control.new_otp(con, "o@example.com")
            self.assertFalse(control.check_otp(con, "o@example.com", code, "10.9.2.2"))

    def test_ipv6_clients_share_a_slash64_bucket(self):
        from app.auth import _bucket
        self.assertEqual(_bucket("2001:db8:1:2::1"), _bucket("2001:db8:1:2:ffff::9"))
        self.assertNotEqual(_bucket("2001:db8:1:2::1"), _bucket("2001:db8:1:3::1"))
        self.assertEqual(_bucket("10.0.0.1"), "10.0.0.1")

    def test_otp_reissue_within_a_minute_keeps_the_live_code(self):
        c = self.client("10.7.0.4")
        c.post("/api/auth/otp/request", json={"email": "o@example.com"})
        code = self.last_code("o@example.com")
        n = len(mailer.outbox)
        self.client("10.7.5.5").post("/api/auth/otp/request", json={"email": "o@example.com"})  # an attacker re-requests
        self.assertEqual(len(mailer.outbox), n)  # nothing new was issued
        r = self.client("10.7.2.1").post("/api/auth/otp/verify", json={"email": "o@example.com", "code": code})
        self.assertEqual(r.status_code, 200, r.text)

    def test_otp_reissue_after_a_minute_replaces_the_code(self):
        with control.tx() as con:
            first = control.new_otp(con, "o@example.com")
            self.assertIsNone(control.new_otp(con, "o@example.com"))
            con.execute("UPDATE otps SET created=?", ((datetime.fromisoformat(control.now()) - timedelta(minutes=2)).isoformat(timespec="seconds"),))
            second = control.new_otp(con, "o@example.com")
        self.assertTrue(second)

    def test_otp_verify_ignores_global_account_ceiling(self):
        c = self.client("10.7.0.4")
        c.post("/api/auth/otp/request", json={"email": "o@example.com"})
        code = self.last_code("o@example.com")
        with control.tx() as con:  # wrong tries from many addresses piled up on the account
            for i in range(config.RATE_ACCOUNT_PER_HOUR * 5 + 1):
                control.record(con, "fail:o@example.com")
        r = self.client("10.7.2.1").post("/api/auth/otp/verify", json={"email": "o@example.com", "code": code})
        self.assertEqual(r.status_code, 200, r.text)
