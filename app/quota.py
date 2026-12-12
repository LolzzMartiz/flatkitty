"""Per-tenant inbound quotas, LLM budget, endpoint throttles and retention (Lane Q).

All limits are env-configurable. Counters live in the control DB table `tenant_usage` (created here on first use,
not in db.py), keyed by tenant, UTC day and kind. Over a limit the caller gets HTTP 429 with a message saying which
limit and when it resets. Retention is `purge()`: held/unverified/failed payloads after RETAIN_HELD_DAYS, any other
stored body (queued payloads) after RETAIN_BODY_DAYS.
"""
import time
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException

from . import config, control, ledger, modules, tenancy

MAILS_PER_DAY = int(config.env("QUOTA_MAILS_PER_DAY", "500"))
BYTES_PER_DAY = int(config.env("QUOTA_BYTES_PER_DAY", str(60 * 1024 * 1024)))
MAX_PAYLOAD = int(config.env("QUOTA_MAX_PAYLOAD_BYTES", str(5 * 1024 * 1024)))
LLM_PER_DAY = int(config.env("QUOTA_LLM_PER_DAY", "300"))
SMS_PER_DAY = int(config.env("SMS_PER_DAY", "500"))
RETAIN_HELD_DAYS = int(config.env("RETAIN_HELD_DAYS", "30"))
RETAIN_BODY_DAYS = int(config.env("RETAIN_BODY_DAYS", "90"))
# endpoint -> (calls, window seconds)
THROTTLES = {
    "assistant": (int(config.env("THROTTLE_ASSISTANT_PER_HOUR", "60")), 3600),
    "ai_test": (int(config.env("THROTTLE_AI_TEST_PER_HOUR", "10")), 3600),
    "classify": (int(config.env("THROTTLE_CLASSIFY_PER_HOUR", "6")), 3600),
    "rescan": (int(config.env("THROTTLE_RESCAN_PER_HOUR", "6")), 3600),
    "statement": (int(config.env("THROTTLE_STATEMENT_PER_HOUR", "6")), 3600),
    "member_expense": (int(config.env("THROTTLE_MEMBER_EXPENSE_PER_HOUR", "60")), 3600),  # a flatmate adding/editing, per household
    "passkey": (int(config.env("THROTTLE_PASSKEY_PER_HOUR", "30")), 3600),  # register/remove, per household
}

_SCHEMA = ("CREATE TABLE IF NOT EXISTS tenant_usage(tenant_id TEXT, day TEXT, kind TEXT, n INTEGER DEFAULT 0,"
           " PRIMARY KEY(tenant_id, day, kind))")


def _day():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _reset_msg():
    return "resets at 00:00 UTC"


def _get(c, tid, kind):
    c.execute(_SCHEMA)
    r = c.execute("SELECT n FROM tenant_usage WHERE tenant_id=? AND day=? AND kind=?", (tid, _day(), kind)).fetchone()
    return r[0] if r else 0


def _add(c, tid, kind, n):
    c.execute(_SCHEMA)
    c.execute("INSERT INTO tenant_usage(tenant_id, day, kind, n) VALUES(?,?,?,?)"
              " ON CONFLICT(tenant_id, day, kind) DO UPDATE SET n=n+excluded.n", (tid, _day(), kind, n))
    c.execute("DELETE FROM tenant_usage WHERE day<?", ((datetime.now(timezone.utc) - timedelta(days=40)).strftime("%Y-%m-%d"),))


def limits(c, tid):
    """Effective daily caps for a household: its plan's, else the server defaults above."""
    return {"mails": modules.limit(c, tid, "mails", MAILS_PER_DAY), "bytes": modules.limit(c, tid, "bytes", BYTES_PER_DAY),
            "llm": modules.limit(c, tid, "llm", LLM_PER_DAY), "sms": modules.limit(c, tid, "sms", SMS_PER_DAY)}


