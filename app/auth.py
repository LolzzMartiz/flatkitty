"""SaaS login (F04, F06): email + password (argon2id) or a one-time code sent by email, sessions with a device list
and revoke, per-IP and per-account rate limits, and a first-run setup token. No endpoint lists names before login.

Rate limits (control.auth_events):
- every auth call: RATE_IP_PER_MIN per client IP per minute
- failed password or code: RATE_ACCOUNT_PER_HOUR per account *and IP*, so a stranger guessing from elsewhere can't
  lock the real user out (the old PIN lockout could be abused that way), plus a 5x higher per-account ceiling
  that slows a distributed guesser
- login codes sent: 5 per account per hour
"""
import re

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from . import account_api, config, control, db, mailer, tenancy
from . import modules as modules_mod

COOKIE = "fs_session"
MIN_PASSWORD = 10
EMAIL_RE = re.compile(r"^[^@\s<>]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")
BAD_LOGIN = "Wrong email or password."
OTP_SENDS_PER_HOUR = 5


def client_ip(request: Request) -> str:
    """Behind Caddy (TRUST_PROXY=1) the real client is in X-Real-IP, which Caddy sets from its trusted client IP.
    Without TRUST_PROXY the header is ignored, so a client can't pick its own rate-limit bucket."""
    if config.TRUST_PROXY:
        ip = request.headers.get("x-real-ip", "").strip()
        if ip:
            return _bucket(ip[:64])
    return _bucket(request.client.host) if request.client else "unknown"


def client_addr(request: Request) -> str:
    """The full client address, for records (consent, sessions). Rate limits use client_ip, which buckets IPv6."""
    if config.TRUST_PROXY:
        ip = request.headers.get("x-real-ip", "").strip()
        if ip:
            return ip[:64]
    return request.client.host if request.client else "unknown"


def _bucket(ip: str) -> str:
    """Rate-limit bucket: an IPv6 client is grouped by its /64 (one subscriber gets a whole /64), IPv4 as is."""
    if ":" in ip:
        import ipaddress
        try:
            return str(ipaddress.ip_network(ip + "/64", strict=False))
        except ValueError:
            return ip
    return ip


def set_cookie(response: Response, tok: str):
    response.set_cookie(COOKIE, tok, max_age=config.SESSION_DAYS * 86400, httponly=True, samesite="strict",
                        secure=config.PUBLIC, path="/")


def _ip_gate(con, request):
    if not control.hit(con, f"ip:{client_ip(request)}", 60, config.RATE_IP_PER_MIN):
        raise HTTPException(429, "Too many attempts from this network. Wait a minute and try again.")


def _account_gate(con, email, ip, global_ceiling=True):
    """global_ceiling: also stop when the account has too many wrong tries from anywhere. Not used for the emailed
    code: there a stranger's guesses must not lock the real owner out, so only the (email, ip) count applies."""
    if control.count(con, f"fail:{email}:{ip}", 3600) >= config.RATE_ACCOUNT_PER_HOUR or \
            (global_ceiling and control.count(con, f"fail:{email}", 3600) >= config.RATE_ACCOUNT_PER_HOUR * 5):
        raise HTTPException(429, "Too many wrong tries from this network. Wait a while and try again.")


def _fail(con, email, ip):
    control.record(con, f"fail:{email}:{ip}")
    control.record(con, f"fail:{email}")


def _valid_email(email):
    e = control.norm_email(email)
    if not EMAIL_RE.fullmatch(e):
        raise HTTPException(400, "Enter a valid email address")
    return e


def _valid_password(pw):
    if len(pw or "") < MIN_PASSWORD:
        raise HTTPException(400, f"Use a password of at least {MIN_PASSWORD} characters")
    if len(pw) > 256:
        raise HTTPException(400, "That password is too long")
    return pw


def create_household(con, email, name, household, password=None, verified=False, plan=None, modules=None):
    """New user + tenant + owner person in a fresh tenant DB. Returns (user_id, tenant_id)."""
    uid = create_or_get_user(con, email, password, verified)
    tid = control.create_tenant(con, (household or f"{name}'s flat")[:60])
    if plan or modules is not None:
        modules_mod.set_tenant_plan(con, tid, plan or modules_mod.DEFAULT_PLAN, modules)
    with tenancy.use(tid):
        db.init(owner_name=name, owner_email=email)
        with db.tx() as tcon:
            pid = tcon.execute("SELECT id FROM people WHERE is_owner=1").fetchone()[0]
    control.add_membership(con, uid, tid, pid, "owner")
    return uid, tid


