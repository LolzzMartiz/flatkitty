"""Modules, plans and entitlements: which parts of the product a household (and a member) may use, and how much.

FlatSplit is not one product for everyone. Someone may be invited to use only Nebula (the personal money map), with
low limits. The registry below is the single place that says which API paths and UI tabs belong to which module;
`gate` is the one FastAPI dependency (installed app-wide in server.py) that enforces it: a disabled module answers
403 with a message, never per-route copies. Daily limits are enforced in app/quota.py through `limit()` (429).

Core (always on, no module): login/account/export, household + people management, setup, Gmail sync/import,
inbound mail, held mail. Those feed every module, so a plan can't switch them off; it can only cap their volume.

Storage: control DB columns tenants.plan / tenants.modules / tenants.limits and memberships.modules, created by
`migrate(con)` (idempotent; every pre-existing household becomes plan 'full' = all modules, env-default limits,
exactly as before).
"""
import json
import re

from fastapi import HTTPException, Request

from . import config, control, tenancy

# id -> label, API path prefixes (regexes on the request path), UI tabs hidden when the module is off.
REGISTRY = {
    "flatsplit": {"label": "FlatSplit (shared flat ledger)",
                  "paths": [r"/api/summary", r"/api/world", r"/api/my\b", r"/api/expenses", r"/api/parts/",
                            r"/api/people/guest", r"/api/people/\d+/", r"/api/settle-up", r"/api/payments",
                            r"/api/audit", r"/api/changes"],
                  "tabs": ["overview", "inbox", "expenses", "people", "audit"]},
    "nebula": {"label": "Nebula (personal money map)", "paths": [r"/api/money/"], "tabs": ["nebula"]},
    "recurring": {"label": "Recurring bills and subscriptions", "paths": [r"/api/recurring", r"/api/lifecycle/"],
                  "tabs": ["recurring"]},
    "sms": {"label": "SMS forwarding", "paths": [r"/api/household/sms"], "tabs": []},
    "assistant": {"label": "AI assistant (chat)", "paths": [r"/api/assistant\b"], "tabs": []},
}
ALL = tuple(REGISTRY)
_COMPILED = [(m, re.compile("|".join(f"(?:{p})" for p in spec["paths"]))) for m, spec in REGISTRY.items()]
# /api/sms/ingest/<token> carries no session: sms.py checks the module itself after resolving the token.

MB = 1024 * 1024
# limit keys: mails/day, sms/day, llm calls/day, bytes of forwarded mail/day. Missing key = server default (quota.py).
PLANS = {
    "full": {"label": "Full", "modules": list(ALL), "limits": {}},
    "nebula-only": {"label": "Nebula only", "modules": ["nebula"],
                    "limits": {"mails": 50, "sms": 50, "llm": 30, "bytes": 5 * MB}},
}
LIMIT_KEYS = ("mails", "sms", "llm", "bytes")
DEFAULT_PLAN = "full"


def module_for_path(path):
    for m, rx in _COMPILED:
        if rx.match(path):
            return m
    return None


def clean_modules(mods):
    """Validate a list of module ids; unknown ids are a 400. Returns a de-duplicated list in registry order."""
    bad = [m for m in (mods or []) if m not in REGISTRY]
    if bad:
        raise HTTPException(400, f"unknown module: {', '.join(map(str, bad))}. Known: {', '.join(ALL)}")
    return [m for m in ALL if m in (mods or [])]


def _csv(s):
    return None if s is None else [m for m in s.split(",") if m in REGISTRY]


def migrate(con):
    """Add the entitlement columns to an existing control DB. Existing rows get plan 'full' (= unchanged behaviour)."""
    def add(table, col, typ):
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if col not in have:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    add("tenants", "plan", f"TEXT DEFAULT '{DEFAULT_PLAN}'")
    add("tenants", "modules", "TEXT")      # csv override of the plan's modules (NULL = the plan's)
    add("tenants", "limits", "TEXT")       # json override of the plan's limits
    add("memberships", "modules", "TEXT")  # csv: narrows this member within the household (NULL = whole household)
    add("invites", "plan", "TEXT")
    add("invites", "modules", "TEXT")
    add("invites", "household", "TEXT")    # name for a household an invite creates (tenant_id '')
    con.execute(f"UPDATE tenants SET plan='{DEFAULT_PLAN}' WHERE plan IS NULL")


