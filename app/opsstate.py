"""Ops bookkeeping in control.sqlite (own tables, created here so the tenant/control schemas stay untouched):
schema_versions (per tenant: the version its DB was last migrated to), heartbeats (worker liveness),
alert_state (cooldown so one problem sends one alert per ALERT_COOLDOWN_S)."""
import sqlite3
import time

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_versions(
    tenant_id TEXT PRIMARY KEY, version INT NOT NULL, migrated_at REAL, status TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS heartbeats(name TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS alert_state(key TEXT PRIMARY KEY, last_sent REAL NOT NULL);
"""


def connect():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.CONTROL_DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def _run(fn):
    con = connect()
    try:
        out = fn(con)
        con.commit()
        return out
    finally:
        con.close()


def get_version(tid):
    r = _run(lambda c: c.execute("SELECT version, status FROM schema_versions WHERE tenant_id=?", (tid,)).fetchone())
    return (r["version"], r["status"]) if r else (0, None)


def set_version(tid, version, status, detail=""):
    _run(lambda c: c.execute(
        "INSERT INTO schema_versions VALUES(?,?,?,?,?) ON CONFLICT(tenant_id) DO UPDATE SET "
        "version=excluded.version, migrated_at=excluded.migrated_at, status=excluded.status, detail=excluded.detail",
        (tid, version, time.time(), status, detail[:300])))


def degraded_ids():
    rows = _run(lambda c: c.execute("SELECT tenant_id FROM schema_versions WHERE status='degraded'").fetchall())
    return {r[0] for r in rows}


def beat(name="worker"):
    _run(lambda c: c.execute("INSERT INTO heartbeats VALUES(?,?) ON CONFLICT(name) DO UPDATE SET at=excluded.at",
                             (name, time.time())))


def heartbeat_age(name="worker"):
    r = _run(lambda c: c.execute("SELECT at FROM heartbeats WHERE name=?", (name,)).fetchone())
    return None if r is None else time.time() - r["at"]


def should_alert(key, cooldown_s):
    """True (and records it) when `key` has not alerted within cooldown_s."""
    def f(c):
        r = c.execute("SELECT last_sent FROM alert_state WHERE key=?", (key,)).fetchone()
        if r and time.time() - r[0] < cooldown_s:
            return False
        c.execute("INSERT INTO alert_state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET last_sent=excluded.last_sent",
                  (key, time.time()))
        return True
    return _run(f)
