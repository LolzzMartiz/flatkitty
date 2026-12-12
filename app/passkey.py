"""Optional passkey (WebAuthn) sign-in next to email + password / emailed code. Off unless FEATURE_PASSKEY=1.

- A passkey belongs to one user *in one household* (control.passkeys.tenant_id). Signing in with it opens a session
  for that household only, even when the same user is a member of others, and only while the membership still exists.
- Adding one needs a signed-in owner or member who proves it is them again (password, or a fresh emailed code when the
  account has no password). Removing one needs only the session.
- Challenges are random, stored server-side, single use (deleted when read, even if verification then fails) and expire
  after CHALLENGE_TTL seconds. Registration challenges are bound to the user and household that asked for them.
- Origin is checked twice: the Origin header (when sent) against the allowed list, and clientDataJSON by py_webauthn
  together with the RP ID (config.DOMAIN).
- The user handle is a random id kept per (user, household), never the email.
- Adding or removing a passkey (and changing the password, which removes them) emails the account.
- PASSKEY_ORIGIN extras must be https (http only when PUBLIC is off) and on DOMAIN or a subdomain; others are dropped.
- A signature counter that does not go forward (when either side is non-zero) means a cloned authenticator: the
  credential is disabled and the sign-in refused. Authenticators that always send 0 (synced passkeys) are fine.
- Rate limits: sign-in per client IP and failures per IP through app/quota.py and control.hit; the add/remove calls per
  user through control.hit.
"""
import json
import logging
import secrets
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from webauthn import (generate_authentication_options, generate_registration_options, options_to_json,
                      verify_authentication_response, verify_registration_response)
from webauthn.helpers import (bytes_to_base64url, base64url_to_bytes, parse_authentication_credential_json,
                              parse_registration_credential_json)
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                      ResidentKeyRequirement, UserVerificationRequirement)

from . import auth, config, control, quota

CHALLENGE_TTL = 120          # seconds
MAX_PER_USER = 10
RP_NAME = "FlatSplit"
log = logging.getLogger("flatsplit.passkey")
FAIL = "Passkey sign-in failed. Use your password or an emailed code instead."


def rp_id() -> str:
    return config.PASSKEY_RP_ID


def _origin_ok(o: str) -> bool:
    """An extra origin must be https (http only off-PUBLIC), carry no path, and sit on DOMAIN or a subdomain of it.
    Quick-tunnel hosts are refused outright: anyone can get one."""
    try:
        u = urlsplit(o)
        host = (u.hostname or "").lower()
        u.port  # raises on a bad port
    except ValueError:
        return False
    if u.scheme not in ("https", "http") or (u.scheme == "http" and config.PUBLIC):
        return False
    if u.path or u.query or u.fragment or u.username or not host:
        return False
    if host == "trycloudflare.com" or host.endswith(".trycloudflare.com"):
        return False
    d = config.DOMAIN
    return host == d or host.endswith("." + d)


def allowed_origins() -> list[str]:
    extra = []
    for o in (config.PASSKEY_ORIGIN or "").split(","):
        o = o.strip().rstrip("/")
        if not o:
            continue
        if _origin_ok(o):
            extra.append(o)
        else:
            log.warning("PASSKEY_ORIGIN entry ignored (needs https and DOMAIN or a subdomain): %s", o)
    if config.PUBLIC:
        base = [f"https://{config.DOMAIN}"]
    else:  # plain-http local dev: the origin carries the port
        base = [f"http://{config.DOMAIN}", f"http://{config.DOMAIN}:{config.PORT}"]
    return base + [o for o in dict.fromkeys(extra) if o not in base]


def _enabled():
    if not config.FEATURE_PASSKEY:
        raise HTTPException(404, "Not Found")


def _check_origin(request: Request):
    """Same rule for every passkey POST: a browser-sent Origin must be ours. (Cookies are SameSite=strict as well.)"""
    o = request.headers.get("origin")
    if o is not None and o.rstrip("/") not in allowed_origins():
        raise HTTPException(403, "Cross-origin request refused")


def _gate(request: Request):
    _enabled()
    _check_origin(request)


# ---------- challenge store ----------

def new_challenge(con, purpose, user_id=None, tenant_id=None, handle=None):
    con.execute("DELETE FROM passkey_challenges WHERE expires<?", (time.time(),))
    cid, ch = secrets.token_urlsafe(24), secrets.token_bytes(32)
    con.execute("INSERT INTO passkey_challenges VALUES(?,?,?,?,?,?,?)",
                (cid, purpose, user_id, tenant_id, ch, time.time() + CHALLENGE_TTL, handle))
    return cid, ch


