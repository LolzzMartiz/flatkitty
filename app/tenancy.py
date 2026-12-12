"""Which household (tenant) the current request or job works on.

Every tenant has its own SQLite file, DATA_DIR/tenants/<id>.db, so one tenant's query can never read another's
rows (F01). The tenant is held in a context variable: the web middleware sets it from the session, the worker sets
it per job, and config.DB_PATH / LOCK_PATH / TOKEN_DIR follow it (see config.__getattr__).
"""
import contextvars
import re
from contextlib import contextmanager
from pathlib import Path

from . import config

_current: contextvars.ContextVar = contextvars.ContextVar("flatsplit_tenant", default=None)
TENANT_ID = re.compile(r"^[a-z0-9]{8,40}$")


class NoTenant(RuntimeError):
    """Raised when tenant data is touched outside a tenant (a bug: it must never fall back to a shared file)."""


def valid_id(tid) -> bool:
    return bool(tid) and bool(TENANT_ID.fullmatch(str(tid)))


def current():
    return _current.get()


def set_current(tid):
    """Set for the rest of this context (used by the web middleware). Returns a token for reset()."""
    if tid is not None and not valid_id(tid):
        raise ValueError("bad tenant id")
    return _current.set(tid)


def reset(token):
    _current.reset(token)


@contextmanager
def use(tid):
    tok = set_current(tid)
    try:
        yield
    finally:
        _current.reset(tok)


def tenant_db(tid) -> Path:
    if not valid_id(tid):
        raise ValueError("bad tenant id")
    return config.TENANTS_DIR / f"{tid}.db"


def _deleted_marker(tid) -> Path:
    return config.TENANTS_DIR / f"{tid}.deleted"


def mark_deleted(tid):
    """Tombstone for a hard-deleted household (the id only, no data): db.connect refuses it afterwards."""
    config.TENANTS_DIR.mkdir(parents=True, exist_ok=True)
    _deleted_marker(tid).touch()


def is_deleted(tid) -> bool:
    return valid_id(tid) and _deleted_marker(tid).exists()


def path_for(name):
    tid = _current.get()
    if tid is None:
        if config.MODE != "single":
            raise NoTenant(f"{name} used outside a tenant")
        base = {"DB_PATH": config.DATA_DIR / "flatsplit.sqlite", "LOCK_PATH": config.DATA_DIR / "sync.lock",
                "TOKEN_DIR": config.SECRETS_DIR / "tokens"}
        return base[name]
    if name == "DB_PATH":
        return tenant_db(tid)
    if name == "LOCK_PATH":
        return config.TENANTS_DIR / f"{tid}.lock"
    return config.TENANTS_DIR / f"{tid}-tokens"


def all_tenant_ids():
    if not config.TENANTS_DIR.exists():
        return []
    return sorted(p.stem for p in config.TENANTS_DIR.glob("*.db") if valid_id(p.stem))
