"""FlatSplit web server: dashboard API + static app. Run: python -m app.server"""
import contextvars
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sys
import threading
from datetime import date, datetime, timedelta

import uvicorn
from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import (account_api, ai, assistant, audit, auth, passkey, brain, config, control, db, extract, gmail_client, host, inbound, ledger, logs, money,
               lifecycle_api, people_api, questions_api, recurring_api, settle_api, sms, statement, silence, sync, tenancy)
from . import held_mail, modules, plans_api, quota

app = FastAPI(title="FlatSplit", docs_url=None, redoc_url=None, openapi_url=None, dependencies=[Depends(modules.gate)])
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")
SESSION_DAYS = 60  # legacy single-file mode only; SaaS sessions use config.SESSION_DAYS
SAAS = config.MODE != "single"
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
_sync_threads = {}  # tenant id (None in single-user mode) -> the sync child started from the web for that household


def _sync_proc():
    return _sync_threads.get(tenancy.current())


def _sync_running():
    p = _sync_proc()
    return bool(p and p.is_alive())


def _start_sync(**kwargs):
    p = _SyncProc(target=sync.run, kwargs=kwargs, daemon=True)
    p.start()
    _sync_threads[tenancy.current()] = p


class _SyncProc:
    """Runs sync.run in a child process, with the same start()/is_alive() as the Thread it replaces. PaddleOCR
    (~1.5 GB) and the Gmail batch then leave memory when the child exits instead of staying in the web server."""

    def __init__(self, target=None, kwargs=None, daemon=True):
        self.kwargs, self.p = dict(kwargs or {}), None

    def start(self):
        import json
        import subprocess
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        args = [sys.executable, "-m", "app.sync", "--json", json.dumps(self.kwargs)]
        if tenancy.current():  # the child works on this request's household only
            args += ["--tenant", tenancy.current()]
        self.p = subprocess.Popen(args, cwd=root)

    def is_alive(self):
        return self.p is not None and self.p.poll() is None


@app.middleware("http")
async def tenant_session(request: Request, call_next):
    """SaaS: resolve the session cookie against the control DB and bind this request to that household's database
    (app/tenancy.py). Requests without a valid session run with no tenant, and any tenant data access raises."""
    request.state.auth = None
    token = None
    if SAAS:
        a = auth.resolve_session(request)
        if a:
            request.state.auth = a
            token = tenancy.set_current(a["tenant_id"])
    try:
        return await call_next(request)
    finally:
        if token is not None:
            tenancy.reset(token)


@app.middleware("http")
async def revalidate_static(request: Request, call_next):
    """Browsers otherwise keep app.js/app.css for hours by heuristic, so a redesign shows in one browser and
    not another. no-cache still uses the ETag, so an unchanged file costs a 304."""
    resp = await call_next(request)
    if request.url.path.startswith("/static/") and not request.url.path.startswith("/static/fonts/"):
        resp.headers["Cache-Control"] = "no-cache"
    # Not framed by other sites, no MIME sniffing, no full URLs leaked in Referer.
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    if config.PUBLIC:
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return resp


# ---------- auth ----------

def hash_pin(pin: str) -> str:
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 300_000).hex()
    return f"{salt}${h}"


def check_pin(pin: str, stored: str) -> bool:
    salt, h = stored.split("$")
    return hmac.compare_digest(hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 300_000).hex(), h)


def is_local(request: Request) -> bool:
    """The request comes from this machine itself. Behind a tunnel or reverse proxy every visitor would look local, so
    with FLATSPLIT_PUBLIC=1 nothing is (set the first PIN with: python -m app.server --reset-owner-pin)."""
    if config.PUBLIC:
        return False
    return bool(request.client) and request.client.host in LOCAL_HOSTS


def _tok_hash(tok: str) -> str:
    """Sessions are stored as a hash of the cookie, so a copy of the database isn't a working login."""
    return hashlib.sha256(tok.encode()).hexdigest()


def current(request: Request):
    if SAAS:
        a = getattr(request.state, "auth", None)
        if not a:
            raise HTTPException(401, "login required")
        with db.tx() as con:
            row = con.execute("SELECT * FROM people WHERE id=? AND active=1", (a["person_id"],)).fetchone()
        if not row:
            raise HTTPException(401, "session expired")
        return dict(row)
    tok = request.cookies.get("fs_session")
    if not tok:
        raise HTTPException(401, "login required")
    with db.tx() as con:
        row = con.execute("SELECT p.* FROM sessions s JOIN people p ON p.id=s.person_id WHERE s.token=? AND s.expires>?"
                          " AND p.active=1", (_tok_hash(tok), ledger.now())).fetchone()
    if not row:
        raise HTTPException(401, "session expired")
    return dict(row)


def owner(me=Depends(current)):
    if not me["is_owner"]:
        raise HTTPException(403, "only the flat's owner can do this")
    return me


def _operator_gate(request: Request):
    """Server-wide secrets and models are shared by every household. In SaaS mode a household owner is not the
    server's operator, so these endpoints don't exist unless the operator sets OPERATOR_ADMIN=1 AND the signed-in
    user's email equals OPERATOR_EMAIL."""
    if not SAAS:
        return
    a = getattr(request.state, "auth", None)
    em = ((a or {}).get("email") or "").strip().lower()
    if not config.OPERATOR_ADMIN or not config.OPERATOR_EMAIL or em != config.OPERATOR_EMAIL:
        raise HTTPException(404, "Not Found")


def operator(_gate=Depends(_operator_gate), me=Depends(owner)):
    return me


class Login(BaseModel):
    person_id: int
    pin: str


@app.get("/api/bootstrap")
def bootstrap(request: Request):
    if SAAS:  # no names before login (F04)
        with control.tx() as c:
            setup = not control.users_exist(c)
        out = {"saas": True, "people": [], "needs_owner_pin": False, "setup_required": setup,
               "signup_open": config.FEATURE_SIGNUP and not setup, "gmail": config.FEATURE_GMAIL,
               "passkey": config.FEATURE_PASSKEY}
        if getattr(request.state, "auth", None):
            with db.tx() as con:
                ppl = ledger.people(con)
            out["people"] = [{"id": p["id"], "name": p["name"], "color": p["color"], "guest": p["guest"],
                              "is_owner": bool(p["is_owner"])} for p in ppl]
            out["owner_id"] = next((p["id"] for p in ppl if p["is_owner"]), None)
            out.update(modules.for_me(request))
        return out
    with db.tx() as con:
        ppl = ledger.people(con)
    own = next(p for p in ppl if p["is_owner"])
    needs = not own["has_pin"]
    # Public (no login): names for the login picker. Who has a PIN isn't needed; is_local only for first-run setup.
    out = {"people": [{"id": p["id"], "name": p["name"], "color": p["color"], "guest": p["guest"],
                       "is_owner": bool(p["is_owner"])} for p in ppl],
           "needs_owner_pin": needs, "owner_id": own["id"]}
    if needs:
        out["is_local"] = is_local(request)
    return out


class OwnerPin(BaseModel):
    pin: str


@app.post("/api/setup/first-pin")
def first_pin(body: OwnerPin, request: Request, response: Response):
    """First run only, and only from this machine itself, so nobody on the WiFi can claim the owner account."""
    if SAAS:
        raise HTTPException(404, "Not used in SaaS mode: first-run setup uses the setup token")
    if not is_local(request):
        raise HTTPException(403, "Set the first PIN on the server itself (http://localhost:8787).")
    _validate_pin(body.pin)
    with db.tx() as con:
        own = con.execute("SELECT * FROM people WHERE is_owner=1").fetchone()
        if own["pin_hash"]:
            raise HTTPException(409, "PIN already set")
        con.execute("UPDATE people SET pin_hash=? WHERE id=?", (hash_pin(body.pin), own["id"]))
        _new_session(con, own["id"], response)
    return {"ok": True}


def _validate_pin(pin):
    if not (pin.isdigit() and 4 <= len(pin) <= 8):
        raise HTTPException(400, "PIN must be 4-8 digits")