def take_challenge(con, cid, purpose, user_id=None, tenant_id=None):
    """(challenge bytes, user handle) or None. Deleted on the first read whatever the outcome, so a replay finds nothing."""
    row = con.execute("SELECT * FROM passkey_challenges WHERE id=?", (str(cid or "")[:64],)).fetchone()
    if not row:
        return None
    if con.execute("DELETE FROM passkey_challenges WHERE id=?", (row["id"],)).rowcount != 1:
        return None
    if row["expires"] < time.time() or row["purpose"] != purpose:
        return None
    if purpose == "reg" and (row["user_id"] != user_id or row["tenant_id"] != tenant_id):
        return None
    return bytes(row["challenge"]), (bytes(row["handle"]) if row["handle"] else None)


# ---------- credential store ----------

def user_handle(con, user_id, tenant_id) -> bytes:
    r = con.execute("SELECT user_handle FROM passkeys WHERE user_id=? AND tenant_id=? LIMIT 1",
                    (user_id, tenant_id)).fetchone()
    return base64url_to_bytes(r[0]) if r else secrets.token_bytes(32)


def list_for(con, user_id, tenant_id):
    return [dict(r) for r in con.execute(
        "SELECT id, name, created, last_used, disabled FROM passkeys WHERE user_id=? AND tenant_id=? ORDER BY created",
        (user_id, tenant_id))]


# ---------- API ----------

class ReauthIn(BaseModel):
    password: str | None = None
    code: str | None = None
    name: str | None = None


class FinishIn(BaseModel):
    challenge_id: str
    credential: dict
    name: str | None = None


def _bad(msg="Could not verify that passkey.", code=400):
    raise HTTPException(code, msg)


