"""T-0479: optional passkey sign-in. A software authenticator (ES256, 'none' attestation, built with `cryptography`
and `cbor2`) stands in for the browser; py_webauthn does the real verification. Covers the flag, re-auth, challenge
lifecycle (single use, expiry, purpose), replay, wrong origin and RP ID, sign-count regression, user handle and tenant
isolation."""
import hashlib
import json
import os
import struct
import time
from unittest import mock

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from app import config, control, passkey
from tests.saas_fixture import SaasCase
from webauthn.helpers import bytes_to_base64url as b64, base64url_to_bytes as unb64

PW = "correct horse battery"
ORIGIN = "https://flats.example.workers.dev"
RP = "flats.example.workers.dev"


class Authenticator:
    """A tiny platform authenticator: one resident ES256 credential."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(32)
        self.count = 0
        self.handle = None

    def _cose(self):
        n = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})

    def _client(self, typ, challenge_b64, origin):
        return json.dumps({"type": typ, "challenge": challenge_b64, "origin": origin, "crossOrigin": False}).encode()

    def register(self, options, origin=ORIGIN, rp=RP):
        self.handle = unb64(options["user"]["id"])
        cdj = self._client("webauthn.create", options["challenge"], origin)
        ad = (hashlib.sha256(rp.encode()).digest() + bytes([0x45]) + struct.pack(">I", self.count) + b"\0" * 16 +
              struct.pack(">H", len(self.cred_id)) + self.cred_id + self._cose())
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": ad})
        return {"id": b64(self.cred_id), "rawId": b64(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64(cdj), "attestationObject": b64(att), "transports": ["internal"]},
                "clientExtensionResults": {}}

    def assert_(self, options, origin=ORIGIN, rp=RP, count=None, handle=True):
        self.count = self.count + 1 if count is None else count
        cdj = self._client("webauthn.get", options["challenge"], origin)
        ad = hashlib.sha256(rp.encode()).digest() + bytes([0x05]) + struct.pack(">I", self.count)
        sig = self.key.sign(ad + hashlib.sha256(cdj).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64(self.cred_id), "rawId": b64(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64(cdj), "authenticatorData": b64(ad), "signature": b64(sig),
                             "userHandle": b64(self.handle) if handle else None},
                "clientExtensionResults": {}}


class PasskeyCase(SaasCase):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(config, "FEATURE_PASSKEY", True), mock.patch.object(config, "DOMAIN", RP),
                  mock.patch.object(config, "PASSKEY_RP_ID", RP),
                  mock.patch.object(config, "PASSKEY_ORIGIN", ORIGIN)):  # PUBLIC stays off: the test client needs http cookies
            p.start()
            self.patches.append(p)
        self.hdr = {"Origin": ORIGIN}

    def post(self, c, path, body=None, origin=ORIGIN):
        return c.post(f"/api/auth/passkey/{path}", json=body or {}, headers={"Origin": origin} if origin else {})

    def add_passkey(self, c, auth=None, name="Laptop"):
        auth = auth or Authenticator()
        b = self.post(c, "register/begin", {"password": PW})
        self.assertEqual(b.status_code, 200, b.text)
        b = b.json()
        r = self.post(c, "register/finish", {"challenge_id": b["challenge_id"],
                                             "credential": auth.register(b["options"]), "name": name})
        self.assertEqual(r.status_code, 200, r.text)
        return auth

    def login(self, auth, c=None, **kw):
        c = c or self.client("10.0.0.9")
        b = self.post(c, "login/begin").json()
        r = self.post(c, "login/finish", {"challenge_id": b["challenge_id"], "credential": auth.assert_(b["options"], **kw)})
        return c, r


class RegisterTests(PasskeyCase):
    def test_flag_off_means_404_everywhere(self):
        c = self.make_owner()
        with mock.patch.object(config, "FEATURE_PASSKEY", False):
            self.assertEqual(self.post(c, "login/begin").status_code, 404)
            self.assertEqual(self.post(c, "register/begin", {"password": PW}).status_code, 404)
            self.assertEqual(c.get("/api/auth/passkey").status_code, 404)
            self.assertFalse(c.get("/api/auth/state").json()["passkey"])
        self.assertTrue(c.get("/api/auth/state").json()["passkey"])

    def test_allowed_origins_follow_domain_and_public(self):
        with mock.patch.object(config, "PUBLIC", True), mock.patch.object(config, "PASSKEY_ORIGIN", ""):
            self.assertEqual(passkey.allowed_origins(), [ORIGIN])
        with mock.patch.object(config, "PUBLIC", False), mock.patch.object(config, "PASSKEY_ORIGIN", ""), \
                mock.patch.object(config, "PORT", 8790):
            self.assertEqual(passkey.allowed_origins(), [f"http://{RP}", f"http://{RP}:8790"])

    def test_needs_login_and_reauth(self):
        c = self.make_owner()
        self.assertEqual(self.post(self.client("10.0.0.5"), "register/begin", {"password": PW}).status_code, 401)
        self.assertEqual(self.post(c, "register/begin", {}).status_code, 401)
        self.assertEqual(self.post(c, "register/begin", {"password": "nope nope nope"}).status_code, 401)
        self.assertEqual(self.post(c, "register/begin", {"password": PW}).status_code, 200)

    def test_register_list_remove_and_user_handle_is_not_the_email(self):
        c = self.make_owner()
        a = self.add_passkey(c, name="  My   Laptop ")
        lst = c.get("/api/auth/passkey").json()["passkeys"]
        self.assertEqual([x["name"] for x in lst], ["My Laptop"])
        self.assertNotIn(b"owner@example.com", a.handle)
        self.assertEqual(len(a.handle), 32)
        with control.tx() as con:
            row = con.execute("SELECT * FROM passkeys").fetchone()
        self.assertEqual(unb64(row["user_handle"]), a.handle)
        self.assertEqual(c.delete(f"/api/auth/passkey/{lst[0]['id']}", headers=self.hdr).status_code, 200)
        self.assertEqual(c.get("/api/auth/passkey").json()["passkeys"], [])
        self.assertEqual(self.login(a)[1].status_code, 401)  # a removed passkey no longer signs in

    def test_same_credential_twice_is_refused(self):
        c = self.make_owner()
        a = self.add_passkey(c)
        b = self.post(c, "register/begin", {"password": PW}).json()
        r = self.post(c, "register/finish", {"challenge_id": b["challenge_id"], "credential": a.register(b["options"])})
        self.assertEqual(r.status_code, 409)

    def test_registration_with_wrong_origin_or_rp_id_fails(self):
        c = self.make_owner()
        for kw in ({"origin": "https://evil.example"}, {"rp": "evil.example"}):
            b = self.post(c, "register/begin", {"password": PW}).json()
            r = self.post(c, "register/finish", {"challenge_id": b["challenge_id"],
                                                 "credential": Authenticator().register(b["options"], **kw)})
            self.assertEqual(r.status_code, 400, kw)
        self.assertEqual(c.get("/api/auth/passkey").json()["passkeys"], [])

    def test_registration_challenge_is_bound_to_the_user_that_asked(self):
        c = self.make_owner()
        b = self.post(c, "register/begin", {"password": PW}).json()
        other = self.client("10.0.0.7")
        other.post("/api/auth/signup", json={"email": "b@example.com", "password": PW, "name": "B", "household": "B"})
        other.post("/api/auth/otp/verify", json={"email": "b@example.com", "code": self.last_code("b@example.com"),
                                                 "password": PW, "name": "B", "household": "B"})
        r = self.post(other, "register/finish", {"challenge_id": b["challenge_id"],
                                                 "credential": Authenticator().register(b["options"])})
        self.assertEqual(r.status_code, 400)

    def test_rate_limit_on_register(self):
        c = self.make_owner()
        with mock.patch.dict(passkey.quota.THROTTLES, {"passkey": (2, 3600)}):
            codes = [self.post(c, "register/begin", {"password": PW}).status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])

    def test_cross_origin_post_refused(self):
        c = self.make_owner()
        self.assertEqual(self.post(c, "register/begin", {"password": PW}, origin="https://evil.example").status_code, 403)
        self.assertEqual(self.post(self.client(), "login/begin", origin="https://evil.example").status_code, 403)


class LoginTests(PasskeyCase):
    def test_passkey_login_opens_the_session(self):
        c = self.make_owner()
        a = self.add_passkey(c)
        c2, r = self.login(a)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(c2.get("/api/me").json()["name"], "Owner A")
        with control.tx() as con:
            row = con.execute("SELECT sign_count, last_used FROM passkeys").fetchone()
        self.assertEqual(row["sign_count"], 1)
        self.assertTrue(row["last_used"])

    def test_login_begin_reveals_nothing_about_accounts(self):
        c = self.make_owner()
        self.add_passkey(c)
        o = self.post(self.client("10.0.0.3"), "login/begin").json()["options"]
        self.assertEqual(o.get("allowCredentials", []), [])
        self.assertEqual(o["rpId"], RP)
        self.assertEqual(o["userVerification"], "required")

    def test_challenge_is_single_use_replay_fails(self):
        c = self.make_owner()
        a = self.add_passkey(c)
        c2 = self.client("10.0.0.9")
        b = self.post(c2, "login/begin").json()
        cred = a.assert_(b["options"])
        body = {"challenge_id": b["challenge_id"], "credential": cred}
        self.assertEqual(self.post(c2, "login/finish", body).status_code, 200)
        self.assertEqual(self.post(self.client("10.0.0.8"), "login/finish", body).status_code, 401)  # replay
        with control.tx() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM passkey_challenges").fetchone()[0], 0)

    def test_failed_attempt_still_burns_the_challenge(self):
        c = self.make_owner()
        a = self.add_passkey(c)
        c2 = self.client("10.0.0.9")
        b = self.post(c2, "login/begin").json()
        bad = a.assert_(b["options"], origin="https://evil.example")
        self.assertEqual(self.post(c2, "login/finish", {"challenge_id": b["challenge_id"], "credential": bad}).status_code, 401)
        good = a.assert_(b["options"])
        self.assertEqual(self.post(c2, "login/finish", {"challenge_id": b["challenge_id"], "credential": good}).status_code, 401)

    def test_expired_challenge(self):
        c = self.make_owner()
        a = self.add_passkey(c)
        c2 = self.client("10.0.0.9")
        b = self.post(c2, "login/begin").json()
        cred = a.assert_(b["options"])
        with mock.patch.object(passkey.time, "time", return_value=time.time() + passkey.CHALLENGE_TTL + 5):
            r = self.post(c2, "login/finish", {"challenge_id": b["challenge_id"], "credential": cred})
        self.assertEqual(r.status_code, 401)

    def test_unknown_or_registration_challenge_is_not_accepted_for_login(self):
        c = self.make_owner()
        a = self.add_passkey(c)
        reg = self.post(c, "register/begin", {"password": PW}).json()
        r = self.post(self.client("10.0.0.9"), "login/finish",
                      {"challenge_id": reg["challenge_id"], "credential": a.assert_(reg["options"])})
        self.assertEqual(r.status_code, 401)
        r = self.post(self.client("10.0.0.9"), "login/finish", {"challenge_id": "nope", "credential": a.assert_(reg["options"])})
        self.assertEqual(r.status_code, 401)

    def test_wrong_origin_and_wrong_rp_id_fail(self):
        c = self.make_owner()
        a = self.add_passkey(c)
        for kw in ({"origin": "https://evil.example"}, {"rp": "evil.example"}):
            self.assertEqual(self.login(a, **kw)[1].status_code, 401, kw)
        self.assertEqual(self.login(a)[1].status_code, 200)

    def test_sign_count_regression_disables_the_credential(self):
        c = self.make_owner()
        a = self.add_passkey(c)
        self.assertEqual(self.login(a, count=5)[1].status_code, 200)
        self.assertEqual(self.login(a, count=5)[1].status_code, 401)   # not forward: cloned authenticator
        self.assertEqual(self.login(a, count=9)[1].status_code, 401)   # now disabled, even with a good counter
        with control.tx() as con:
            self.assertEqual(con.execute("SELECT disabled FROM passkeys").fetchone()[0], 1)

    def test_authenticator_that_always_sends_zero_is_fine(self):
        c = self.make_owner()
        a = self.add_passkey(c)
        self.assertEqual(self.login(a, count=0)[1].status_code, 200)
        self.assertEqual(self.login(a, count=0)[1].status_code, 200)

    def test_wrong_user_handle_fails(self):
        c = self.make_owner()
        a = self.add_passkey(c)
        a.handle = b"x" * 32
        self.assertEqual(self.login(a)[1].status_code, 401)

    def test_signature_from_another_key_fails(self):
        c = self.make_owner()
        a = self.add_passkey(c)
        forger = Authenticator()
        forger.cred_id, forger.handle = a.cred_id, a.handle
        self.assertEqual(self.login(forger)[1].status_code, 401)

    def test_failed_logins_are_rate_limited(self):
        c = self.make_owner()
        a = self.add_passkey(c)
        with mock.patch.object(config, "RATE_ACCOUNT_PER_HOUR", 1):
            codes = [self.login(a, self.client("10.0.0.9"), origin="https://evil.example")[1].status_code
                     for _ in range(6)]
        self.assertEqual(codes[:4], [401] * 4)
        self.assertEqual(codes[-1], 429)

    def test_login_refused_once_membership_is_gone(self):
        c = self.make_owner()
        a = self.add_passkey(c)
        with control.tx() as con:
            con.execute("DELETE FROM memberships")
        self.assertEqual(self.login(a)[1].status_code, 401)


class TenantIsolationTests(PasskeyCase):
    def test_passkey_from_household_a_never_opens_household_b(self):
        ca = self.make_owner("a@example.com", name="Alice", household="Flat A")
        a = self.add_passkey(ca)
        cb = self.make_owner("b@example.com", name="Bob", household="Flat B", ip="10.0.0.2")
        with control.tx() as con:
            ua = con.execute("SELECT id FROM users WHERE email='a@example.com'").fetchone()[0]
            tb = con.execute("SELECT tenant_id FROM memberships WHERE user_id<>?", (ua,)).fetchone()[0]
            ta = con.execute("SELECT tenant_id FROM passkeys").fetchone()[0]
        self.assertNotEqual(ta, tb)
        c2, r = self.login(a)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(c2.get("/api/me").json()["name"], "Alice")
        # Alice joins Bob's household too: the passkey still opens only the household it was registered in.
        with control.tx() as con:
            con.execute("INSERT INTO memberships(user_id,tenant_id,person_id,role,created) VALUES(?,?,?,?,?)", (ua, tb, 1, "member", control.now()))
            self.assertEqual(con.execute("SELECT tenant_id FROM passkeys").fetchone()[0], ta)
            sid = con.execute("SELECT tenant_id FROM sessions WHERE user_id=? ORDER BY rowid DESC LIMIT 1", (ua,)).fetchone()[0]
        self.assertEqual(sid, ta)
        c3, r = self.login(a, self.client("10.0.0.10"))
        self.assertEqual(c3.get("/api/me").json()["name"], "Alice")
        with control.tx() as con:
            self.assertEqual(con.execute("SELECT tenant_id FROM sessions WHERE user_id=? ORDER BY rowid DESC LIMIT 1", (ua,)).fetchone()[0], ta)

    def test_listing_and_removing_is_per_household(self):
        ca = self.make_owner("a@example.com", household="Flat A")
        self.add_passkey(ca)
        cb = self.make_owner("b@example.com", household="Flat B", ip="10.0.0.2")
        self.assertEqual(cb.get("/api/auth/passkey").json()["passkeys"], [])
        pid = ca.get("/api/auth/passkey").json()["passkeys"][0]["id"]
        self.assertEqual(cb.delete(f"/api/auth/passkey/{pid}", headers=self.hdr).status_code, 404)
        self.assertEqual(len(ca.get("/api/auth/passkey").json()["passkeys"]), 1)


class SecurityFixTests(PasskeyCase):
    def _mails(self, subject_part):
        from app import mailer
        return [m for m in mailer.outbox if subject_part in m["subject"]]

    def test_password_change_needs_current_password(self):
        c = self.make_owner()
        self.assertEqual(c.post("/api/auth/password", json={"password": "brand new password 123"}).status_code, 401)
        r = c.post("/api/auth/password", json={"password": "brand new password 123", "current_password": "wrong wrong wrong"})
        self.assertEqual(r.status_code, 401)
        r = c.post("/api/auth/password", json={"password": "brand new password 123", "current_password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.client("10.0.0.8").post("/api/auth/login", json={"email": "owner@example.com",
                         "password": "brand new password 123"}).status_code, 200)
        self.assertTrue(self._mails("password was changed"))

    def test_password_change_without_password_needs_emailed_code(self):
        c = self.make_owner()
        with control.tx() as con:
            con.execute("UPDATE users SET pw_hash=NULL")
        self.assertFalse(c.get("/api/auth/sessions").json()["has_password"])
        body = {"password": "brand new password 123"}
        self.assertEqual(c.post("/api/auth/password", json=body).status_code, 401)
        self.assertEqual(c.post("/api/auth/password", json={**body, "code": "000000"}).status_code, 401)
        c.post("/api/auth/otp/request", json={"email": "owner@example.com"})
        code = self.last_code("owner@example.com")
        self.assertEqual(c.post("/api/auth/password", json={**body, "code": code}).status_code, 200)
        self.assertEqual(c.post("/api/auth/password", json={**body, "code": code}).status_code, 401)  # single use

    def test_password_reset_with_emailed_code_when_password_exists(self):
        """Forgotten password / hostile change: a code from the account's own inbox resets it (R2 re-audit 2026-12-06)."""
        c = self.make_owner()
        body = {"password": "brand new password 123"}
        self.assertEqual(c.post("/api/auth/password", json={**body, "code": "000000"}).status_code, 401)
        c.post("/api/auth/otp/request", json={"email": "owner@example.com"})
        code = self.last_code("owner@example.com")
        self.assertEqual(c.post("/api/auth/password", json={**body, "code": code}).status_code, 200)
        self.assertEqual(self.client("10.0.0.9").post("/api/auth/login", json={"email": "owner@example.com",
                         "password": "brand new password 123"}).status_code, 200)

    def test_password_change_revokes_others_and_removes_passkeys(self):
        c = self.make_owner()
        a = self.add_passkey(c)
        other = self.client("10.0.0.20")
        self.assertEqual(other.post("/api/auth/login", json={"email": "owner@example.com", "password": PW}).status_code, 200)
        r = c.post("/api/auth/password", json={"password": "brand new password 123", "current_password": PW})
        self.assertEqual(r.json()["passkeys_removed"], 1)
        self.assertEqual(other.get("/api/auth/state").json()["logged_in"], False)
        self.assertEqual(c.get("/api/auth/passkey").json()["passkeys"], [])
        self.assertEqual(self.login(a)[1].status_code, 401)
        self.assertIn("removed", self._mails("password was changed")[-1]["subject"])

    def test_passkey_add_remove_send_notifications(self):
        c = self.make_owner()
        self.add_passkey(c)
        self.assertEqual(len(self._mails("passkey was added")), 1)
        pid = c.get("/api/auth/passkey").json()["passkeys"][0]["id"]
        c.delete(f"/api/auth/passkey/{pid}", headers=self.hdr)
        self.assertEqual(len(self._mails("passkey was removed")), 1)

    def test_otp_branch_for_passwordless_account(self):
        c = self.make_owner()
        with control.tx() as con:
            con.execute("UPDATE users SET pw_hash=NULL")
        self.assertEqual(self.post(c, "register/begin", {"code": "123456"}).status_code, 401)
        c.post("/api/auth/otp/request", json={"email": "owner@example.com"})
        r = self.post(c, "register/begin", {"code": self.last_code("owner@example.com")})
        self.assertEqual(r.status_code, 200, r.text)

    def test_deletion_removes_passkeys_and_challenges(self):
        c = self.make_owner()
        self.add_passkey(c)
        self.post(c, "register/begin", {"password": PW})
        from app import account_api
        account_api.ensure_tables()
        with control.tx() as con:
            uid, tid = con.execute("SELECT user_id, tenant_id FROM passkeys").fetchone()
            con.execute("INSERT INTO passkeys(id,user_id,tenant_id,cred_id,public_key,user_handle) VALUES('x','u2',?,'c2',x'00','h')", (tid,))
            control.hard_delete_user(con, uid)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM passkeys WHERE user_id=?", (uid,)).fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM passkey_challenges WHERE user_id=?", (uid,)).fetchone()[0], 0)
            control.hard_delete_household(con, tid)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0], 0)

    def test_member_removal_drops_their_passkeys(self):
        from app import people_api, tenancy
        c = self.make_owner()
        self.add_passkey(c)
        with control.tx() as con:
            uid, tid = con.execute("SELECT user_id, tenant_id FROM passkeys").fetchone()
            pid = con.execute("SELECT person_id FROM memberships WHERE user_id=?", (uid,)).fetchone()[0]
        with tenancy.use(tid):
            people_api._drop_member(pid)
        with control.tx() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0], 0)

    def test_flag_off_is_404_for_anonymous_too(self):
        anon = self.client("10.0.0.77")
        with mock.patch.object(config, "FEATURE_PASSKEY", False):
            self.assertEqual(anon.get("/api/auth/passkey").status_code, 404)
            self.assertEqual(self.post(anon, "register/begin", {"password": PW}).status_code, 404)
            self.assertEqual(self.post(anon, "register/begin", {}, origin="https://evil.example").status_code, 404)
            self.assertEqual(anon.delete("/api/auth/passkey/x").status_code, 404)
            self.assertEqual(anon.post("/api/auth/passkey/login/finish", json={"bad": 1}).status_code, 404)
            self.assertEqual(anon.post("/api/auth/passkey/register/finish", content=b"not json").status_code, 404)

    def test_user_handle_differs_per_household(self):
        c = self.make_owner()
        a1 = self.add_passkey(c)
        with control.tx() as con:
            uid, t1 = con.execute("SELECT user_id, tenant_id FROM passkeys").fetchone()
            h1 = passkey.user_handle(con, uid, t1)
            self.assertEqual(passkey.user_handle(con, uid, t1), h1)
            self.assertNotEqual(passkey.user_handle(con, uid, "other-tenant"), h1)
        self.assertEqual(a1.handle, h1)

    def test_extra_origins_are_validated(self):
        cases = {"https://app.flats.example.workers.dev": True, f"https://{RP}": True,
                 "https://evil.example": False,
                 "https://x.trycloudflare.com": False, "https://notflats.example.workers.dev": False,
                 "https://flats.example.workers.dev/path": False}
        for pub in (True, False):
            for o, ok in cases.items():
                with mock.patch.object(config, "PUBLIC", pub), mock.patch.object(config, "PASSKEY_ORIGIN", o):
                    n = len(passkey.allowed_origins()) - (1 if pub else 2)
                    self.assertEqual(n, 1 if ok and not (pub and o == f"https://{RP}") else 0, (pub, o))
        with mock.patch.object(config, "PUBLIC", False), mock.patch.object(config, "PASSKEY_ORIGIN", "http://flats.example.workers.dev:9"):
            self.assertIn("http://flats.example.workers.dev:9", passkey.allowed_origins())
        with mock.patch.object(config, "PUBLIC", True), mock.patch.object(config, "PASSKEY_ORIGIN", "http://flats.example.workers.dev:9"):
            self.assertNotIn("http://flats.example.workers.dev:9", passkey.allowed_origins())
        with mock.patch.object(config, "PUBLIC", False), mock.patch.object(config, "DOMAIN", "x.trycloudflare.com"), \
                mock.patch.object(config, "PASSKEY_ORIGIN", "https://x.trycloudflare.com"):
            self.assertEqual(len(passkey.allowed_origins()), 2)

    def test_throttle_is_per_user(self):
        c = self.make_owner()
        with control.tx() as con:
            uid = con.execute("SELECT id FROM users").fetchone()[0]
        with mock.patch.object(passkey.quota, "THROTTLES", {"passkey": (2, 3600)}):
            codes = [self.post(c, "register/begin", {"password": PW}).status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])
        with control.tx() as con:
            self.assertTrue(con.execute("SELECT 1 FROM auth_events WHERE key=?", (f"throttle:passkey:{uid}",)).fetchone())

    def test_register_finish_rechecks_max(self):
        c = self.make_owner()
        b = self.post(c, "register/begin", {"password": PW}).json()
        auth_ = Authenticator()
        cred = auth_.register(b["options"])
        with mock.patch.object(passkey, "MAX_PER_USER", 0):
            r = self.post(c, "register/finish", {"challenge_id": b["challenge_id"], "credential": cred})
        self.assertEqual(r.status_code, 409)
