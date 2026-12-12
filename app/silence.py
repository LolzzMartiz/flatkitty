"""Source-silence detector. A bank that used to send an alert every day or two and then goes quiet is far more
likely a switched-off alert (registered mobile changed, SMS pack lapsed, relay down) than a week without spending.
Sources: each SMS sender header (SBI UPI texts through the phone relay) and each email sender domain that produced a
booked spend. The usual cadence is learned from the source's own history (median gap between events); a source is
"usually active" when it has >= MIN_EVENTS events in the last HISTORY_DAYS and a median gap <= ACTIVE_GAP_DAYS.
It is reported silent when nothing arrived for longer than max(SILENCE_DAYS, CADENCE_FACTOR x median gap)."""
import json
import re
import statistics
import time
from datetime import datetime, timedelta, timezone

from . import config, tenancy

HISTORY_DAYS = 90
MIN_EVENTS = 6  # distinct days with an event
MIN_SPAN_DAYS = 14  # between the first and the last event
CACHE_SECONDS = 600
BANK_DOMAIN = re.compile(r"(^|[.-])(bank|sbi|sbicard|hdfc|icici|axis|kotak|idfc|pnb|canara|citi|amex|onecard|federal|"
                         r"indusind|rbl|yesbank|bob)", re.I)
_cache = {}
ACTIVE_GAP_DAYS = 3.0
CADENCE_FACTOR = 3.0


def silence_days():
    try:
        return max(1.0, float(config.env("SOURCE_SILENCE_DAYS", "3")))
    except ValueError:
        return 3.0


def _ts(s):
    try:
        d = datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _sms_label(sender):
    s = re.sub(r"^[A-Za-z]{2}-", "", (sender or "").strip())
    s = re.sub(r"-[A-Za-z]$", "", s).upper()
    return f"SMS {s}" if s else None


def _mail_label(sender):
    m = re.search(r"@([\w.-]+)", sender or "")
    # only bank/card alert domains: an order mail (swiggy.in) going quiet is not a switched-off alert
    return f"Email {m.group(1).lower()}" if m and BANK_DOMAIN.search(m.group(1)) else None


def collect(con, now):
    """{label: [datetime, ...]} of events in the history window."""
    since = (now - timedelta(days=HISTORY_DAYS)).isoformat()
    ev = {}
    for r in con.execute("SELECT sender, created_at FROM sms_messages WHERE created_at>=?", (since[:10],)):
        lab, t = _sms_label(r["sender"]), _ts(r["created_at"])
        if lab and t:
            ev.setdefault(lab, []).append(t)
    for r in con.execute("SELECT sender, received_at FROM emails WHERE expense_id IS NOT NULL AND received_at>=?",
                         (since[:10],)):
        lab, t = _mail_label(r["sender"]), _ts(r["received_at"])
        if lab and t:
            ev.setdefault(lab, []).append(t)
    return ev


def analyse(times, now, limit_days=None):
    """Silent-source verdict for one timeline, or None when it is healthy or too thin to judge."""
    limit_days = silence_days() if limit_days is None else limit_days
    ts = sorted(t for t in times if t <= now)
    if len({t.date() for t in ts}) < MIN_EVENTS or (ts[-1] - ts[0]).total_seconds() < MIN_SPAN_DAYS * 86400:
        return None
    gaps = [(b - a).total_seconds() / 86400 for a, b in zip(ts, ts[1:])]
    median = statistics.median(gaps)
    if median > ACTIVE_GAP_DAYS:
        return None  # a monthly or weekly source is not "usually active"
    silent = (now - ts[-1]).total_seconds() / 86400
    if silent <= max(limit_days, CADENCE_FACTOR * median):
        return None
    return {"last_at": ts[-1].isoformat(timespec="minutes"), "silent_days": int(silent),
            "usual_gap_days": round(median, 1), "events": len(ts)}


def _dismissed(con):
    r = con.execute("SELECT value FROM settings WHERE key='silence_dismissed'").fetchone()
    try:
        return json.loads(r[0]) if r and r[0] else {}
    except ValueError:
        return {}


def invalidate():
    _cache.clear()


def _statement_days(con, now):
    since = (now - timedelta(days=HISTORY_DAYS)).isoformat()
    out = []
    for r in con.execute("SELECT occurred_at FROM txns WHERE msg_id LIKE 'stmt:%' AND occurred_at>=?", (since[:10],)):
        t = _ts(r[0])
        if t:
            out.append(t)
    return out


def _compute(con, now, limit_days):
    stmt, dismissed, out = _statement_days(con, now), _dismissed(con), []
    for lab, times in collect(con, now).items():
        if "SBI" in lab.upper():
            times = times + stmt  # an imported SBI statement covers the gap: that is activity too
        v = analyse(times, now, limit_days)
        if v and dismissed.get(lab, "") < v["last_at"]:
            v["source"] = lab
            v["message"] = (f"{lab} usually arrives every {v['usual_gap_days']:g} day(s) but nothing has come for "
                            f"{v['silent_days']} days. Check the bank's alert settings, or upload an account statement "
                            f"(Setup, Import) to fill the gap.")
            out.append(v)
    return sorted(out, key=lambda v: -v["silent_days"])


def silent_sources(con, now=None, limit_days=None):
    """Silent sources, not dismissed. The no-argument form (the sync poll) is cached for CACHE_SECONDS per household."""
    if now is not None or limit_days is not None:
        return _compute(con, now or datetime.now(timezone.utc), limit_days)
    key = tenancy.current() or ""
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    res = _compute(con, datetime.now(timezone.utc), None)
    _cache[key] = (time.monotonic(), res)
    return res


def dismiss(con, source, now=None):
    """Hide a silent source until it sends something new and goes quiet again. False when it is not silent."""
    v = next((x for x in _compute(con, now or datetime.now(timezone.utc), None) if x["source"] == source), None)
    if not v:
        return False
    d = _dismissed(con)
    d[source] = v["last_at"]
    con.execute("INSERT INTO settings(key, value) VALUES('silence_dismissed', ?) ON CONFLICT(key) DO UPDATE SET"
                " value=excluded.value", (json.dumps(d),))
    invalidate()
    return True