def make_router(member_dep):
    r = APIRouter(prefix="/api/auth/passkey", dependencies=[Depends(_enabled)])  # flag off: 404 before auth or body checks

    def member(request: Request, _=Depends(member_dep)):
        a = auth._auth(request)
        if a["role"] not in ("owner", "member"):
            raise HTTPException(403, "Only the household's owner or members can add passkeys")
        return a

    def _throttled(a):
        with control.tx() as con:
            if not control.hit(con, f"throttle:passkey:{a['user_id']}", *reversed(quota.THROTTLES["passkey"])):
                raise HTTPException(429, "Too many passkey requests. Try again later.")

    @r.get("")
    def listing(request: Request, a=Depends(member)):
        with control.tx() as con:
            return {"passkeys": list_for(con, a["user_id"], a["tenant_id"])}

    @r.delete("/{pid}")
    def remove(pid: str, request: Request, a=Depends(member)):
        _gate(request)
        _throttled(a)
        with control.tx() as con:
            n = con.execute("DELETE FROM passkeys WHERE id=? AND user_id=? AND tenant_id=?",
                            (pid, a["user_id"], a["tenant_id"])).rowcount
        if not n:
            raise HTTPException(404, "No such passkey")
        auth.notify_security(a["email"], "A passkey was removed from your FlatSplit account",
                             "A passkey was removed from your account.")
        return {"ok": True}

    @r.post("/register/begin")
    def register_begin(body: ReauthIn, request: Request, a=Depends(member)):
        _gate(request)
        _throttled(a)
        ip, email = auth.client_ip(request), a["email"]
        with control.tx() as con:
            auth._account_gate(con, email, ip)
        with control.tx() as con:  # own transaction so a failure record survives the 401 below
            u = con.execute("SELECT pw_hash FROM users WHERE id=?", (a["user_id"],)).fetchone()
            if u and u["pw_hash"]:
                ok = control.check_password(body.password or "", u["pw_hash"])
            else:
                ok = bool(body.code) and control.check_otp(con, email, body.code, ip)
            if not ok:
                auth._fail(con, email, ip)
        if not ok:
            raise HTTPException(401, "Confirm it is you: wrong password or code.")
        with control.tx() as con:
            have = list_for(con, a["user_id"], a["tenant_id"])
            if len(have) >= MAX_PER_USER:
                raise HTTPException(409, f"At most {MAX_PER_USER} passkeys per person.")
            handle = user_handle(con, a["user_id"], a["tenant_id"])
            cid, ch = new_challenge(con, "reg", a["user_id"], a["tenant_id"], handle)
            exclude = [PublicKeyCredentialDescriptor(id=base64url_to_bytes(x["cred_id"])) for x in
                       con.execute("SELECT cred_id FROM passkeys WHERE user_id=? AND tenant_id=?",
                                   (a["user_id"], a["tenant_id"])).fetchall()]
        opts = generate_registration_options(
            rp_id=rp_id(), rp_name=RP_NAME, user_name=email, user_display_name=email.split("@")[0], user_id=handle,
            challenge=ch, exclude_credentials=exclude, timeout=CHALLENGE_TTL * 1000,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED, user_verification=UserVerificationRequirement.REQUIRED))
        return {"challenge_id": cid, "options": json.loads(options_to_json(opts))}

    @r.post("/register/finish")
    def register_finish(body: FinishIn, request: Request, a=Depends(member)):
        _gate(request)
        _throttled(a)
        with control.tx() as con:
            got = take_challenge(con, body.challenge_id, "reg", a["user_id"], a["tenant_id"])
        if got is None:
            _bad("That request expired. Start again.")
        ch, handle = got
        try:
            cred = parse_registration_credential_json(body.credential)
            v = verify_registration_response(credential=cred, expected_challenge=ch, expected_rp_id=rp_id(),
                                             expected_origin=allowed_origins(), require_user_verification=True)
        except Exception:
            _bad()
        cred_id = bytes_to_base64url(v.credential_id)
        name = " ".join((body.name or "Passkey").split())[:40] or "Passkey"
        transports = ",".join(t.value for t in (cred.response.transports or []))
        with control.tx() as con:
            if con.execute("SELECT 1 FROM passkeys WHERE cred_id=?", (cred_id,)).fetchone():
                raise HTTPException(409, "That passkey is already registered.")
            if len(list_for(con, a["user_id"], a["tenant_id"])) >= MAX_PER_USER:
                raise HTTPException(409, f"At most {MAX_PER_USER} passkeys per person.")
            pid = control.new_id(12)
            con.execute("INSERT INTO passkeys(id, user_id, tenant_id, cred_id, public_key, sign_count, user_handle, name,"
                        " transports, created) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (pid, a["user_id"], a["tenant_id"], cred_id, v.credential_public_key, v.sign_count,
                         bytes_to_base64url(handle), name, transports, control.now()))
        auth.notify_security(a["email"], "A passkey was added to your FlatSplit account",
                             f"The passkey \"{name}\" was added to your account.")
        return {"ok": True, "id": pid}

    @r.post("/login/begin")
    def login_begin(request: Request):
        """Usernameless: the browser offers the passkeys it holds for this site, so nothing here reveals who has one."""
        _gate(request)
        with control.tx() as con:
            auth._ip_gate(con, request)
            quota.hit_named(con, "passkey", f"ip:{auth.client_ip(request)}")
            cid, ch = new_challenge(con, "auth")
        opts = generate_authentication_options(rp_id=rp_id(), challenge=ch, timeout=CHALLENGE_TTL * 1000,
                                               user_verification=UserVerificationRequirement.REQUIRED)
        return {"challenge_id": cid, "options": json.loads(options_to_json(opts))}

    @r.post("/login/finish")
    def login_finish(body: FinishIn, request: Request, response: Response):
        _gate(request)
        ip = auth.client_ip(request)
        with control.tx() as con:
            auth._ip_gate(con, request)
            if control.count(con, f"fail:passkey:{ip}", 3600) >= config.RATE_ACCOUNT_PER_HOUR * 4:
                raise HTTPException(429, "Too many failed passkey sign-ins from this network. Try again later.")
            got = take_challenge(con, body.challenge_id, "auth")
        ok = False
        if got is not None:
            ch = got[0]
            with control.tx() as con:
                ok = _finish_login(con, request, response, body.credential, ch)
                if not ok:
                    control.record(con, f"fail:passkey:{ip}")
        if not ok:
            raise HTTPException(401, FAIL)
        return {"ok": True}

    def _finish_login(con, request, response, credential, ch) -> bool:
        try:
            cred = parse_authentication_credential_json(credential)
            row = con.execute("SELECT * FROM passkeys WHERE cred_id=?", (bytes_to_base64url(cred.raw_id),)).fetchone()
            if not row or row["disabled"]:
                return False
            handle = cred.response.user_handle
            if handle is not None and bytes(handle) != base64url_to_bytes(row["user_handle"]):
                return False
            # sign_count 0 here: the counter rule is applied below so a regression can also disable the credential
            v = verify_authentication_response(credential=cred, expected_challenge=ch, expected_rp_id=rp_id(),
                                               expected_origin=allowed_origins(),
                                               credential_public_key=bytes(row["public_key"]),
                                               credential_current_sign_count=0, require_user_verification=True)
        except Exception:
            return False
        old, new = row["sign_count"] or 0, v.new_sign_count
        if (old or new) and new <= old:
            con.execute("UPDATE passkeys SET disabled=1 WHERE id=?", (row["id"],))
            return False
        # The household comes from the credential, never from the request; the membership must still exist.
        m = [x for x in control.memberships(con, row["user_id"]) if x["tenant_id"] == row["tenant_id"]]
        usr = con.execute("SELECT verified FROM users WHERE id=?", (row["user_id"],)).fetchone()
        if not m or not usr or not usr["verified"]:
            return False
        con.execute("UPDATE passkeys SET sign_count=?, last_used=? WHERE id=?", (new, control.now(), row["id"]))
        control.clear(con, f"fail:passkey:{auth.client_ip(request)}")
        auth._start_session(con, request, response, row["user_id"], row["tenant_id"])
        return True

    return r
