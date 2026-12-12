"""Control database: who can log in and to which household. Small and shared; tenant data never lives here.

Tables
- users:       one per login email (argon2id password hash, optional: email OTP works without a password)
- tenants:     one per household; its data is DATA_DIR/tenants/<id>.db (app/tenancy.py)
- memberships: user <-> tenant, with the person row in the tenant DB and a role (owner | member)
- sessions:    hashed cookie tokens with device info, so a user can list and revoke devices
- otps:        hashed one-time login codes
- invites:     an owner added a flatmate with an email; their first OTP login joins them to the household
- auth_events: sliding-window counters for rate limits (per IP, per account+IP)
- meta:        the one-time setup token for first run
"""
import hashlib
import hmac
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from . import config

_ph = PasswordHasher()  # argon2id, library defaults (64 MiB, t=3, p=4)
OTP_TTL_MIN = 10
OTP_MAX_ATTEMPTS = 5
INVITE_DAYS = 14

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS users(
    id TEXT PRIMARY KEY, email TEXT UNIQUE COLLATE NOCASE NOT NULL, pw_hash TEXT, created TEXT, verified INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS tenants(
    id TEXT PRIMARY KEY, name TEXT, created TEXT, inbound_token TEXT UNIQUE, status TEXT DEFAULT 'active');
CREATE TABLE IF NOT EXISTS memberships(
    user_id TEXT, tenant_id TEXT, person_id INT, role TEXT, created TEXT, PRIMARY KEY(user_id, tenant_id));
CREATE TABLE IF NOT EXISTS sessions(
    id TEXT PRIMARY KEY, token_hash TEXT UNIQUE, user_id TEXT, tenant_id TEXT, created TEXT, last_seen TEXT,
    expires TEXT, ip TEXT, user_agent TEXT, revoked INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS otps(
    email TEXT COLLATE NOCASE, code_hash TEXT, expires TEXT, attempts INT DEFAULT 0, created TEXT);
CREATE TABLE IF NOT EXISTS invites(
    email TEXT COLLATE NOCASE, tenant_id TEXT, person_id INT, expires TEXT, used INT DEFAULT 0, created TEXT,
    PRIMARY KEY(email, tenant_id));
CREATE TABLE IF NOT EXISTS auth_events(key TEXT, at REAL);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
-- Per-household SMS forwarding (app/sms.py): path token + HMAC key the phone signs with.
CREATE TABLE IF NOT EXISTS sms_keys(tenant_id TEXT PRIMARY KEY, token TEXT UNIQUE, secret TEXT, created TEXT);
-- Passkeys (app/passkey.py): one row per credential, scoped to the household (tenant) it was registered in.
-- user_handle is a random id for the user (never the email). sign_count backs the cloned-authenticator check.
CREATE TABLE IF NOT EXISTS passkeys(
    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, tenant_id TEXT NOT NULL, cred_id TEXT UNIQUE NOT NULL,
    public_key BLOB NOT NULL, sign_count INT DEFAULT 0, user_handle TEXT NOT NULL, name TEXT, transports TEXT,
    created TEXT, last_used TEXT, disabled INT DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_passkey_user ON passkeys(user_id, tenant_id);
-- Short-lived single-use challenges, kept server-side (purpose 'reg' is bound to a user and household).
CREATE TABLE IF NOT EXISTS passkey_challenges(
    id TEXT PRIMARY KEY, purpose TEXT, user_id TEXT, tenant_id TEXT, challenge BLOB, expires REAL, handle BLOB);
CREATE INDEX IF NOT EXISTS ix_sess_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS ix_events ON auth_events(key, at);
CREATE INDEX IF NOT EXISTS ix_otp_email ON otps(email);
"""

_SYNC = config.env("SQLITE_SYNCHRONOUS", "NORMAL").upper()
if _SYNC not in ("OFF", "NORMAL", "FULL", "EXTRA"):
    _SYNC = "NORMAL"


def now():
    from . import ledger
    return ledger.now()


def _connect():
    try:  # mkdir only when the open fails (once per fresh install), not on every request
        con = sqlite3.connect(config.CONTROL_DB_PATH, timeout=30)
    except sqlite3.OperationalError:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(config.CONTROL_DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA synchronous=" + _SYNC)  # same crash-safe WAL setting as the tenant databases (app/db.py)
    con.execute("PRAGMA temp_store=MEMORY")
    return con


@contextmanager
def tx():
    con = _connect()
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init():
    with tx() as con:
        con.executescript(SCHEMA)
        from . import modules
        modules.migrate(con)  # plan/module columns; existing households become plan 'full'
    try:
        import os
        os.chmod(config.CONTROL_DB_PATH, 0o600)
    except OSError:
        pass


def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def new_id(n=12) -> str:
    return secrets.token_hex(n // 2 + n % 2)[:n]


def norm_email(email: str) -> str:
    return (email or "").strip().lower()


# ---------- passwords ----------

def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def check_password(pw: str, stored: str | None) -> bool:
    if not stored:
        _ph.hash("timing-equaliser")  # same cost whether or not the account has a password
        return False
    try:
        return _ph.verify(stored, pw)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


# ---------- first-run setup token ----------

def users_exist(con=None) -> bool:
    if con is None:
        with tx() as c:
            return users_exist(c)
    return bool(con.execute("SELECT 1 FROM users LIMIT 1").fetchone())


def ensure_setup_token(log=print):
    """While no user exists, keep a one-time setup token and print it to the logs (only the server operator can
    read them). The first account must present it (F06), so nobody who finds a fresh install can claim it."""
    with tx() as con:
        if users_exist(con):
            con.execute("DELETE FROM meta WHERE key='setup_token_hash'")
            return None
        tok = secrets.token_urlsafe(18)
        con.execute("INSERT OR REPLACE INTO meta VALUES('setup_token_hash', ?)", (sha(tok),))
    log(f"FlatSplit first-run setup token: {tok}  (open the app and enter it to create the first account)")
    return tok


def check_setup_token(con, tok: str) -> bool:
    row = con.execute("SELECT value FROM meta WHERE key='setup_token_hash'").fetchone()
    return bool(row and tok and hmac.compare_digest(row[0], sha(tok)))


# ---------- users, tenants ----------

def get_user_by_email(con, email):
    return con.execute("SELECT * FROM users WHERE email=?", (norm_email(email),)).fetchone()


def create_user(con, email, password=None, verified=False):
    uid = new_id(16)
    con.execute("INSERT INTO users(id, email, pw_hash, created, verified) VALUES(?,?,?,?,?)",
                (uid, norm_email(email), hash_password(password) if password else None, now(), int(verified)))
    return uid


def create_tenant(con, name):
    tid = new_id(16)
    con.execute("INSERT INTO tenants(id, name, created, inbound_token) VALUES(?,?,?,?)",
                (tid, name, now(), secrets.token_hex(12)))
    return tid


def add_membership(con, user_id, tenant_id, person_id, role, modules=None):
    """modules: list of module ids narrowing this member inside the household, or None for the whole household."""
    con.execute("INSERT OR REPLACE INTO memberships(user_id, tenant_id, person_id, role, created, modules)"
                " VALUES(?,?,?,?,?,?)", (user_id, tenant_id, person_id, role, now(),
                                         ",".join(modules) if modules is not None else None))


def memberships(con, user_id):
    return con.execute("SELECT m.*, t.name tenant_name FROM memberships m JOIN tenants t ON t.id=m.tenant_id"
                       " WHERE m.user_id=? AND t.status='active' ORDER BY m.created", (user_id,)).fetchall()


def tenant_by_inbound_token(con, token):
    if not token or len(token) < 16:
        return None
    return con.execute("SELECT * FROM tenants WHERE inbound_token=? AND status='active'", (token,)).fetchone()


def rotate_inbound_token(con, tenant_id):
    tok = secrets.token_hex(12)
    con.execute("UPDATE tenants SET inbound_token=? WHERE id=?", (tok, tenant_id))
    return tok


# ---------- sessions ----------

def new_session(con, user_id, tenant_id, ip="", user_agent=""):
    tok = secrets.token_urlsafe(32)
    sid = new_id(12)
    exp = (datetime.fromisoformat(now()) + timedelta(days=config.SESSION_DAYS)).isoformat(timespec="seconds")
    con.execute("INSERT INTO sessions(id, token_hash, user_id, tenant_id, created, last_seen, expires, ip, user_agent)"
                " VALUES(?,?,?,?,?,?,?,?,?)", (sid, sha(tok), user_id, tenant_id, now(), now(), exp, ip[:64], user_agent[:200]))
    return tok, sid


def lookup_session(con, tok):
    """The live session for a cookie, joined with its membership, or None."""
    if not tok:
        return None
    return con.execute(
        "SELECT s.id session_id, s.user_id, s.tenant_id, s.last_seen, m.person_id, m.role, u.email"
        " FROM sessions s JOIN memberships m ON m.user_id=s.user_id AND m.tenant_id=s.tenant_id"
        " JOIN users u ON u.id=s.user_id JOIN tenants t ON t.id=s.tenant_id"
        " WHERE s.token_hash=? AND s.revoked=0 AND s.expires>? AND t.status='active'", (sha(tok), now())).fetchone()


def touch_session(con, sid, last_seen):
    """last_seen for the device list, written at most once a minute per session."""
    try:
        if (datetime.fromisoformat(now()) - datetime.fromisoformat(last_seen)).total_seconds() < 60:
            return
    except (TypeError, ValueError):
        pass
    con.execute("UPDATE sessions SET last_seen=? WHERE id=?", (now(), sid))


def list_sessions(con, user_id):
    return [dict(r) for r in con.execute(
        "SELECT id, created, last_seen, ip, user_agent FROM sessions WHERE user_id=? AND revoked=0 AND expires>?"
        " ORDER BY last_seen DESC", (user_id, now()))]


def revoke_session(con, user_id, sid):
    return con.execute("UPDATE sessions SET revoked=1 WHERE id=? AND user_id=?", (sid, user_id)).rowcount


def revoke_others(con, user_id, keep_sid):
    return con.execute("UPDATE sessions SET revoked=1 WHERE user_id=? AND id<>?", (user_id, keep_sid)).rowcount


def revoke_by_token(con, tok):
    con.execute("UPDATE sessions SET revoked=1 WHERE token_hash=?", (sha(tok or ""),))


# ---------- email OTP ----------

OTP_REISSUE_S = 60  # a live code younger than this is kept: re-requesting must not wipe the victim's code


def new_otp(con, email):
    """A fresh code, or None when a live one was issued less than OTP_REISSUE_S ago (it stays valid and was already
    mailed), so anyone typing a victim's address cannot keep invalidating the code they are about to use."""
    live = con.execute("SELECT created FROM otps WHERE email=? AND expires>? ORDER BY created DESC LIMIT 1",
                       (norm_email(email), now())).fetchone()
    if live and (datetime.fromisoformat(now()) - datetime.fromisoformat(live["created"])).total_seconds() < OTP_REISSUE_S:
        return None
    code = f"{secrets.randbelow(10 ** 6):06d}"
    exp = (datetime.fromisoformat(now()) + timedelta(minutes=OTP_TTL_MIN)).isoformat(timespec="seconds")
    con.execute("DELETE FROM otps WHERE email=?", (norm_email(email),))  # one live code per email
    con.execute("INSERT INTO otps(email, code_hash, expires, created) VALUES(?,?,?,?)",
                (norm_email(email), sha(f"{norm_email(email)}:{code}"), exp, now()))
    return code


OTP_ROW_MAX_ATTEMPTS = OTP_MAX_ATTEMPTS * 2  # shared cap per code: many IPs together still get only 10 guesses (R2 2026-12-11)
OTP_EMAIL_FAILS_PER_DAY = 30  # per-email wrong-code ceiling across all IPs and codes: caps a distributed guess at 30/day


def check_otp(con, email, code, ip="") -> bool:
    """Wrong guesses are counted per (email, ip), so one network can lock only itself out, never burn the code for
    the real owner of the inbox. The shared row only carries a high backstop against a distributed guess."""
    email = norm_email(email)
    row = con.execute("SELECT rowid, * FROM otps WHERE email=? AND expires>?", (email, now())).fetchone()
    if not row:
        return False
    key = f"otpfail:{email}:{ip}"
    if count(con, key, OTP_TTL_MIN * 60) >= OTP_MAX_ATTEMPTS:
        return False
    if count(con, f"otpfail:{email}", 86400) >= OTP_EMAIL_FAILS_PER_DAY:
        return False
    if row["attempts"] >= OTP_ROW_MAX_ATTEMPTS:
        con.execute("DELETE FROM otps WHERE rowid=?", (row["rowid"],))
        return False
    if hmac.compare_digest(row["code_hash"], sha(f"{email}:{(code or '').strip()}")):
        con.execute("DELETE FROM otps WHERE rowid=?", (row["rowid"],))
        clear(con, key)
        return True
    record(con, key)
    record(con, f"otpfail:{email}")
    con.execute("UPDATE otps SET attempts=attempts+1 WHERE rowid=?", (row["rowid"],))
    return False


# ---------- invites ----------

def add_invite(con, email, tenant_id, person_id, modules=None, plan=None, household=None):
    """tenant_id '' = an operator invite that creates a new household on `plan` (and `modules`) when accepted.
    Otherwise a flatmate invite into tenant_id, optionally narrowed to `modules` (list)."""
    exp = (datetime.fromisoformat(now()) + timedelta(days=INVITE_DAYS)).isoformat(timespec="seconds")
    con.execute("INSERT OR REPLACE INTO invites(email, tenant_id, person_id, expires, used, created, plan, modules, household)"
                " VALUES(?,?,?,?,0,?,?,?,?)",
                (norm_email(email), tenant_id, person_id, exp, now(), plan,
                 ",".join(modules) if modules is not None else None, household))


def open_invites(con, email):
    return con.execute("SELECT * FROM invites WHERE email=? AND used=0 AND expires>?", (norm_email(email), now())).fetchall()


def accept_invites(con, user_id, email):
    n = 0
    for inv in open_invites(con, email):
        mods = [m for m in inv["modules"].split(",") if m] if inv["modules"] is not None else None
        if inv["tenant_id"] == "":  # operator invite: a new household with this plan/modules
            from . import auth
            local = norm_email(email).split("@")[0]
            auth.create_household(con, email, auth._name(local), inv["household"], plan=inv["plan"], modules=mods)
        else:
            add_membership(con, user_id, inv["tenant_id"], inv["person_id"], "member", modules=mods)
        con.execute("UPDATE invites SET used=1 WHERE email=? AND tenant_id=?", (inv["email"], inv["tenant_id"]))
        n += 1
    return n


# ---------- rate limits ----------

def hit(con, key, window_s, limit, record=True) -> bool:
    """Sliding window: True when `key` is still under `limit` events in the last `window_s` seconds. Records this
    event when allowed (and record=True). Old events are pruned as we go."""
    t = time.time()
    con.execute("DELETE FROM auth_events WHERE at<?", (t - 86400,))
    n = con.execute("SELECT COUNT(*) FROM auth_events WHERE key=? AND at>?", (key, t - window_s)).fetchone()[0]
    if n >= limit:
        return False
    if record:
        con.execute("INSERT INTO auth_events VALUES(?,?)", (key, t))
    return True


def count(con, key, window_s) -> int:
    return con.execute("SELECT COUNT(*) FROM auth_events WHERE key=? AND at>?", (key, time.time() - window_s)).fetchone()[0]


def record(con, key):
    con.execute("INSERT INTO auth_events VALUES(?,?)", (key, time.time()))


def clear(con, key):
    con.execute("DELETE FROM auth_events WHERE key=?", (key,))


# ---------- account and data rights (app/account_api.py) ----------
# Tables (consents, deletion_requests, deletion_log) are created by account_api.ensure_tables(), not by SCHEMA.

def ip_hash(con, ip: str) -> str:
    """Salted hash of a client IP (the salt is a random per-install secret in meta), so consent evidence keeps no raw IPs."""
    r = con.execute("SELECT value FROM meta WHERE key='ip_salt'").fetchone()
    if not r:
        con.execute("INSERT OR IGNORE INTO meta VALUES('ip_salt', ?)", (secrets.token_hex(16),))
        r = con.execute("SELECT value FROM meta WHERE key='ip_salt'").fetchone()
    return sha(f"{r[0]}:{ip or ''}")[:32]


def record_consent(con, email, user_id, policy_version, adult, ip):
    """One row per consent given. Keeps a hash of the email, not the address, so it can outlive the account."""
    con.execute("INSERT INTO consents(id, email_hash, user_id, policy_version, adult, ip_hash, at) VALUES(?,?,?,?,?,?,?)",
                (new_id(16), sha(norm_email(email)), user_id, policy_version, int(bool(adult)), ip_hash(con, ip), now()))


def latest_consent(con, email):
    return con.execute("SELECT * FROM consents WHERE email_hash=? ORDER BY at DESC LIMIT 1",
                       (sha(norm_email(email)),)).fetchone()


def request_deletion(con, user_id, tenant_id, scope, grace_days):
    """Start (or restart) the grace period. scope: 'account' (just this member) or 'household' (owner)."""
    due = (datetime.fromisoformat(now()) + timedelta(days=grace_days)).isoformat(timespec="seconds")
    con.execute("DELETE FROM deletion_requests WHERE user_id=?", (user_id,))
    con.execute("INSERT INTO deletion_requests(user_id, tenant_id, scope, requested, purge_after) VALUES(?,?,?,?,?)",
                (user_id, tenant_id, scope, now(), due))
    return due


def pending_deletion(con, user_id):
    return con.execute("SELECT * FROM deletion_requests WHERE user_id=?", (user_id,)).fetchone()


def cancel_deletion(con, user_id):
    return con.execute("DELETE FROM deletion_requests WHERE user_id=?", (user_id,)).rowcount


def due_deletions(con):
    return con.execute("SELECT * FROM deletion_requests WHERE purge_after<=?", (now(),)).fetchall()


def hard_delete_household(con, tenant_id):
    """Remove every control row of a household and its users who belong to no other household. Returns counts only.
    The tenant database files are removed by the caller (account_api.purge_due). Deletion requests of removed users go too."""
    uids = [r[0] for r in con.execute("SELECT user_id FROM memberships WHERE tenant_id=?", (tenant_id,))]
    con.execute("DELETE FROM sessions WHERE tenant_id=?", (tenant_id,))
    con.execute("DELETE FROM memberships WHERE tenant_id=?", (tenant_id,))
    con.execute("DELETE FROM invites WHERE tenant_id=?", (tenant_id,))
    con.execute("DELETE FROM sms_keys WHERE tenant_id=?", (tenant_id,))
    con.execute("DELETE FROM passkeys WHERE tenant_id=?", (tenant_id,))
    con.execute("DELETE FROM passkey_challenges WHERE tenant_id=?", (tenant_id,))
    con.execute("DELETE FROM tenants WHERE id=?", (tenant_id,))
    con.execute("DELETE FROM deletion_requests WHERE tenant_id=?", (tenant_id,))
    gone = 0
    for uid in uids:
        if not con.execute("SELECT 1 FROM memberships WHERE user_id=?", (uid,)).fetchone():
            hard_delete_user(con, uid)
            gone += 1
    return {"users": gone}


def hard_delete_user(con, user_id):
    em = con.execute("SELECT email FROM users WHERE id=?", (user_id,)).fetchone()
    con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    con.execute("DELETE FROM memberships WHERE user_id=?", (user_id,))
    con.execute("DELETE FROM passkeys WHERE user_id=?", (user_id,))
    con.execute("DELETE FROM passkey_challenges WHERE user_id=?", (user_id,))
    con.execute("DELETE FROM deletion_requests WHERE user_id=?", (user_id,))
    con.execute("DELETE FROM users WHERE id=?", (user_id,))
    if em:
        con.execute("DELETE FROM otps WHERE email=?", (em[0],))
        con.execute("DELETE FROM invites WHERE email=?", (em[0],))


def log_deletion(con, scope, ref, **counts):
    """Proof that a deletion happened: when, what scope, a hash of the id, and counts. No names, emails or content."""
    con.execute("INSERT INTO deletion_log(id, at, scope, ref_hash, detail) VALUES(?,?,?,?,?)",
                (new_id(16), now(), scope, sha(str(ref))[:16], ",".join(f"{k}={v}" for k, v in sorted(counts.items()))))