def create_or_get_user(con, email, password=None, verified=False):
    u = control.get_user_by_email(con, email)
    if u:
        return u["id"]
    return control.create_user(con, email, password, verified)


def _start_session(con, request, response, user_id, tenant_id=None):
    ms = control.memberships(con, user_id)
    if not ms:
        raise HTTPException(403, "This account isn't part of any household yet. Ask your flat's owner to add your email.")
    tid = tenant_id if tenant_id and any(m["tenant_id"] == tenant_id for m in ms) else ms[0]["tenant_id"]
    tok, sid = control.new_session(con, user_id, tid, client_addr(request), request.headers.get("user-agent", ""))
    set_cookie(response, tok)
    return sid


class SetupIn(BaseModel):
    setup_token: str
    email: str
    password: str
    name: str
    household: str | None = None


class SignupIn(BaseModel):
    email: str
    password: str
    name: str
    household: str | None = None
    consent: bool = False          # accepted the privacy policy
    adult: bool = False            # confirmed 18 or older
    policy_version: str | None = None


class LoginIn(BaseModel):
    email: str
    password: str


class OtpRequest(BaseModel):
    email: str


class OtpVerify(BaseModel):
    email: str
    code: str
    password: str | None = None  # finishing a password signup: proves the code-holder also chose the password
    name: str | None = None
    household: str | None = None
    consent: bool = False          # only used for a passwordless signup
    adult: bool = False
    policy_version: str | None = None


class PasswordIn(BaseModel):
    password: str                       # the new password
    current_password: str | None = None  # required when the account already has one
    code: str | None = None              # emailed code (POST /otp/request), required when it has none