def tenant_entitlements(c, tid):
    """{'plan', 'modules': [...], 'limits': {...}} for a household. Unknown plan names fall back to full."""
    r = c.execute("SELECT plan, modules, limits FROM tenants WHERE id=?", (tid,)).fetchone()
    if not r:
        return {"plan": DEFAULT_PLAN, "modules": list(ALL), "limits": {}}
    preset = PLANS.get(r["plan"] or DEFAULT_PLAN, PLANS[DEFAULT_PLAN])
    mods = _csv(r["modules"])
    limits = dict(preset["limits"])
    try:
        limits.update({k: int(v) for k, v in json.loads(r["limits"] or "{}").items() if k in LIMIT_KEYS})
    except (ValueError, TypeError, AttributeError):
        pass
    return {"plan": r["plan"] or DEFAULT_PLAN, "modules": mods if mods is not None else list(preset["modules"]),
            "limits": limits}


def enabled_modules(c, tid, user_id=None):
    """Modules this member may use: the household's, narrowed by the membership's own list (never widened)."""
    mods = set(tenant_entitlements(c, tid)["modules"])
    if user_id:
        m = c.execute("SELECT modules FROM memberships WHERE user_id=? AND tenant_id=?", (user_id, tid)).fetchone()
        narrow = _csv(m["modules"]) if m else None
        if narrow is not None:
            mods &= set(narrow)
    return [m for m in ALL if m in mods]


def limit(c, tid, kind, default):
    """The household's cap for `kind` (mails, sms, llm, bytes) or the server default."""
    if not tid:
        return default
    return tenant_entitlements(c, tid)["limits"].get(kind, default)


def set_tenant_plan(c, tid, plan, modules=None, limits=None):
    if plan not in PLANS:
        raise HTTPException(400, f"unknown plan: {plan}. Known: {', '.join(PLANS)}")
    mods = clean_modules(modules) if modules is not None else None
    lim = None
    if limits is not None:
        bad = [k for k in limits if k not in LIMIT_KEYS]
        if bad or any(not isinstance(v, int) or v < 0 for v in limits.values()):
            raise HTTPException(400, f"limits must be non-negative integers for: {', '.join(LIMIT_KEYS)}")
        lim = json.dumps(limits)
    c.execute("UPDATE tenants SET plan=?, modules=?, limits=? WHERE id=?",
              (plan, ",".join(mods) if mods is not None else None, lim, tid))


def membership_modules(requested, tenant_mods):
    """Modules to store on an invite/membership. None = the whole household. Asking for something the household
    doesn't have is an error (an owner can't grant more than they hold)."""
    if requested is None:
        return None
    req = clean_modules(requested)
    extra = [m for m in req if m not in tenant_mods]
    if extra:
        raise HTTPException(403, f"This household doesn't include: {', '.join(extra)}, so it can't invite anyone to it.")
    return req


def require(c, tid, module, user_id=None):
    if module not in enabled_modules(c, tid, user_id):
        raise HTTPException(403, _msg(c, tid, module))


def _msg(c, tid, module):
    plan = tenant_entitlements(c, tid)["plan"]
    return (f"The {REGISTRY[module]['label']} module isn't included in this household's plan ({plan}). "
            "Ask the operator to enable it.")


def gate(request: Request):
    """App-wide dependency: 403 when the request's path belongs to a module the signed-in member doesn't have."""
    if config.MODE == "single":
        return
    module = module_for_path(request.url.path)
    tid = tenancy.current()
    if not module or not tid:
        return  # core path, or no session (the route answers 401 itself)
    a = getattr(request.state, "auth", None) or {}
    with control.tx() as c:
        require(c, tid, module, a.get("user_id"))


def for_me(request: Request):
    """What /api/me and /api/bootstrap tell the UI: enabled modules, plan, and the tabs to hide."""
    tid = tenancy.current()
    if config.MODE == "single" or not tid:
        return {"modules": list(ALL), "plan": DEFAULT_PLAN}
    a = getattr(request.state, "auth", None) or {}
    with control.tx() as c:
        return {"modules": enabled_modules(c, tid, a.get("user_id")), "plan": tenant_entitlements(c, tid)["plan"]}
