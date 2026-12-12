"""Liveness and readiness.
  /healthz  liveness: the process answers (no DB). Used by the web container healthcheck.
  /readyz   readiness: control DB, worker heartbeat, oldest queued mail, last backup, disk free. 503 when not ready.
  python -m app.health --worker   exit 0 when the worker heartbeat is fresh (worker container healthcheck)
Thresholds by env: HEALTH_WORKER_MAX_S (180), HEALTH_QUEUE_MAX_S (3600), HEALTH_BACKUP_MAX_S (129600 = 36 h),
HEALTH_DISK_MAX_PCT (85). The backup check applies once the backups folder exists (or HEALTH_REQUIRE_BACKUP is set)."""
import hmac
import ipaddress
import shutil
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from . import config, opsstate, tenancy

router = APIRouter()


def _f(name, default):
    return float(config.env(name, str(default)))


def check_db():
    try:
        con = opsstate.connect()
        try:
            con.execute("SELECT count(*) FROM sqlite_master").fetchone()
        finally:
            con.close()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": type(e).__name__}


def check_worker():
    try:
        age = opsstate.heartbeat_age("worker")
    except Exception:
        age = None
    mx = _f("HEALTH_WORKER_MAX_S", 180)
    return {"ok": age is not None and age <= mx, "age_s": None if age is None else int(age), "max_s": int(mx)}


def oldest_queued_age(now=None):
    now = now or time.time()
    oldest = None
    for tid in tenancy.all_tenant_ids():
        p = tenancy.tenant_db(tid)
        try:
            con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
            try:
                r = con.execute("SELECT min(received_at) FROM inbound_queue WHERE status='queued'").fetchone()
            finally:
                con.close()
            if r and r[0]:
                t = datetime.fromisoformat(r[0]).timestamp()
                oldest = t if oldest is None else min(oldest, t)
        except Exception:
            continue  # a broken tenant file is reported by migration, not by the queue check
    return None if oldest is None else max(0, now - oldest)


def check_queue():
    age = oldest_queued_age()
    mx = _f("HEALTH_QUEUE_MAX_S", 3600)
    return {"ok": age is None or age <= mx, "stuck": age is not None and age > mx,
            "oldest_age_s": None if age is None else int(age), "max_s": int(mx)}


def check_backup():
    d = Path(config.env("BACKUP_DIR", config.DATA_DIR / "backups"))
    if not d.exists() and not config.env("HEALTH_REQUIRE_BACKUP", ""):
        return {"ok": True, "configured": False, "stale": False}
    files = list(d.glob("flatsplit-*.tar.gz.enc")) if d.exists() else []
    mx = _f("HEALTH_BACKUP_MAX_S", 129600)
    if not files:
        return {"ok": False, "configured": True, "stale": True, "age_s": None, "max_s": int(mx)}
    age = time.time() - max(f.stat().st_mtime for f in files)
    return {"ok": age <= mx, "configured": True, "stale": age > mx, "age_s": int(age), "max_s": int(mx)}


def check_disk():
    try:
        p = config.DATA_DIR if config.DATA_DIR.exists() else config.DATA_DIR.parent
        du = shutil.disk_usage(p)
    except OSError as e:
        return {"ok": False, "error": type(e).__name__}
    pct = round(du.used * 100 / du.total, 1)
    lim = _f("HEALTH_DISK_MAX_PCT", 85)
    return {"ok": pct <= lim, "over_limit": pct > lim, "used_pct": pct, "free_gb": round(du.free / 2**30, 1)}


def checks():
    c = {"db": check_db(), "worker": check_worker(), "queue": check_queue(), "backup": check_backup(),
         "disk": check_disk()}
    return {"ready": all(v["ok"] for v in c.values()), "checks": c}


@router.get("/healthz")
def healthz():
    return HTMLResponse("ok")


_cache = {"at": 0.0, "r": None}


def cached_checks(ttl=10.0):
    """Full check result, recomputed at most every ttl seconds (the probe opens control and tenant state)."""
    now = time.monotonic()
    if _cache["r"] is None or now - _cache["at"] >= ttl:
        _cache["r"] = checks()
        _cache["at"] = now
    return _cache["r"]


def _privileged(request: Request):
    """Details only for a valid X-Health-Token, or a direct loopback/docker-internal caller (no forward headers)."""
    tok = config.env("HEALTH_TOKEN", "")
    given = request.headers.get("x-health-token", "")
    if tok and given and hmac.compare_digest(tok.encode(), given.encode()):
        return True
    if any(h in request.headers for h in ("x-forwarded-for", "x-real-ip", "forwarded", "cf-connecting-ip")):
        return False
    try:
        ip = ipaddress.ip_address(request.client.host if request.client else "")
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


@router.get("/readyz")
def readyz(request: Request):
    r = cached_checks()
    code = 200 if r["ready"] else 503
    if not _privileged(request):
        return JSONResponse({"ready": r["ready"]}, status_code=code)
    return JSONResponse(r, status_code=code)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--worker" in argv:
        return 0 if check_worker()["ok"] else 1
    r = checks()
    print(r)
    return 0 if r["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