def make_router(member_dep):
    r = APIRouter(prefix="/api/auth")

    @r.get("/state")
    def state(request: Request):
        with control.tx() as con:
            setup = not control.users_exist(con)
        return {"setup_required": setup, "signup_open": config.FEATURE_SIGNUP and not setup, "passkey": config.FEATURE_PASSKEY,
                "logged_in": bool(getattr(request.state, "auth", None))}

    @r.post("/setup")
    def setup(body: SetupIn, request: Request, response: Response):
        """The first account on a fresh install. Needs the one-time token from the server logs."""
        with control.tx() as con:
            _ip_gate(con, request)
            if control.count(con, f"fail:setup:{client_ip(request)}", 3600) >= config.RATE_ACCOUNT_PER_HOUR:
                raise HTTPException(429, "Too many wrong setup tokens. Try again later.")
        with control.tx() as con:
            if control.users_exist(con):
                raise HTTPException(409, "Setup is already done. Log in instead.")
            good = control.check_setup_token(con, body.setup_token.strip())
        if not good:
            with control.tx() as con:  # its own transaction: the 403 below would roll back a record made in the next
                control.record(con, f"fail:setup:{client_ip(request)}")
            raise HTTPException(403, "Wrong setup token. It is printed in the server logs.")
        with control.tx() as con:
            if control.users_exist(con) or not control.check_setup_token(con, body.setup_token.strip()):
                raise HTTPException(409, "Setup is already done. Log in instead.")
            email, pw = _valid_email(body.email), _valid_password(body.password)
            uid, tid = create_household(con, email, _name(body.name), body.household, pw, verified=True)
            con.execute("DELETE FROM meta WHERE key='setup_token_hash'")
            _start_session(con, request, response, uid, tid)
        return {"ok": True}

    @r.post("/signup")
    def signup(body: SignupIn, request: Request, response: Response):
        with control.tx() as con:
            _ip_gate(con, request)
        if not config.FEATURE_SIGNUP:
            raise HTTPException(403, "Signup is closed. Ask your flat's owner to invite you.")
        email, pw = _valid_email(body.email), _valid_password(body.password)
        with control.tx() as con:
            if not control.users_exist(con):
                raise HTTPException(403, "Finish first-run setup with the setup token first.")
            # Validate before the lookup so invalid input gets the same answer for new and existing emails.
            _name(body.name)
            account_api.check_consent(body.consent, body.adult, body.policy_version)
            if control.get_user_by_email(con, email):
                # Same answer as a new signup, so this endpoint does not reveal which emails have accounts.
                return {"ok": True, "verify_required": True}
            # Unverified until the inbox owner proves it with a code: no session, no household, no invites yet.
            # otp_verify finishes the signup (and keeps this password only if the same person sends it again).
            control.create_user(con, email, pw, verified=False)
            send = control.hit(con, f"otp:{email}", 3600, OTP_SENDS_PER_HOUR)
            code = control.new_otp(con, email) if send else None
        account_api.store_consent(email, client_addr(request), body.consent, body.adult, body.policy_version)
        if code:
            _send_code(email, code)
        return {"ok": True, "verify_required": True}

    @r.post("/login")
    def login(body: LoginIn, request: Request, response: Response):
        email, ip = control.norm_email(body.email), client_ip(request)
        with control.tx() as con:
            _ip_gate(con, request)
            _account_gate(con, email, ip)
        with control.tx() as con:
            u = control.get_user_by_email(con, email)
            ok = control.check_password(body.password or "", u["pw_hash"] if u else None)
            if not ok:
                _fail(con, email, ip)
            elif not u["verified"]:  # only said after a correct password, so it reveals nothing new
                raise HTTPException(403, "Confirm your email first: sign in with the code we emailed you.")
            else:
                control.clear(con, f"fail:{email}:{ip}")
                _start_session(con, request, response, u["id"])
        if not ok:
            raise HTTPException(401, BAD_LOGIN)
        return {"ok": True}

    @r.post("/otp/request")
    def otp_request(body: OtpRequest, request: Request):
        """Always answers the same, so it can't be used to find out who has an account."""
        email = _valid_email(body.email)
        with control.tx() as con:
            _ip_gate(con, request)
            known = bool(control.get_user_by_email(con, email)) or bool(control.open_invites(con, email))
            can_create = config.FEATURE_SIGNUP and control.users_exist(con)
            send = (known or can_create) and control.hit(con, f"otp:{email}", 3600, OTP_SENDS_PER_HOUR)
            code = control.new_otp(con, email) if send else None
        if code:
            _send_code(email, code)
        return {"ok": True, "sent_if_allowed": True}

    @r.post("/otp/verify")
    def otp_verify(body: OtpVerify, request: Request, response: Response):
        email, ip = _valid_email(body.email), client_ip(request)
        with control.tx() as con:
            _ip_gate(con, request)
            _account_gate(con, email, ip, global_ceiling=False)
        with control.tx() as con:
            if not control.check_otp(con, email, body.code, ip):
                _fail(con, email, ip)
                ok = False
            else:
                ok = True
                u = control.get_user_by_email(con, email)
                if u:
                    uid = u["id"]
                    if not u["verified"] and not (body.password and
                                                  control.check_password(body.password, u["pw_hash"])):
                        # First proof of this inbox, by someone who didn't (or can't) give the signup password:
                        # whoever registered the address may be an attacker, so their password and sessions die.
                        con.execute("UPDATE users SET pw_hash=NULL WHERE id=?", (uid,))
                        con.execute("UPDATE sessions SET revoked=1 WHERE user_id=?", (uid,))
                    con.execute("UPDATE users SET verified=1 WHERE id=?", (uid,))
                    control.accept_invites(con, uid, email)
                    if not control.memberships(con, uid) and config.FEATURE_SIGNUP:  # finishing a password signup
                        create_household(con, email, _name(body.name or email.split("@")[0]), body.household)
                elif control.open_invites(con, email):  # an invited flatmate's first sign-in
                    uid = control.create_user(con, email, verified=True)
                    control.accept_invites(con, uid, email)
                elif config.FEATURE_SIGNUP and control.users_exist(con):  # passwordless signup
                    account_api.check_consent(body.consent, body.adult, body.policy_version)
                    account_api.store_consent(email, client_addr(request), body.consent, body.adult, body.policy_version,
                                              con=con)
                    uid, _ = create_household(con, email, _name(body.name or email.split("@")[0]), body.household,
                                              verified=True)
                else:
                    raise HTTPException(403, "Signup is closed. Ask your flat's owner to invite you.")
                _start_session(con, request, response, uid)
        if not ok:
            raise HTTPException(401, "Wrong or expired code.")
        return {"ok": True}

    @r.post("/logout")
    def logout(request: Request, response: Response):
        with control.tx() as con:
            control.revoke_by_token(con, request.cookies.get(COOKIE, ""))
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @r.get("/sessions")
    def sessions(request: Request):
        a = _auth(request)
        with control.tx() as con:
            rows = control.list_sessions(con, a["user_id"])
        for x in rows:
            x["current"] = x["id"] == a["session_id"]
        with control.tx() as con:
            u = con.execute("SELECT pw_hash FROM users WHERE id=?", (a["user_id"],)).fetchone()
        return {"email": a["email"], "sessions": rows, "has_password": bool(u and u["pw_hash"])}

    @r.delete("/sessions/{sid}")
    def revoke(sid: str, request: Request):
        a = _auth(request)
        with control.tx() as con:
            n = control.revoke_session(con, a["user_id"], sid)
        if not n:
            raise HTTPException(404, "No such device")
        return {"ok": True}

    @r.post("/sessions/revoke-others")
    def revoke_others(request: Request):
        a = _auth(request)
        with control.tx() as con:
            n = control.revoke_others(con, a["user_id"], a["session_id"])
        return {"ok": True, "revoked": n}

    @r.post("/password")
    def set_password(body: PasswordIn, request: Request):
        """A session alone is not enough: a stolen cookie must not turn into a permanent password (and, through it,
        a passkey). Needs the current password, or a fresh code emailed to the account (also the reset path for a forgotten password)."""
        a = _auth(request)
        pw = _valid_password(body.password)
        ip, email = client_ip(request), a["email"]
        with control.tx() as con:
            _account_gate(con, email, ip)
        with control.tx() as con:  # own transaction so a failure record survives the 401 below
            u = con.execute("SELECT pw_hash FROM users WHERE id=?", (a["user_id"],)).fetchone()
            # Current password OR a fresh code sent to the account's own inbox: the code path is the reset route for
            # a forgotten password, and lets an owner take the account back after a hostile password change.
            ok = bool(u and u["pw_hash"] and body.current_password
                      and control.check_password(body.current_password, u["pw_hash"]))
            if not ok and body.code:
                ok = control.check_otp(con, email, body.code, ip)
            if not ok:
                _fail(con, email, ip)
            else:
                control.clear(con, f"fail:{email}:{ip}")
        if not ok:
            raise HTTPException(401, "Confirm it is you: wrong current password or code.")
        with control.tx() as con:
            con.execute("UPDATE users SET pw_hash=? WHERE id=?", (control.hash_password(pw), a["user_id"]))
            control.revoke_others(con, a["user_id"], a["session_id"])
            n = con.execute("DELETE FROM passkeys WHERE user_id=?", (a["user_id"],)).rowcount
        notify_security(email, "Your FlatSplit password was changed" + ("; your passkeys were removed" if n else ""),
                        "Your password was just changed and every other device was signed out."
                        + (f" {n} passkey(s) were removed; add them again if you want them." if n else ""))
        return {"ok": True, "passkeys_removed": n}

    return r


def notify_security(email, subject, text):
    """Tell the account's inbox about a sign-in change (password, passkey added or removed). Never blocks the change."""
    try:
        mailer.send(email, subject, text + "\nIf this was not you, sign in with an emailed code and change your password"
                                           " at once.")
    except Exception:
        pass


def _send_code(email, code):
    mailer.send(email, "Your FlatSplit sign-in code",
                f"Your code is {code}. It works once, for {control.OTP_TTL_MIN} minutes.\n"
                "If you didn't ask for it, ignore this email.")


def _auth(request):
    a = getattr(request.state, "auth", None)
    if not a:
        raise HTTPException(401, "login required")
    return a


def _name(name):
    n = " ".join((name or "").split())[:30]
    if not n:
        raise HTTPException(400, "Type your name")
    return n


def resolve_session(request: Request):
    """Used by the web middleware: the session row for this request's cookie, or None. Updates last_seen."""
    tok = request.cookies.get(COOKIE)
    if not tok:
        return None
    with control.tx() as con:
        row = control.lookup_session(con, tok)
        if row:
            control.touch_session(con, row["session_id"], row["last_seen"])
    return dict(row) if row else None