def usage(tid):
    with control.tx() as c:
        return {"mails": _get(c, tid, "mails"), "bytes": _get(c, tid, "bytes"), "llm": _get(c, tid, "llm"),
                "limits": limits(c, tid)}


def charge_inbound(c, tid, nbytes):
    """Raise 429/413 when this message would exceed the tenant's daily mail count, daily bytes or payload size;
    otherwise count it. `c` is an open control.tx() connection."""
    if nbytes > MAX_PAYLOAD:
        raise HTTPException(413, f"message is {nbytes} bytes; the limit per message is {MAX_PAYLOAD} bytes")
    lim = limits(c, tid)
    mails_cap, bytes_cap = lim["mails"], lim["bytes"]
    if _get(c, tid, "mails") >= mails_cap:
        raise HTTPException(429, f"daily limit of {mails_cap} forwarded mails reached for this household; {_reset_msg()}")
    if _get(c, tid, "bytes") + nbytes > bytes_cap:
        raise HTTPException(429, f"daily limit of {bytes_cap // (1024 * 1024)} MB of forwarded mail reached for this"
                                 f" household; {_reset_msg()}")
    _add(c, tid, "mails", 1)
    _add(c, tid, "bytes", nbytes)


def llm_budget_left(tid) -> bool:
    with control.tx() as c:
        return _get(c, tid, "llm") < limits(c, tid)["llm"]


def charge_llm(tid, n=1, strict=False) -> bool:
    """Count n model calls. Returns False (and counts nothing) when the day's budget is spent; strict=True raises 429."""
    with control.tx() as c:
        llm_cap = limits(c, tid)["llm"]
        if _get(c, tid, "llm") >= llm_cap:
            if strict:
                raise HTTPException(429, f"daily AI budget of {llm_cap} calls used up for this household; {_reset_msg()}")
            return False
        _add(c, tid, "llm", n)
        return True


def throttle(name, owner_dep, llm=False):
    """FastAPI dependency factory: per-tenant sliding window for an expensive endpoint; llm=True also draws on the
    daily AI budget."""
    def dep(_=Depends(owner_dep)):
        limit, window = THROTTLES[name]
        tid = tenancy.current()
        if tid and config.MODE != "single":
            with control.tx() as c:
                if not control.hit(c, f"throttle:{name}:{tid}", window, limit):
                    raise HTTPException(429, f"too many {name.replace('_', ' ')} requests: at most {limit} per"
                                             f" {window // 60} minutes for this household. Try again later.")
            if llm:
                charge_llm(tid, strict=True)
        return _

    return dep


def hit_named(con, name, key):
    """Throttle for callers with no household yet (passkey sign-in): `key` is e.g. the client IP. 429 over the limit."""
    limit, window = THROTTLES[name]
    if not control.hit(con, f"throttle:{name}:{key}", window, limit):
        raise HTTPException(429, f"too many {name} requests: at most {limit} per {window // 60} minutes. Try again later.")


def purge(con):
    """Delete held/unverified/failed payloads older than RETAIN_HELD_DAYS and any other stored body older than
    RETAIN_BODY_DAYS (tenant DB connection). Returns rows deleted."""
    def cut(days):
        return (datetime.now(ledger.APP_TZ) - timedelta(days=days)).isoformat(timespec="seconds")
    n = con.execute("DELETE FROM inbound_queue WHERE status IN ('unverified','failed') AND received_at<?",
                    (cut(RETAIN_HELD_DAYS),)).rowcount
    n += con.execute("DELETE FROM inbound_queue WHERE received_at<?", (cut(RETAIN_BODY_DAYS),)).rowcount
    return n


def purge_due(con, tid):
    """Run purge at most once a day per tenant (called from the inbound path; no scheduler needed)."""
    with control.tx() as c:
        due = control.hit(c, f"purge:{tid}", 86400, 1)
    return purge(con) if due else 0