def _new_session(con, person_id, response):
    tok = secrets.token_urlsafe(32)
    exp = (datetime.now().astimezone() + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")
    con.execute("INSERT INTO sessions VALUES(?,?,?,?)", (_tok_hash(tok), person_id, ledger.now(), exp))
    response.set_cookie("fs_session", tok, max_age=SESSION_DAYS * 86400, httponly=True, samesite="strict",
                        secure=config.PUBLIC)  # Secure only behind HTTPS: some browsers drop it on http://localhost


WRONG_PIN = "Wrong PIN, or no PIN set for this person yet."


@app.post("/api/login")
def login(body: Login, response: Response):
    if SAAS:
        raise HTTPException(404, "PIN login is not used in SaaS mode: use /api/auth/login")
    # The failure is recorded in its own committed transaction before answering: raising inside db.tx() would roll
    # the record back, and then the 5-tries lockout never triggered (a 4-digit PIN fell in about two minutes).
    bad = locked = False
    with db.tx() as con:
        con.execute("DELETE FROM sessions WHERE expires<=?", (ledger.now(),))
        p = con.execute("SELECT * FROM people WHERE id=? AND active=1", (body.person_id,)).fetchone()
        if not p or not p["pin_hash"]:
            bad = True  # same answer as a wrong PIN: don't tell which accounts can be tried
        else:
            since = (datetime.now().astimezone() - timedelta(minutes=10)).isoformat(timespec="seconds")
            fails = con.execute("SELECT COUNT(*) FROM login_failures WHERE person_id=? AND at>?", (p["id"], since)).fetchone()[0]
            if fails >= 5:
                locked = True
            elif not check_pin(body.pin, p["pin_hash"]):
                con.execute("INSERT INTO login_failures VALUES(?,?)", (p["id"], ledger.now()))
                bad = True
            else:
                con.execute("DELETE FROM login_failures WHERE person_id=?", (p["id"],))
                _new_session(con, p["id"], response)
    if locked:
        raise HTTPException(429, "Too many wrong PINs. Try again in 10 minutes.")
    if bad:
        raise HTTPException(401, WRONG_PIN)
    return {"ok": True}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    if SAAS:
        with control.tx() as c:
            control.revoke_by_token(c, request.cookies.get("fs_session", ""))
        response.delete_cookie("fs_session", path="/")
        return {"ok": True}
    with db.tx() as con:
        con.execute("DELETE FROM sessions WHERE token=?", (_tok_hash(request.cookies.get("fs_session", "")),))
    response.delete_cookie("fs_session")
    return {"ok": True}


@app.get("/api/me")
def me(request: Request, m=Depends(current)):
    out = {"id": m["id"], "name": m["name"], "is_owner": bool(m["is_owner"]), "color": m["color"]}
    a = getattr(request.state, "auth", None)
    if a:
        out["email"] = a["email"]
    out.update(modules.for_me(request))
    return out


# ---------- dashboard data ----------

def _month(m):
    if not m:
        return datetime.now().strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", m):
        raise HTTPException(400, "month must be YYYY-MM")
    return m


def _date(s, what="date"):
    try:
        return ledger.norm_at(s)
    except (TypeError, ValueError):
        raise HTTPException(400, f"{what} must be a date like 2026-11-14 or 2026-11-14T18:30")


def _balance(con, pid, as_of=None):
    b = ledger.balances(con, as_of).get(pid)
    if not b:
        raise HTTPException(404, "No such person")
    return b


def _flatmate(con, pid):
    """A person who can owe or pay the owner: not the owner, and active, or a former flatmate who still has a
    balance to settle (removing someone must never strand their debt)."""
    p = con.execute("SELECT * FROM people WHERE id=? AND is_owner=0", (pid,)).fetchone() if pid else None
    if not p or (not p["active"] and not ledger.person_net(con, pid)):
        raise HTTPException(400, "Unknown person")
    return p


def _party(con, pid):
    """Either side of a payment: the owner, an active flatmate or guest, or a former flatmate with a balance."""
    p = con.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone() if pid else None
    if p and p["is_owner"]:
        return p
    return _flatmate(con, pid)


# D18: every amount the API takes is finite, positive and at most ₹10 crore.
Amount = Field(gt=0, le=100_000_000, allow_inf_nan=False)


def _client_key(request: Request, body_key):
    """D10: a client-generated key (body field or Idempotency-Key header) that makes a retry return the first result."""
    k = (body_key or request.headers.get("idempotency-key") or "").strip()
    if len(k) > 100:
        raise HTTPException(400, "Idempotency key is too long")
    return k or None


@app.get("/api/summary")
def summary(month: str = None, _=Depends(owner)):
    with db.tx() as con:
        s = ledger.month_summary(con, _month(month))
        s["balances"] = list(ledger.balances(con).values())
        s["people"] = ledger.people(con)
        s["sync"] = _sync_state(con)
        s["months"] = [r[0] for r in con.execute(
            "SELECT DISTINCT substr(occurred_at,1,7) m FROM expenses ORDER BY m DESC")]
        s["recurring"] = recurring_api.summary_safe(con)  # Overview "Coming up" card + nav badge; None on any error
    return s


@app.get("/api/summary/categories")
def summary_categories(month: str = None, upto: int = 31, _=Depends(owner)):
    """Read-only, tenant-scoped (same owner dependency and per-tenant db as /api/summary)."""
    with db.tx() as con:
        return {"month": _month(month), "by_category": ledger.category_totals_to_day(con, _month(month), max(1, min(31, upto)))}


DIWALI = ["2025-10-20", "2026-11-08", "2027-10-29", "2028-10-17", "2029-11-05", "2030-10-26"]
TRAVEL_WORDS = r"indigo|air india|akasa|spicejet|vistara|goibibo|makemytrip|cleartrip|redbus|irctc|ixigo|abhibus|yatra|easemytrip|flight|\bbus\b|train"


_W_GROCERY = re.compile(r"blinkit|zepto|instamart|bigbasket|dmart|jiomart")
_W_FOOD = re.compile(r"swiggy|zomato|eatsure|domino")
_W_PARCEL = re.compile(r"amazon|flipkart|myntra|ajio|meesho|nykaa")
_W_PARTY = re.compile(r"party|beer|wine|liquor|cake|birthday|celebrat")
_W_RENTAL = re.compile(r"rentmojo|rentomojo|furlenco|rentickle|ava lifestyle")
_W_RENT = re.compile(r"\brent\b|society|maintenance|nobroker|brokerage|landlord|\bpg\b")
_TRAVEL_RE = re.compile(TRAVEL_WORDS)


@app.get("/api/world")
def world(_=Depends(owner)):
    """What the Little Flat (the Lagoon theme's living picture of the flat) shows: real, recent things, each with a
    link target. Read-only and small."""
    now = datetime.now().astimezone()
    day = lambda d: (now - timedelta(days=d)).isoformat(timespec="minutes")
    month = now.strftime("%Y-%m")
    with db.tx() as con:
        bal = [{k: b[k] for k in ("id", "name", "color", "is_owner", "guest", "outstanding")}
               for b in ledger.balances(con).values() if not b["guest"] or b["outstanding"]]
        todo = con.execute("SELECT COUNT(*) FROM expenses WHERE status IN ('unassigned','review')").fetchone()[0]
        pending = con.execute("SELECT COUNT(*) FROM expenses WHERE status='pending'").fetchone()[0]
        rows = [dict(r) for r in con.execute(
            "SELECT e.id, e.merchant, e.category, e.total, e.occurred_at, e.status, e.note,"
            " (SELECT COUNT(DISTINCT a.person_id) FROM parts pt JOIN allocations a ON a.part_id=pt.id WHERE pt.expense_id=e.id) people"
            " FROM expenses e WHERE e.occurred_at >= ? AND e.status NOT IN ('linked','merged') ORDER BY e.occurred_at DESC", (day(50),))]
        for r in rows:
            r["_low"] = f"{r['merchant']} {r['note'] or ''}".lower()

        def latest(pred, days):
            lim = day(days)
            return next(({"id": r["id"], "merchant": r["merchant"], "total": r["total"], "at": r["occurred_at"], "people": r["people"]}
                         for r in rows if r["occurred_at"] >= lim and pred(r)), None)
        low = lambda r: r["_low"]  # computed once per row below
        grocery = latest(lambda r: r["category"] == "Groceries" or _W_GROCERY.search(low(r)), 2)
        food = latest(lambda r: r["category"] == "Food" or _W_FOOD.search(low(r)), 1)
        parcel = latest(lambda r: r["category"] == "Shopping" or _W_PARCEL.search(low(r)), 3)
        party = latest(lambda r: r["status"] != "ignored" and (
            _W_PARTY.search(low(r)) or
            (r["category"] in ("Food", "Groceries") and r["people"] >= 3 and r["total"] >= 150000)), 7)
        # Flat and building rent: a payment named rent/society/maintenance, or a big Rent & Home payment that isn't a
        # furniture rental. Paid for this month if it names the month ("Nov Rent", paid early) or was paid in the last 31 days.
        mname = now.strftime("%b").lower()
        rentish = lambda r: r["status"] != "ignored" and not _W_RENTAL.search(low(r)) and (
            _W_RENT.search(low(r))
            or (r["category"] == "Rent & Home" and r["total"] >= 500000))
        rent_rows = [r for r in rows if rentish(r) and (mname in low(r) or r["occurred_at"] >= day(31))]
        trip = latest(lambda r: _TRAVEL_RE.search(low(r)), 30)
        if not trip:
            t = con.execute("SELECT id, merchant, amount, occurred_at FROM txns WHERE category='Travel' AND status='ok'"
                            " AND occurred_at >= ? ORDER BY occurred_at DESC LIMIT 1", (day(30),)).fetchone()
            trip = {"tid": t["id"], "merchant": t["merchant"], "total": t["amount"], "at": t["occurred_at"]} if t else None
        pays = [dict(r) for r in con.execute(
            "SELECT p.person_id, pe.name, pe.color, p.amount, p.paid_on FROM payments p JOIN people pe ON pe.id=p.person_id"
            " WHERE p.paid_on >= ? ORDER BY p.paid_on DESC LIMIT 5", (day(7)[:10],))]
        spent = con.execute("SELECT COALESCE(SUM(total),0) FROM expenses e WHERE substr(occurred_at,1,7)=? AND " + ledger.COUNTED, (month,)).fetchone()[0]
    today = now.date()
    fest = None
    for d in DIWALI:
        delta = (today - date.fromisoformat(d)).days
        if -12 <= delta <= 6:
            fest = {"name": "Diwali", "date": d, "days": -delta}
    return {"now": now.isoformat(timespec="minutes"), "hour": now.hour + now.minute / 60, "people": bal, "todo": todo, "pending_approval": pending,
            "grocery": grocery, "food": food, "parcel": parcel, "party": party, "trip": trip, "payments": pays,
            "rent": {"paid": bool(rent_rows), "total": sum(r["total"] for r in rent_rows),
                     "id": rent_rows[0]["id"] if rent_rows else None, "month": month},
            "festival": fest, "month_spent": spent,
            "life": {"activities": [], "outfits": []}}  # the shelved 3D flat's writer (lifewriter.py) is removed (F03)


@app.get("/api/my")
def my_view(month: str = None, m=Depends(current)):
    """What a flatmate sees: only their own numbers."""
    mo = _month(month)
    with db.tx() as con:
        bal = _balance(con, m["id"])
        rows = ledger.statement(con, m["id"])
        share = sum(r["amount"] for r in rows if r["type"] == "charge" and r["at"].startswith(mo))
        mine = [dict(r) for r in con.execute(
            "SELECT id, merchant, category, total, occurred_at, status, note FROM expenses WHERE created_by=? AND source='manual'"
            " ORDER BY occurred_at DESC LIMIT 100", (m["id"],))]
        for x in mine:  # who shares it now, so the edit sheet starts from the real split
            x["people"] = [r[0] for r in con.execute("SELECT DISTINCT a.person_id FROM allocations a JOIN parts pt ON pt.id=a.part_id"
                                                     " WHERE pt.expense_id=? ORDER BY a.person_id", (x["id"],))]
    return {"person": {"id": m["id"], "name": m["name"], "color": m["color"]}, "balance": bal,
            "month": mo, "month_share": share, "statement": rows[:300], "my_expenses": mine}


LIST_CAP = 1500


def _expense_filter(status, month, q, person):
    sql, args = " WHERE 1=1", []
    if status == "todo":
        sql += " AND status IN ('unassigned','review')"
    elif status:
        sql += " AND status=?"
        args.append(status)
    if month and month != "all":
        sql += " AND occurred_at BETWEEN ? AND ?"
        args += [month, month + "~"]
    if q:
        # Merchant, note, category, payment method, cart names and items; a number also matches the amount (±₹1).
        like = f"%{q.strip()}%"
        cond = ["merchant LIKE ?", "note LIKE ?", "category LIKE ?", "payment_method LIKE ?",
                "EXISTS(SELECT 1 FROM parts pq WHERE pq.expense_id=e.id AND (pq.label LIKE ? OR pq.items_json LIKE ?))"]
        args += [like] * 6
        num = q.replace(",", "").replace("₹", "").strip()
        try:
            cond.append("ABS(total-?)<=100")
            args.append(round(float(num) * 100))
        except ValueError:
            cond.pop()
        sql += " AND (" + " OR ".join(cond) + ")"
    if person:
        sql += (" AND EXISTS(SELECT 1 FROM parts pt JOIN allocations a ON a.part_id=pt.id"
                " WHERE pt.expense_id=e.id AND a.person_id=?)")
        args.append(person)
    return sql, args


@app.get("/api/expenses")
def list_expenses(status: str = None, month: str = None, q: str = None, person: int = None, _=Depends(owner)):
    where, args = _expense_filter(status, month, q, person)
    with db.tx() as con:
        return [ledger.expense_detail(con, r["id"]) for r in
                con.execute(f"SELECT id FROM expenses e{where} ORDER BY occurred_at DESC LIMIT {LIST_CAP}", args).fetchall()]


@app.get("/api/expenses-stats")
def expense_stats(status: str = None, month: str = None, q: str = None, person: int = None, _=Depends(owner)):
    """Count and counted total for the same filter as /api/expenses, over every row (the list stops at 1,500)."""
    where, args = _expense_filter(status, month, q, person)
    with db.tx() as con:
        n, total = con.execute(f"SELECT COUNT(*), COALESCE(SUM(CASE WHEN {ledger.COUNTED}"
                               f" THEN total END),0) FROM expenses e{where}", args).fetchone()
    return {"count": n, "total": total, "truncated": n > LIST_CAP, "cap": LIST_CAP}


@app.get("/api/expenses/{eid}")
def get_expense(eid: int, _=Depends(owner)):
    with db.tx() as con:
        if not con.execute("SELECT 1 FROM expenses WHERE id=?", (eid,)).fetchone():
            raise HTTPException(404, "No such expense")
        return ledger.expense_detail(con, eid)


class PartIn(BaseModel):
    id: int | None = None
    label: str
    amount: float = Field(ge=0, le=100_000_000, allow_inf_nan=False)
    paid_by: int | None = None  # someone who paid for just this cart; None/0/owner = the owner


class ExpenseIn(BaseModel):
    merchant: str
    category: str | None = None
    occurred_at: str
    total: float = Amount
    parts: list[PartIn] = []
    note: str = ""
    payment_method: str = ""
    paid_by: int | None = None  # a flatmate who paid it themselves; None = the owner
    client_key: str | None = None  # D10 idempotency key (or the Idempotency-Key header)


def _payer(con, pid):
    """Stored paid_by: None for the owner (the default payer), else a valid flatmate id."""
    if not pid:
        return None
    p = con.execute("SELECT is_owner FROM people WHERE id=? AND active=1", (pid,)).fetchone()
    if not p:
        raise HTTPException(400, "Unknown person")
    return None if p["is_owner"] else pid


def _replay_expense(body, request, **_):
    key = _client_key(request, body.client_key)
    if not key:
        return None
    with db.tx() as con:
        hit = con.execute("SELECT id FROM expenses WHERE client_key=?", (key,)).fetchone()
        return {**ledger.expense_detail(con, hit[0]), "duplicate": True} if hit else None


@app.post("/api/expenses")
@db.on_key_race(_replay_expense)
def add_expense(body: ExpenseIn, request: Request, me=Depends(owner)):
    key = _client_key(request, body.client_key)
    rec = {"kind": "manual", "merchant": body.merchant.strip(), "category": body.category,
           "occurred_at": body.occurred_at, "total": db.rupees_to_paise(body.total), "note": body.note,
           "payment_method": body.payment_method,
           "parts": [{"label": p.label, "subtotal": db.rupees_to_paise(p.amount), "items": []} for p in body.parts]}
    if body.parts and sum(db.rupees_to_paise(p.amount) for p in body.parts) != rec["total"]:
        raise HTTPException(400, "Split amounts must add up to the total")
    rec["occurred_at"] = _date(body.occurred_at)
    rec["client_key"] = key
    with db.tx() as con:
        hit = con.execute("SELECT id FROM expenses WHERE client_key=?", (key,)).fetchone() if key else None
        if hit:  # a double tap or a retry: the first expense, nothing new
            return ledger.expense_detail(con, hit[0])
        rec["paid_by"] = _payer(con, body.paid_by)
        eid = ledger.create_expense(con, rec, source="manual")  # parts sum to total, so shares are exact
        money.record_spend(con, eid, rec)
        ledger.log_change(con, me["id"], "expense", eid, "create", None, ledger.expense_snapshot(con, eid))
        return ledger.expense_detail(con, eid)


class ExpensePatch(BaseModel):
    merchant: str | None = None
    category: str | None = None
    note: str | None = None
    occurred_at: str | None = None
    status: str | None = None  # "ignored" | "restore"
    total: float | None = Field(None, gt=0, le=100_000_000, allow_inf_nan=False)
    parts: list[PartIn] | None = None
    paid_by: int | None = None  # 0 = the owner


@app.patch("/api/expenses/{eid}")
def patch_expense(eid: int, body: ExpensePatch, me=Depends(owner)):
    occurred = _date(body.occurred_at) if body.occurred_at is not None else None
    with db.tx() as con:
        cur = con.execute("SELECT status, occurred_at, total FROM expenses WHERE id=?", (eid,)).fetchone()
        if not cur:
            raise HTTPException(404, "Not found")
        before = ledger.expense_snapshot(con, eid)
        changes_money = False
        if cur["status"] == "merged":  # the Edit sheet always sends the carts: only a real change counts
            have = {r["id"]: r["amount"] for r in con.execute("SELECT id, amount FROM parts WHERE expense_id=?", (eid,))}
            sent = {p.id: db.rupees_to_paise(p.amount) for p in body.parts} if body.parts is not None else have
            changes_money = (sent != have or (body.total is not None and db.rupees_to_paise(body.total) != cur["total"])
                             or bool(occurred and occurred != ledger.norm_at(cur["occurred_at"])))
        if cur["status"] == "merged" and (body.status or changes_money):
            # its cart lives in the combined order now: an edit here would change nothing, then be lost on Separate
            raise HTTPException(400, "This order is part of a combined order. Edit the combined order, or Separate it first.")
        for f, v in (("merchant", body.merchant), ("category", body.category), ("note", body.note), ("occurred_at", occurred)):
            if v is not None:
                con.execute(f"UPDATE expenses SET {f}=?, updated_at=? WHERE id=?", (v, ledger.now(), eid))
        if body.paid_by is not None:
            con.execute("UPDATE expenses SET paid_by=?, updated_at=? WHERE id=?", (_payer(con, body.paid_by), ledger.now(), eid))
        if body.status == "ignored":
            con.execute("UPDATE expenses SET status='ignored', updated_at=? WHERE id=?", (ledger.now(), eid))
        elif body.status == "restore":
            con.execute("UPDATE expenses SET status='unassigned', linked_to=NULL, updated_at=? WHERE id=?", (ledger.now(), eid))
            ledger.refresh_status(con, eid)
        if body.parts is not None and cur["status"] != "merged":
            total = db.rupees_to_paise(body.total if body.total is not None else sum(p.amount for p in body.parts))
            try:
                ledger.set_part_amounts(con, eid, total, [{"id": p.id, "label": p.label, "paid_by": _payer(con, p.paid_by),
                                                           "amount": db.rupees_to_paise(p.amount)} for p in body.parts])
            except ValueError as e:
                raise HTTPException(400, str(e))
        _log_expense(con, me, eid, before)
        return ledger.expense_detail(con, eid)


def _log_expense(con, me, eid, before, action="update"):
    """D9: record an expense edit in the change history when its money-relevant state really changed."""
    after = ledger.expense_snapshot(con, eid)
    if action == "split" and before and not any(p["allocations"] for p in before["parts"]):
        action = "assign"  # the first split is not an edit; changing it later is
    if after != before:
        ledger.log_change(con, me["id"], "expense", eid, action, before, after)


def _delete_expense_row(con, me, eid):
    e = con.execute("SELECT source FROM expenses WHERE id=?", (eid,)).fetchone()
    if not e or e["source"] != "manual":
        raise HTTPException(400, "Only manual expenses can be deleted; ignore email ones instead.")
    ledger.log_change(con, me["id"], "expense", eid, "delete", ledger.expense_snapshot(con, eid), None)
    con.execute("DELETE FROM allocations WHERE part_id IN (SELECT id FROM parts WHERE expense_id=?)", (eid,))
    con.execute("DELETE FROM parts WHERE expense_id=?", (eid,))
    con.execute("DELETE FROM expenses WHERE id=?", (eid,))
    money.forget_expense(con, eid)
    return {"ok": True}


@app.delete("/api/expenses/{eid}")
def delete_expense(eid: int, me=Depends(owner)):
    with db.tx() as con:
        return _delete_expense_row(con, me, eid)


# ---------- a flatmate's own expenses ----------

MEMBER_MAX = 1_000_000  # rupees per item (10 lakh)
MEMBER_CATEGORIES = set(config.SPEND_NAMES) | {"Food", "Utilities", "Rent & Home", "Other"}


def _member_category(c):
    if c is not None and c not in MEMBER_CATEGORIES:
        raise HTTPException(400, "Pick a category from the list")
    return c


class MemberExpenseIn(BaseModel):
    merchant: str = Field(max_length=200)
    category: str | None = None
    occurred_at: str
    total: float = Field(gt=0, le=MEMBER_MAX, allow_inf_nan=False)
    note: str = Field("", max_length=1000)
    people: list[int] | None = None  # who shares it equally; None = everyone in the household (not one-off guests)
    client_key: str | None = None


class MemberExpensePatch(BaseModel):
    merchant: str | None = Field(None, max_length=200)
    category: str | None = None
    note: str | None = Field(None, max_length=1000)
    occurred_at: str | None = None
    total: float | None = Field(None, gt=0, le=MEMBER_MAX, allow_inf_nan=False)
    people: list[int] | None = None


def _equal_people(con, people):
    if people is None:
        return [r[0] for r in con.execute("SELECT id FROM people WHERE active=1 AND COALESCE(guest,0)=0")]
    ids = sorted(set(people))
    valid = {r[0] for r in con.execute("SELECT id FROM people WHERE active=1")}
    if not ids or any(i not in valid for i in ids):
        raise HTTPException(400, "Pick people who live in this household")
    return ids


def _needs_approval(con, me):
    return not me["is_owner"] and db.setting(con, "member_expense_approval") == "1"


def _own_manual(con, me, eid):
    """The expense a member may change: one they created. The owner may change any manual expense."""
    e = con.execute("SELECT source, created_by, status FROM expenses WHERE id=?", (eid,)).fetchone()
    if not e or e["source"] != "manual":
        raise HTTPException(404, "No such expense")
    if not me["is_owner"] and e["created_by"] != me["id"]:
        raise HTTPException(403, "You can only change expenses you added")
    if e["status"] in ("merged", "linked", "ignored"):
        raise HTTPException(400, "This expense can't be changed here (combined, linked or ignored). Ask the owner.")
    return e


def _replay_my_expense(body, request, me, **_):
    key = _client_key(request, body.client_key)
    if not key:
        return None
    with db.tx() as con:
        hit = con.execute("SELECT id, created_by FROM expenses WHERE client_key=?", (key,)).fetchone()
        if not hit:
            return None
        if hit["created_by"] != me["id"]:
            raise HTTPException(409, "That request key is already used. Try again.")
        return {**ledger.expense_detail(con, hit[0]), "duplicate": True}


@app.post("/api/my/expenses")
@db.on_key_race(_replay_my_expense)
def add_my_expense(body: MemberExpenseIn, request: Request, me=Depends(quota.throttle("member_expense", current))):
    """A flatmate records something THEY paid. Payer is always the signed-in person; the split defaults to equal."""
    key = _client_key(request, body.client_key)
    total = db.rupees_to_paise(body.total)
    rec = {"kind": "manual", "merchant": body.merchant.strip(), "category": _member_category(body.category),
           "occurred_at": _date(body.occurred_at), "total": total, "note": body.note, "client_key": key,
           "payment_method": "", "parts": []}
    if not rec["merchant"]:
        raise HTTPException(400, "Say what it was for")
    with db.tx() as con:
        hit = con.execute("SELECT id, created_by FROM expenses WHERE client_key=?", (key,)).fetchone() if key else None
        if hit and hit["created_by"] == me["id"]:
            return ledger.expense_detail(con, hit[0])
        if hit:
            raise HTTPException(409, "That request key is already used. Try again.")
        people = _equal_people(con, body.people)
        rec["paid_by"] = None if me["is_owner"] else me["id"]
        eid = ledger.create_expense(con, rec, source="manual")
        con.execute("UPDATE expenses SET created_by=? WHERE id=?", (me["id"], eid))
        pid = con.execute("SELECT id FROM parts WHERE expense_id=?", (eid,)).fetchone()[0]
        ledger.allocate(con, pid, {"mode": "equal", "people": people})
        if _needs_approval(con, me):
            con.execute("UPDATE expenses SET status='pending' WHERE id=?", (eid,))
        ledger.log_change(con, me["id"], "expense", eid, "create", None, ledger.expense_snapshot(con, eid))
        return ledger.expense_detail(con, eid)


@app.patch("/api/my/expenses/{eid}")
def patch_my_expense(eid: int, body: MemberExpensePatch, me=Depends(quota.throttle("member_expense", current))):
    occurred = _date(body.occurred_at) if body.occurred_at is not None else None
    _member_category(body.category)
    with db.tx() as con:
        cur = _own_manual(con, me, eid)
        if not me["is_owner"] and (body.total is not None or body.people is not None) and \
                con.execute("SELECT COUNT(*) FROM parts WHERE expense_id=?", (eid,)).fetchone()[0] > 1:
            raise HTTPException(400, "Ask the owner to change a multi-cart expense")
        before = ledger.expense_snapshot(con, eid)
        if _needs_approval(con, me) and cur["status"] != "pending":
            # an approved expense is being re-edited: keep the approved version so a reject can put it back
            con.execute("UPDATE expenses SET approved_snapshot=? WHERE id=? AND approved_snapshot IS NULL",
                        (json.dumps(before), eid))
        for f, v in (("merchant", body.merchant and body.merchant.strip()), ("category", body.category),
                     ("note", body.note), ("occurred_at", occurred)):
            if v is not None:
                con.execute(f"UPDATE expenses SET {f}=?, updated_at=? WHERE id=?", (v, ledger.now(), eid))
        if body.total is not None or body.people is not None:
            pid, amount = con.execute("SELECT id, amount FROM parts WHERE expense_id=? ORDER BY position LIMIT 1", (eid,)).fetchone()
            prev = [r[0] for r in con.execute("SELECT person_id FROM allocations WHERE part_id=?", (pid,))]
            people = _equal_people(con, body.people if body.people is not None else (prev or None))
            if body.total is not None:
                amount = db.rupees_to_paise(body.total)
                con.execute("UPDATE expenses SET total=?, updated_at=? WHERE id=?", (amount, ledger.now(), eid))
                con.execute("UPDATE parts SET amount=?, subtotal=? WHERE id=?", (amount, amount, pid))
            ledger.allocate(con, pid, {"mode": "equal", "people": people})
        if _needs_approval(con, me):
            con.execute("UPDATE expenses SET status='pending' WHERE id=?", (eid,))
        _log_expense(con, me, eid, before)
        return ledger.expense_detail(con, eid)


@app.delete("/api/my/expenses/{eid}")
def delete_my_expense(eid: int, me=Depends(quota.throttle("member_expense", current))):
    with db.tx() as con:  # one transaction: the ownership check and the delete can't be split by another request
        _own_manual(con, me, eid)
        return _delete_expense_row(con, me, eid)


@app.post("/api/expenses/{eid}/approve")
def approve_expense(eid: int, me=Depends(owner)):
    with db.tx() as con:
        e = con.execute("SELECT status FROM expenses WHERE id=?", (eid,)).fetchone()
        if not e or e["status"] != "pending":
            raise HTTPException(409, "That expense isn't waiting for approval")
        before = ledger.expense_snapshot(con, eid)
        con.execute("UPDATE expenses SET status='unassigned', approved_snapshot=NULL, updated_at=? WHERE id=?",
                    (ledger.now(), eid))
        ledger.refresh_status(con, eid)
        money.record_spend(con, eid)  # the owner's share shows as cost, no cash out; a no-op if already mirrored
        _log_expense(con, me, eid, before, "approve")
        return ledger.expense_detail(con, eid)


def _restore_snapshot(con, me, eid, snap):
    """Put an expense back to a ledger.expense_snapshot() taken when it was approved."""
    before = ledger.expense_snapshot(con, eid)
    con.execute("UPDATE expenses SET merchant=?, category=?, occurred_at=?, total=?, status=?, paid_by=?, note=?,"
                " approved_snapshot=NULL, updated_at=? WHERE id=?",
                (snap["merchant"], snap["category"], snap["occurred_at"], snap["total"], snap["status"],
                 snap["paid_by"], snap["note"], ledger.now(), eid))
    for p in snap["parts"]:
        con.execute("UPDATE parts SET amount=?, subtotal=?, label=?, paid_by=? WHERE id=? AND expense_id=?",
                    (p["amount"], p["amount"], p["label"], p["paid_by"], p["id"], eid))
        con.execute("DELETE FROM allocations WHERE part_id=?", (p["id"],))
        for person, amt in p["allocations"].items():
            con.execute("INSERT INTO allocations(part_id, person_id, amount) VALUES(?,?,?)", (p["id"], int(person), amt))
    ledger.log_change(con, me["id"], "expense", eid, "reject", before, ledger.expense_snapshot(con, eid))


@app.post("/api/expenses/{eid}/reject")
def reject_expense(eid: int, me=Depends(owner)):
    with db.tx() as con:
        e = con.execute("SELECT status, approved_snapshot FROM expenses WHERE id=?", (eid,)).fetchone()
        if not e or e["status"] != "pending":
            raise HTTPException(409, "That expense isn't waiting for approval")
        if e["approved_snapshot"]:  # it was approved before the member re-edited it: back to that version
            _restore_snapshot(con, me, eid, json.loads(e["approved_snapshot"]))
            return ledger.expense_detail(con, eid)
        return _delete_expense_row(con, me, eid)


class CombineIn(BaseModel):
    ids: list[int]


@app.post("/api/expenses/combine")
def combine_expenses(body: CombineIn, _=Depends(owner)):
    """Club several orders into one so they can be split in a single go."""
    with db.tx() as con:
        try:
            eid = ledger.combine(con, body.ids)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return ledger.expense_detail(con, eid)


@app.post("/api/expenses/{eid}/separate")
def separate_expense(eid: int, force: bool = False, _=Depends(owner)):
    with db.tx() as con:
        try:
            back = ledger.separate(con, eid, force=force)
        except ledger.SeparateLoses as e:
            raise HTTPException(409, str(e))  # the app asks, then retries with force=true
        except ValueError as e:
            raise HTTPException(400, str(e))
        return [ledger.expense_detail(con, i) for i in back]


class Split(BaseModel):
    mode: str
    people: list[int] = []
    amounts: dict[int, float] = {}


def _split_dict(s: Split):
    return {"mode": s.mode, "people": s.people,
            "amounts": {k: db.rupees_to_paise(v) for k, v in s.amounts.items()}}


@app.post("/api/parts/{pid}/allocate")
def allocate(pid: int, body: Split, me=Depends(owner)):
    with db.tx() as con:
        row = con.execute("SELECT expense_id FROM parts WHERE id=?", (pid,)).fetchone()
        before = ledger.expense_snapshot(con, row[0]) if row else None
        try:
            ledger.allocate(con, pid, _split_dict(body))
        except ValueError as e:
            raise HTTPException(400, str(e))
        eid = con.execute("SELECT expense_id FROM parts WHERE id=?", (pid,)).fetchone()[0]
        _log_expense(con, me, eid, before, "split")
        return ledger.expense_detail(con, eid)


GUEST_COLORS = ["#38bdf8", "#fb923c", "#a3e635", "#f472b6", "#2dd4bf", "#c084fc", "#f87171"]


class GuestIn(BaseModel):
    name: str


@app.post("/api/people/guest")
def add_guest(body: GuestIn, _=Depends(owner)):
    """A one-off person for an order (a friend who joined). Reuses an existing person with the same name."""
    name = " ".join(body.name.split())[:30]
    if not name:
        raise HTTPException(400, "Type a name")
    with db.tx() as con:
        p = con.execute("SELECT * FROM people WHERE lower(name)=lower(?)", (name,)).fetchone()
        if p:
            con.execute("UPDATE people SET active=1 WHERE id=?", (p["id"],))
            pid = p["id"]
        else:
            n = con.execute("SELECT COUNT(*) FROM people WHERE guest=1").fetchone()[0]
            pid = con.execute("INSERT INTO people(name, is_owner, color, guest) VALUES(?,0,?,1)",
                              (name, GUEST_COLORS[n % len(GUEST_COLORS)])).lastrowid
        return {"person": next(x for x in ledger.people(con) if x["id"] == pid), "people": ledger.people(con)}


@app.post("/api/expenses/{eid}/allocate-all")
def allocate_all(eid: int, body: Split, me=Depends(owner)):
    if body.mode == "custom":
        raise HTTPException(400, "Use per-cart custom splits")
    with db.tx() as con:
        before = ledger.expense_snapshot(con, eid)
        try:
            for (pid,) in con.execute("SELECT id FROM parts WHERE expense_id=?", (eid,)).fetchall():
                ledger.allocate(con, pid, _split_dict(body))
        except ValueError as e:
            raise HTTPException(400, str(e))
        if before:
            _log_expense(con, me, eid, before, "split")
        return ledger.expense_detail(con, eid)


class AskIn(BaseModel):
    text: str


@app.post("/api/assistant")
def ask(body: AskIn, _=Depends(quota.throttle("assistant", owner, llm=True))):
    """Chat box: turn a typed or spoken sentence into a proposed action (confirmed in the UI) or an answer."""
    text = body.text.strip()[:500]
    if not text:
        raise HTTPException(400, "Say or type something first")
    with db.tx() as con:
        try:
            return assistant.ask(con, text)
        except assistant.Unavailable as e:
            raise HTTPException(503, str(e))


@app.get("/api/people/{pid}/statement")
def person_statement(pid: int, month: str = None, _=Depends(owner)):
    with db.tx() as con:
        return {"balance": _balance(con, pid), "statement": ledger.statement(con, pid, month)}


@app.get("/api/people/{pid}/outstanding")
def outstanding_as_of(pid: int, as_of: date, _=Depends(owner)):
    with db.tx() as con:
        return {"as_of": as_of.isoformat(), "outstanding": _balance(con, pid, as_of.isoformat())["outstanding"]}


@app.get("/api/settle-up")
def settle_up(_=Depends(owner)):
    """Pairwise debts and a minimise-transfers plan for the current household (tenant-scoped via db.tx)."""
    with db.tx() as con:
        return ledger.settle_up(con)


class PaymentIn(BaseModel):
    person_id: int  # who paid
    amount: float = Amount
    paid_on: date  # YYYY-MM-DD: compared as text with dates everywhere, so nothing else may get in
    note: str = ""
    to_person_id: int | None = None  # who received it; None = the owner
    client_key: str | None = None    # D10 idempotency key (or the Idempotency-Key header)


def _replay_payment(body, request, **_):
    key = _client_key(request, body.client_key)
    if not key:
        return None
    with db.tx() as con:
        hit = con.execute("SELECT id, person_id FROM payments WHERE client_key=?", (key,)).fetchone()
        if not hit:
            return None
        b = ledger.balances(con).get(hit["person_id"]) or {"id": hit["person_id"], "outstanding": 0}
        return {**b, "payment_id": hit["id"], "duplicate": True}


@app.post("/api/payments")
@db.on_key_race(_replay_payment)
def add_payment(body: PaymentIn, request: Request, me=Depends(owner)):
    key = _client_key(request, body.client_key)
    with db.tx() as con:
        payer = _party(con, body.person_id)
        if body.to_person_id is not None:
            _party(con, body.to_person_id)
        elif payer["is_owner"]:
            raise HTTPException(400, "Say who the owner paid")
        try:
            pay_id, created = ledger.record_payment(con, body.person_id, body.to_person_id,
                                                    db.rupees_to_paise(body.amount), body.paid_on.isoformat(),
                                                    body.note, key, me["id"])
        except ValueError as e:
            raise HTTPException(400, str(e))
        if created:
            money.link_payment_to_credit(con, pay_id)  # its bank credit is the same money
        person = con.execute("SELECT person_id FROM payments WHERE id=?", (pay_id,)).fetchone()[0]
        b = ledger.balances(con).get(person) or {"id": person, "outstanding": 0}
        return {**b, "payment_id": pay_id, "duplicate": not created}


@app.delete("/api/payments/{pay_id}")
def delete_payment(pay_id: int, me=Depends(owner)):
    with db.tx() as con:
        p = con.execute("SELECT * FROM payments WHERE id=?", (pay_id,)).fetchone()
        if not p:
            raise HTTPException(404, "No such payment")
        ledger.log_change(con, me["id"], "payment", pay_id, "delete", dict(p), None)
        con.execute("DELETE FROM payments WHERE id=?", (pay_id,))
        con.execute("UPDATE txns SET payment_id=NULL WHERE payment_id=?", (pay_id,))
    return {"ok": True}


# ---------- Nebula: personal money map (owner only) ----------

@app.get("/api/money/summary")
def money_summary(month: str = None, _=Depends(owner)):
    month = month if month == "all" else _month(month)
    with db.tx() as con:
        out = money.summary(con, month)
        out["self_names"] = db.setting(con, "self_names") or ""
        out["people"] = ledger.people(con)
        out["sync"] = _sync_state(con)
        out["job"] = dict(_money_job())
    out["categories"] = {"out": [config.category_meta(c[0]) for c in config.SPEND_CATEGORIES],
                         "in": [config.category_meta(c[0], "in") for c in config.INCOME_CATEGORIES]}
    return out


@app.get("/api/money/txns")
def money_txns(month: str = None, view: str = None, q: str = None, category: str = None, _=Depends(owner)):
    month = month if month == "all" else _month(month)
    with db.tx() as con:
        return money.find(con, month, view, q, category)[:1500]


@app.get("/api/money/txns/{tid}")
def money_txn(tid: int, _=Depends(owner)):
    with db.tx() as con:
        t = money.detail(con, tid)
    if not t:
        raise HTTPException(404, "Not found")
    return t


class TxnPatch(BaseModel):
    category: str | None = None
    scope: str = "merchant"        # merchant: teach it for this payee | one: just this transaction
    status: str | None = None      # ok | excluded
    note: str | None = None
    person_id: int | None = None   # From Flatmates: which flatmate


@app.patch("/api/money/txns/{tid}")
def money_patch(tid: int, body: TxnPatch, _=Depends(owner)):
    with db.tx() as con:
        t = con.execute("SELECT * FROM txns WHERE id=?", (tid,)).fetchone()
        if not t:
            raise HTTPException(404, "Not found")
        changed = 0
        if body.category:
            names = config.SPEND_NAMES if t["direction"] == "out" else config.INCOME_NAMES
            if body.category not in names:
                raise HTTPException(400, "Unknown category")
            person = body.person_id if body.category == "From Flatmates" else None
            if body.category == "From Flatmates" and person is None:
                person = t["person_id"]  # keep the flatmate already on the row
            if body.category == "From Flatmates" and person is None:
                raise HTTPException(400, "Say which flatmate paid you: From Flatmates needs a person")
            if person is not None:
                _flatmate(con, person)
            if body.scope == "merchant" and t["merchant_key"]:
                changed = brain.teach(con, t["merchant_key"], body.category, person)
            con.execute("UPDATE txns SET category=?, category_source=?, person_id=?, updated_at=? WHERE id=?",
                        (body.category, "you" if body.scope == "merchant" else "manual", person, money.now(), tid))
        if body.status in ("ok", "excluded"):
            con.execute("UPDATE txns SET status=?, linked_to=NULL, updated_at=? WHERE id=?", (body.status, money.now(), tid))
        if body.note is not None:
            con.execute("UPDATE txns SET note=?, note_user=?, updated_at=? WHERE id=?",
                        (body.note[:300], 1 if body.note.strip() else 0, money.now(), tid))
        out = money.detail(con, tid)
        out["also_changed"] = max(changed - 1, 0)
        return out


class TxnIn(BaseModel):
    direction: str
    merchant: str
    amount: float
    occurred_at: str
    category: str
    note: str = ""
    person_id: int | None = None   # From Flatmates: which flatmate


@app.post("/api/money/txns")
def money_add(body: TxnIn, _=Depends(owner)):
    """A cash spend or income that never reaches email."""
    if body.direction not in ("in", "out") or body.amount <= 0 or not body.merchant.strip():
        raise HTTPException(400, "Fill in who, how much and in or out")
    if body.category not in (config.SPEND_NAMES if body.direction == "out" else config.INCOME_NAMES):
        raise HTTPException(400, "Pick a category for " + ("money spent" if body.direction == "out" else "money received"))
    at = _date(body.occurred_at)
    if body.category == "From Flatmates" and body.person_id is None:
        raise HTTPException(400, "Say which flatmate paid you: From Flatmates needs a person")
    with db.tx() as con:
        if body.category == "From Flatmates":
            _flatmate(con, body.person_id)
        tid = money.record_money(con, {"direction": body.direction, "merchant": body.merchant.strip(),
                                       "total": db.rupees_to_paise(body.amount), "occurred_at": at,
                                       "payment_method": "Cash/manual", "category": body.category, "note": body.note,
                                       "person_id": body.person_id if body.category == "From Flatmates" else None},
                                 source="manual")
        return money.detail(con, tid)


@app.delete("/api/money/txns/{tid}")
def money_delete(tid: int, _=Depends(owner)):
    with db.tx() as con:
        t = con.execute("SELECT source, expense_id FROM txns WHERE id=?", (tid,)).fetchone()
        if not t or t["source"] != "manual" or t["expense_id"]:
            raise HTTPException(400, "Only cash entries added here can be deleted; exclude email ones instead.")
        con.execute("DELETE FROM txns WHERE id=?", (tid,))
    return {"ok": True}


class SettleIn(BaseModel):
    person_id: int
    link_payment_id: int | None = None  # tie this credit to a payment you already recorded by hand (no new payment)
    force: bool = False                 # record a new payment even though an existing one seems to cover it


@app.post("/api/money/txns/{tid}/settle")
def money_settle(tid: int, body: SettleIn, _=Depends(owner)):
    """Money in from a flatmate: record it as their payment in the flat ledger (once)."""
    with db.tx() as con:
        con.execute("BEGIN IMMEDIATE")  # check-then-insert: two quick taps can't both record it
        t = money.detail(con, tid)
        if not t or t["direction"] != "in":
            raise HTTPException(400, "Only money you received can be recorded as a payment")
        person = _flatmate(con, body.person_id)
        if t["status"] != "ok":
            raise HTTPException(400, "This credit isn't counted (a duplicate, or left out), so it can't be a payment")
        if t["payment_id"] and con.execute("SELECT 1 FROM payments WHERE id=?", (t["payment_id"],)).fetchone():
            raise HTTPException(409, "Already recorded as a payment")
        if body.link_payment_id:
            if not con.execute("SELECT 1 FROM payments WHERE id=? AND person_id=?", (body.link_payment_id, person["id"])).fetchone():
                raise HTTPException(400, f"That payment isn't one of {person['name']}'s")
            con.execute("UPDATE txns SET payment_id=?, person_id=?, category='From Flatmates', category_source='you' WHERE id=?",
                        (body.link_payment_id, person["id"], tid))
            return money.detail(con, tid)
        cover = money.covering_payment(con, person["id"], t["amount"])
        if cover and not body.force:
            raise HTTPException(409, f"Payment #{cover['id']} from {person['name']} ({cover['paid_on']}) already covers this."
                                     " Link it to that payment instead of recording it twice.")
        pid = con.execute("INSERT INTO payments(person_id, amount, paid_on, note, created_at) VALUES(?,?,?,?,?)",
                          (body.person_id, t["amount"], t["occurred_at"][:10],
                           f"{t['method'] or 'Bank'} from {t['merchant']}", ledger.now())).lastrowid
        if t["merchant_key"]:
            brain.teach(con, t["merchant_key"], "From Flatmates", person["id"])
        con.execute("UPDATE txns SET payment_id=?, person_id=?, category='From Flatmates', category_source='you' WHERE id=?",
                    (pid, body.person_id, tid))
        return money.detail(con, tid)


class MoneySettings(BaseModel):
    self_names: str


@app.post("/api/money/settings")
def money_settings(body: MoneySettings, _=Depends(owner)):
    names = ", ".join(n.strip() for n in body.self_names.split(",") if n.strip())[:300]
    with db.tx() as con:
        con.execute("INSERT OR REPLACE INTO settings VALUES('self_names', ?)", (names,))
        # Re-check payees against the new names: anything that is you becomes a self-transfer.
        n = 0
        for t in con.execute("SELECT id, merchant FROM txns WHERE category<>'Self Transfer'"
                             " AND COALESCE(category_source,'') NOT IN ('you','manual')").fetchall():
            if brain.is_self(con, t["merchant"]):
                con.execute("UPDATE txns SET category='Self Transfer', category_source='rule' WHERE id=?", (t["id"],))
                n += 1
    return {"ok": True, "self_names": names, "updated": n}


_money_jobs = {}  # tenant id -> that household's classify job, so one household never sees or blocks another's


def _money_job():
    return _money_jobs.setdefault(tenancy.current(), {"kind": None, "running": False, "done": 0, "total": 0,
                                                       "changed": 0, "error": None})


@app.post("/api/money/rescan")
def money_rescan(_=Depends(quota.throttle("rescan", owner))):
    """Read again the emails that produced nothing before (bank alerts the old rules skipped, invoices whose amount
    is only in the PDF), with the current rules. Never touches orders already in the ledger."""
    if _sync_running() or _lock_held():
        raise HTTPException(409, "A sync is already running. Try again when it finishes.")
    with db.tx() as con:
        rows = con.execute(
            "SELECT msg_id, account, sender, subject, detail, has_attachments FROM emails WHERE status='ignored' AND"
            " msg_id NOT IN (SELECT msg_id FROM txns WHERE msg_id IS NOT NULL)").fetchall()
    only = {}
    for r in rows:
        bank = extract.is_bank(r["sender"] or "")
        invoice = (r["has_attachments"] and extract.INVOICE_SUBJECT.search(r["subject"] or "")
                   and (r["detail"] or "").startswith(("no amount", "no spend keywords")))
        if (bank and not (r["detail"] or "").startswith("bank marketing")) or invoice:
            only.setdefault(r["account"], []).append(r["msg_id"])
    n = sum(len(v) for v in only.values())
    if not n:
        return {"started": False, "count": 0}
    _start_sync(trigger="import", force=True, only=only, range_from=None, reread=True)
    return {"started": True, "count": n}


@app.post("/api/money/classify")
def money_classify(_=Depends(quota.throttle("classify", owner, llm=True))):
    """Ask the local AI about payees still in Other / Other Income / Money to People (one question per payee)."""
    job = _money_job()
    if job["running"]:
        return {"started": False}
    with db.tx() as con:
        try:
            reader = ai.resolve(con)
        except RuntimeError as e:
            raise HTTPException(400, str(e))
    if not reader:
        raise HTTPException(400, "No AI reader is switched on (Setup → Local AI).")
    job.update(kind="classify", running=True, done=0, total=0, changed=0, error=None)
    # copy_context: the worker keeps this request's tenant binding (app/tenancy.py), so db.tx() opens its household
    threading.Thread(target=contextvars.copy_context().run, args=(_classify_worker, reader, job), daemon=True).start()
    return {"started": True}


def _classify_worker(reader, job):
    try:
        with db.tx() as con:
            rows = con.execute(
                "SELECT merchant_key, MAX(merchant) merchant, MAX(direction) direction, MAX(amount) amount, MAX(method) method,"
                " MAX(summary) summary FROM txns WHERE status='ok' AND category IN ('Other','Other Income','Money to People',"
                "'Money from People') AND COALESCE(category_source,'') NOT IN ('you','manual') GROUP BY merchant_key").fetchall()
        job["total"] = len(rows)
        for r in rows:
            with db.tx() as con:
                try:
                    ctx = f"Amount: ₹{r['amount'] / 100:,.0f}\nVia: {r['method'] or 'unknown'}\n{r['summary'] or ''}"
                    cat, is_person = brain.classify(con, reader, r["direction"], r["merchant"], ctx)
                    brain.remember(con, r["merchant_key"], r["merchant"], cat, "ai", is_person)
                    # a txn mirroring a flat expense is a real purchase. The AI may never move it to a
                    # "not spending" category (Investments, Self Transfer): same guard as brain.decide(mirror=True).
                    not_counted = config.NOT_SPENDING if r["direction"] == "out" else config.NOT_INCOME
                    mirror_guard = " AND expense_id IS NULL" if cat in not_counted else ""
                    cur = con.execute("UPDATE txns SET category=?, category_source='ai', updated_at=? WHERE merchant_key=?"
                                      " AND COALESCE(category_source,'') NOT IN ('you','manual') AND category<>?"
                                      + mirror_guard, (cat, money.now(), r["merchant_key"], cat))
                    job["changed"] += cur.rowcount
                except Exception as e:  # one payee failing shouldn't stop the rest
                    job["error"] = f"{type(e).__name__}: {e}"[:200]
            job["done"] += 1
    finally:
        job["running"] = False


# ---------- sync ----------

def _lock_held():
    """True while any sync of this tenant holds the run lock (web-started or the worker's)."""
    return host.lock_held(host.tenant_lock_name())


def _sync_state(con):
    last = con.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()
    accts = [dict(r) for r in con.execute("SELECT email, last_sync, status, status_detail FROM accounts")]
    return {"running": _sync_running() or _lock_held(), "last": dict(last) if last else None,
            "accounts": accts, "silent_sources": silence.silent_sources(con)}


@app.get("/api/source-silence")
def source_silence(_=Depends(owner)):
    """Alert sources that were active and went quiet: the dashboard health notice."""
    with db.tx() as con:
        return {"silent": silence.silent_sources(con), "after_days": silence.silence_days()}


class DismissIn(BaseModel):
    source: str


@app.post("/api/source-silence/dismiss")
def source_silence_dismiss(body: DismissIn, _=Depends(owner)):
    """Stop showing one silent-source notice until that source sends something new and goes quiet again."""
    with db.tx() as con:
        if not silence.dismiss(con, body.source):
            raise HTTPException(404, "that source is not flagged as silent")
    return {"ok": True}


_STATEMENT_THROTTLE = quota.throttle("statement", owner)


@app.post("/api/statement/import")
def statement_import(file: UploadFile = File(...), _=Depends(owner)):
    """Fill a gap from a bank account statement (SBI, saved as CSV), de-duplicated against what is already booked.
    A plain def: FastAPI runs it in the threadpool, so parsing never blocks the event loop."""
    raw = file.file.read(statement.MAX_BYTES + 1)
    try:
        statement.precheck(raw)  # empty, oversize and non-CSV uploads are refused before they cost a throttle slot
        _STATEMENT_THROTTLE(_)
        with db.tx() as con:
            res = statement.import_statement(con, file.filename or "", raw)
        silence.invalidate()
        return res
    except statement.StatementError as e:
        raise HTTPException(400, str(e))


@app.post("/api/sync")
def sync_now(_=Depends(owner)):
    if _sync_running():
        return {"started": False, "running": True}
    _start_sync(trigger="manual", force=True)
    return {"started": True}


class ImportIn(BaseModel):
    range_from: str
    range_to: str | None = None
    reprocess: bool = False


@app.post("/api/import")
def import_range(body: ImportIn, _=Depends(owner)):
    """Backfill a past date range. Runs in the background; poll GET /api/sync for progress."""
    try:
        f = datetime.fromisoformat(body.range_from).date()
        t = datetime.fromisoformat(body.range_to).date() if body.range_to else datetime.now().date()
    except ValueError:
        raise HTTPException(400, "Dates must be YYYY-MM-DD")
    if f > t:
        raise HTTPException(400, "The start date is after the end date")
    if not sync.connected_accounts():
        raise HTTPException(400, "Connect a Gmail account first (Setup → step 3)")
    if _sync_running() or _lock_held():
        raise HTTPException(409, "A sync is already running. Try again when it finishes.")
    with db.tx() as con:  # remember the earliest imported date as the floor for future syncs
        if f.isoformat() < db.setting(con, "start_date"):
            con.execute("UPDATE settings SET value=? WHERE key='start_date'", (f.isoformat(),))
    _start_sync(trigger="import", force=True, reprocess=body.reprocess, range_from=f.isoformat(),
                range_to=t.isoformat())
    return {"started": True, "range_from": f.isoformat(), "range_to": t.isoformat()}


@app.get("/api/audit")
def run_audit(range_from: str, range_to: str, _=Depends(owner)):
    accounts = sync.connected_accounts()
    if not accounts:
        raise HTTPException(400, "Connect a Gmail account first")
    con = db.connect()
    try:
        return audit.run(con, range_from, range_to, accounts)
    except gmail_client.RefreshError:
        raise HTTPException(400, "A Gmail account needs reconnecting (Setup → step 3)")
    finally:
        con.close()


class IncludeItem(BaseModel):
    account: str
    msg_id: str


class IncludeIn(BaseModel):
    items: list[IncludeItem]  # typed so a malformed item is a 422, not a KeyError 500


@app.post("/api/audit/include")
def include_missed(body: IncludeIn, _=Depends(owner)):
    """Read specific emails the audit flagged as possibly missed."""
    if _sync_running() or _lock_held():  # launchd's background sync holds the lock too
        raise HTTPException(409, "A sync is already running. Try again when it finishes.")
    connected = set(sync.connected_accounts())
    only = {}
    for it in body.items:
        if it.account not in connected:
            raise HTTPException(400, f"{it.account} isn't a connected Gmail account")
        only.setdefault(it.account, []).append(it.msg_id)
    _start_sync(trigger="import", force=True, only=only, range_from=None)
    return {"started": True, "count": len(body.items)}


@app.get("/api/sync")
def sync_status(_=Depends(owner)):
    with db.tx() as con:
        return _sync_state(con)


@app.get("/api/emails")
def email_log(status: str = None, _=Depends(owner)):
    sql, args = "SELECT * FROM emails", []
    if status:
        sql += " WHERE status=?"
        args.append(status)
    with db.tx() as con:
        return [dict(r) for r in con.execute(sql + " ORDER BY received_at DESC LIMIT 300", args)]


# ---------- setup ----------

@app.get("/api/share")
def share_links(_=Depends(owner)):
    links, _host = host.share_links(config.PORT)
    return {"port": config.PORT, "ips": links, "host": "", "url": links[0] if links else None,
            "url_name": None, "listening_all": config.HOST in ("0.0.0.0", "::")}


@app.get("/api/setup/status")
def setup_status(request: Request, _=Depends(owner)):
    with db.tx() as con:
        accts = {r["email"]: dict(r) for r in con.execute("SELECT * FROM accounts")}
        start = db.setting(con, "start_date")
        ppl = [p for p in ledger.people(con) if not p["guest"]]
        imported = bool(con.execute("SELECT 1 FROM sync_runs WHERE trigger='import' AND finished IS NOT NULL").fetchone())
    connected = sync.connected_accounts()
    return {"google_client": gmail_client.client_configured(),
            "accounts": [{"email": e, **{k: accts.get(e, {}).get(k) for k in ("status", "status_detail", "last_sync")}}
                         for e in connected],
            "anthropic_key": bool(ai.anthropic_key()), "start_date": start, "is_local": is_local(request),
            "people": [{"id": p["id"], "name": p["name"], "has_pin": bool(p["has_pin"]), "is_owner": p["is_owner"]}
                       for p in ppl],
            "lan_url": (host.share_links(config.PORT)[0] or [None])[0], "imported": imported}


@app.post("/api/setup/google-client")
async def upload_client(file: UploadFile = File(...), _=Depends(operator)):
    try:
        gmail_client.save_client_file(await file.read())
    except (ValueError, UnicodeDecodeError) as e:
        raise HTTPException(400, str(e) if isinstance(e, ValueError) else "Not a JSON file")
    return {"ok": True}


@app.get("/api/setup/google/start")
def google_start(request: Request, _=Depends(owner)):
    if not is_local(request):
        raise HTTPException(400, "Connect Gmail from a browser on the server at http://localhost:8787 (Google only "
                                 "redirects back to this computer).")
    if not gmail_client.client_configured():
        raise HTTPException(400, "Upload the Google OAuth client file first (step 5).")
    return {"url": gmail_client.start_auth(f"http://localhost:{config.PORT}/")}


@app.delete("/api/setup/accounts/{email}")
def remove_account(email: str, _=Depends(owner)):
    # The address names a token file (secrets/tokens/<email>.json): accept only a plain address, never a path.
    if not re.fullmatch(r"[^@/\\\s]+@[^@/\\\s]+", email) or ".." in email:
        raise HTTPException(400, "Not an email address")
    gmail_client.remove_account(email)
    return {"ok": True}


class KeyIn(BaseModel):
    key: str


@app.post("/api/setup/anthropic-key")
def set_key(body: KeyIn, _=Depends(operator)):
    import anthropic
    key = body.key.strip()
    try:
        anthropic.Anthropic(api_key=key, max_retries=1).models.retrieve(config.ANTHROPIC_MODEL)
    except anthropic.AuthenticationError:
        raise HTTPException(400, "Anthropic rejected this key.")
    except anthropic.APIConnectionError:
        raise HTTPException(400, "Couldn't reach Anthropic to check the key. Are you online?")
    gmail_client._write_private(config.ANTHROPIC_KEY_FILE, key)
    return {"ok": True}


@app.delete("/api/setup/anthropic-key")
def clear_key(_=Depends(operator)):
    config.ANTHROPIC_KEY_FILE.unlink(missing_ok=True)
    return {"ok": True}


SAMPLE_INVOICE = {
    "sender": "Swiggy <noreply@swiggy.in>", "subject": "Your Swiggy order summary for order #184523",
    "internal_ms": 1793110000000, "html": "",
    "text": """Thank you for ordering with Swiggy! Order ID 184523, delivered 27 Oct 2026 8:41 PM.
Meghana Foods: Chicken Biryani x1 Rs 320.00, Gobi Manchurian x1 Rs 180.00. Item total Rs 500.00
Truffles: All American Cheese Burger x2 Rs 440.00. Item total Rs 440.00
Chai Point: Masala Chai x2 Rs 120.00. Item total Rs 120.00
Delivery partner fee Rs 59.00, Platform fee Rs 10.00, Taxes Rs 63.00, Coupon SWIGGYIT -Rs 125.00
Grand Total paid Rs 1,067.00 via UPI""",
}


class AiIn(BaseModel):
    provider: str
    model: str | None = None


@app.get("/api/setup/ai")
def ai_status(_=Depends(owner)):
    with db.tx() as con:
        return ai.status(con)


@app.post("/api/setup/ai")
def ai_save(body: AiIn, _=Depends(owner)):
    allowed = ("openai", "ollama", "off") + (("anthropic",) if config.ALLOW_CLOUD_LLM else ())
    if body.provider not in allowed:
        raise HTTPException(400, "unknown provider" if body.provider != "anthropic" else
                            "Cloud AI is disabled on this server (email text would leave it)")
    with db.tx() as con:
        con.execute("UPDATE settings SET value=? WHERE key='ai_provider'", (body.provider,))
        if body.model:
            con.execute("INSERT OR REPLACE INTO settings VALUES('ollama_model', ?)", (body.model.strip(),))
        return ai.status(con)


@app.post("/api/setup/ai/pull")
def ai_pull(body: AiIn, _=Depends(operator)):
    if ai.ollama_models() is None:
        raise HTTPException(400, "Ollama isn't running. Start it with: brew services start ollama")
    return {"started": ai.start_pull(body.model or "qwen2.5:7b")}


@app.post("/api/setup/ai/test")
def ai_test(_=Depends(quota.throttle("ai_test", owner, llm=True))):
    """Run the configured reader on a built-in sample order so you can see what it extracts."""
    import time
    with db.tx() as con:
        try:
            reader = ai.resolve(con)
        except RuntimeError as e:
            raise HTTPException(400, str(e))
    if not reader:
        raise HTTPException(400, "No AI reader is switched on.")
    t = time.time()
    try:
        rec = extract.extract(dict(SAMPLE_INVOICE), reader)
    except Exception as e:
        raise HTTPException(500, f"{type(e).__name__}: {e}")
    return {"seconds": round(time.time() - t, 1), "result": rec, "sample": SAMPLE_INVOICE["text"]}


class PinIn(BaseModel):
    person_id: int
    pin: str
    current_pin: str | None = None  # required to change your own PIN


@app.post("/api/setup/pin")
def set_pin(body: PinIn, me=Depends(owner)):
    _validate_pin(body.pin)
    if body.person_id == me["id"]:  # a stolen session must not be able to lock the real owner out
        with db.tx() as con:
            row = con.execute("SELECT pin_hash FROM people WHERE id=?", (me["id"],)).fetchone()
        if row["pin_hash"] and not (body.current_pin and check_pin(body.current_pin, row["pin_hash"])):
            raise HTTPException(403, "Enter your current PIN to change it")
    with db.tx() as con:
        cur = con.execute("UPDATE people SET pin_hash=? WHERE id=? AND active=1", (hash_pin(body.pin), body.person_id))
        if not cur.rowcount:
            raise HTTPException(404, "No such person")
        con.execute("DELETE FROM sessions WHERE person_id=?", (body.person_id,))
    return {"ok": True}


class SettingsIn(BaseModel):
    start_date: str | None = None
    recurring_notify: bool | None = None   # Recurring: macOS notifications (opt-in, default off)
    member_expense_approval: bool | None = None  # flatmates' own expenses wait for the owner


@app.post("/api/setup/settings")
def save_settings(body: SettingsIn, _=Depends(owner)):
    if body.start_date is not None:
        try:
            body.start_date = datetime.fromisoformat(body.start_date).date().isoformat()
        except ValueError:
            raise HTTPException(400, "Start date must be YYYY-MM-DD")  # was an unhandled 500
    with db.tx() as con:
        if body.start_date is not None:
            con.execute("UPDATE settings SET value=? WHERE key='start_date'", (body.start_date,))
        if body.recurring_notify is not None:
            con.execute("INSERT INTO settings(key, value) VALUES('recurring_notify', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", ("1" if body.recurring_notify else "0",))
        if body.member_expense_approval is not None:
            con.execute("INSERT INTO settings(key, value) VALUES('member_expense_approval', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", ("1" if body.member_expense_approval else "0",))
    return {"ok": True}


# Recurring payments & subscriptions: owner-only routes under /api/recurring.
app.include_router(recurring_api.make_router(owner, _lock_held))
# Lifecycle review queue (booking -> cancel -> refund links the linker would not make alone): owner-only.
app.include_router(lifecycle_api.make_router(owner))
# SaaS: login and devices, household management, inbound mail forwarding.
app.include_router(auth.make_router(current))
app.include_router(plans_api.make_router(operator, owner))
app.include_router(passkey.make_router(current))
app.include_router(account_api.make_router())  # export / delete my data
app.include_router(people_api.make_router(owner, current))
app.include_router(questions_api.make_router(owner))  # open questions for the household owner (app/questions.py)
app.include_router(settle_api.make_router(owner))  # recordable settle-up + change history
if SAAS:
    inbound.require_secret()  # fail fast at startup, not on the first forwarded mail
app.include_router(inbound.router)
app.include_router(held_mail.make_router(owner))
app.include_router(sms.make_router(owner))  # SBI UPI texts from the owner's phone (app/sms.py)


# ---------- pages ----------

@app.get("/")
def index(request: Request):
    q = request.query_params
    if "state" in q and ("code" in q or "error" in q):  # Google OAuth redirect lands here
        if "error" in q:
            return RedirectResponse(f"/#/setup?error={q['error']}")
        try:
            email = gmail_client.finish_auth(q["state"], str(request.url))
        except Exception as e:
            return RedirectResponse(f"/#/setup?error={str(e)[:200]}")
        db.init()
        with db.tx() as con:
            con.execute("INSERT OR IGNORE INTO accounts(email) VALUES(?)", (email,))
            con.execute("UPDATE accounts SET status='ok', status_detail=NULL WHERE email=?", (email,))
        return RedirectResponse(f"/#/setup?connected={email}")
    return FileResponse(config.STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(config.STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/privacy.md")
def privacy():
    return FileResponse(config.ROOT / "PRIVACY.md", media_type="text/markdown; charset=utf-8")


@app.get("/privacy")
def privacy_policy():
    """The SaaS privacy policy (F08). Still a DRAFT for legal review; the file says so at the top."""
    return PlainTextResponse(account_api.privacy_text(), media_type="text/plain; charset=utf-8")


from . import health as _health  # /healthz (liveness) and /readyz (deep readiness), app/health.py
app.include_router(_health.router)


def reset_owner_pin():
    """Run on the host (python -m app.server --reset-owner-pin): forget the owner PIN and log everyone out of that
    account, so the first-PIN screen comes back. The recovery path when the PIN is lost or was changed by someone else."""
    import getpass
    db.init()
    pin = getpass.getpass("New owner PIN (4-8 digits, empty = set it from http://localhost later): ").strip()
    if pin and not (pin.isdigit() and 4 <= len(pin) <= 8):
        sys.exit("PIN must be 4-8 digits")
    with db.tx() as con:
        own = con.execute("SELECT id FROM people WHERE is_owner=1").fetchone()
        con.execute("UPDATE people SET pin_hash=? WHERE id=?", (hash_pin(pin) if pin else None, own["id"]))
        con.execute("DELETE FROM sessions WHERE person_id=?", (own["id"],))
        con.execute("DELETE FROM login_failures WHERE person_id=?", (own["id"],))
    logging.getLogger("flatsplit.server").info("Owner PIN " + ("changed." if pin else "cleared. Open http://localhost:%d on this Mac to set it." % config.PORT))


from . import fastjson  # noqa: E402
fastjson.install(app)  # after every route is defined: dict/list results skip jsonable_encoder (perf lane)


def prepare():
    """Create or upgrade the control DB and every tenant DB; print the first-run setup token while no user exists."""
    if not SAAS:
        db.init()
        return
    from . import migrate
    migrate.migrate_all()  # per-tenant isolation: a broken tenant DB is marked degraded, the rest start
    control.ensure_setup_token()


def main():
    logs.setup("server")
    if "--reset-owner-pin" in sys.argv and not SAAS:
        return reset_owner_pin()
    prepare()
    if not SAAS and config.FEATURE_GMAIL:
        recurring_api.start_first_backfill()  # once, in a background thread; read-only Gmail; never blocks a request
    os.chdir(config.ROOT)
    if config.env("SERVER", "uvicorn").lower() == "granian":
        # Rust ASGI server, one worker. Opt-in: FLATSPLIT_SERVER=granian (needs `pip install granian`).
        from granian import Granian
        from granian.constants import Interfaces
        Granian("app.server:app", address=config.HOST, port=config.PORT, interface=Interfaces.ASGI, workers=1,
                log_access=False, log_dictconfig={"version": 1, "disable_existing_loggers": False}).serve()
        return
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="info", proxy_headers=False,
                log_config=None, access_log=False)  # access log off: /inbound/<token> paths are secrets


if __name__ == "__main__":
    main()
