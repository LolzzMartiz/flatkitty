"""Startup migration with per-tenant isolation. One broken tenant DB is marked degraded and skipped; every
other household still starts. Before a tenant is migrated to a newer SCHEMA_VERSION a copy of its file is kept in
DATA_DIR/premigrate/. The version lives in control.sqlite (app/opsstate.py), not in the tenant DB.

Bump SCHEMA_VERSION when db.apply_schema / data fixes change in a way that needs a pre-migration snapshot."""
import logging
import os
import shutil
import sqlite3
import time

from . import config, control, db, opsstate, tenancy

log = logging.getLogger("flatsplit.migrate")
SCHEMA_VERSION = 2
KEEP_SNAPSHOTS = 2


def snapshot_dir():
    return config.DATA_DIR / "premigrate"


def _snapshot(tid):
    src = tenancy.tenant_db(tid)
    if not src.exists():
        return None
    d = snapshot_dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    d.chmod(0o700)
    dst = d / f"{tid}-{time.strftime('%Y%m%dT%H%M%S')}.db"
    old_umask = os.umask(0o077)  # the file is created 0600, never briefly world-readable
    try:  # consistent copy even for a WAL database; falls back to a raw file copy when the file is unreadable
        s = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
        t = sqlite3.connect(dst)
        try:
            s.backup(t)
        finally:
            s.close()
            t.close()
    except sqlite3.Error:
        dst.unlink(missing_ok=True)
        shutil.copy2(src, dst)
    finally:
        os.umask(old_umask)
    dst.chmod(0o600)
    for old in sorted(d.glob(f"{tid}-*.db"))[:-KEEP_SNAPSHOTS]:
        old.unlink(missing_ok=True)
    return dst


def _set_status(tid, status):
    try:
        with control.tx() as c:
            c.execute("UPDATE tenants SET status=? WHERE id=?", (status, tid))
    except Exception as e:
        log.warning("cannot set tenant %s status: %s", tid, e)


def migrate_tenant(tid):
    """Returns True when the tenant is healthy. Never raises."""
    try:
        have, _ = opsstate.get_version(tid)
        if have < SCHEMA_VERSION:
            _snapshot(tid)
        with tenancy.use(tid):
            db.init()
        opsstate.set_version(tid, SCHEMA_VERSION, "ok")
        _set_status(tid, "active")
        return True
    except Exception as e:
        log.error("tenant %s degraded, skipped: %s: %s", tid, type(e).__name__, e)
        try:
            have, _ = opsstate.get_version(tid)
            opsstate.set_version(tid, have, "degraded", f"{type(e).__name__}: {e}")
        except Exception:
            pass
        _set_status(tid, "degraded")
        try:
            from . import alerts
            alerts.send(f"tenant-degraded:{tid}", f"FlatSplit: tenant {tid} failed to migrate and is degraded ({type(e).__name__})")
        except Exception:
            pass
        return False


def migrate_all():
    """control.init() then each tenant in isolation. Returns (ok_ids, degraded_ids)."""
    control.init()
    ok, bad = [], []
    for tid in tenancy.all_tenant_ids():
        (ok if migrate_tenant(tid) else bad).append(tid)
    return ok, bad


def active_tenant_ids():
    """Tenant ids the worker may touch: everything not marked degraded."""
    try:
        skip = opsstate.degraded_ids()
    except Exception:
        skip = set()
    return [t for t in tenancy.all_tenant_ids() if t not in skip]
