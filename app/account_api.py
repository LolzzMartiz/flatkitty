"""Account and data rights (DPDP): consent at signup, export my data, delete my account or household.

- Consent: policy version, timestamp, salted IP hash and an 18+ confirmation, in control.sqlite (table consents).
  Enforced at signup when ACCOUNT_CONSENT_REQUIRED=1 (set it in production); recorded whenever it is sent.
- Export: GET /api/account/export is a zip of JSON + CSV. The owner gets the household; a member only their own rows.
  The scope comes from the session, never from a parameter, so nobody can name another household. Rate-limited.
- Delete: POST /api/account/delete starts a grace period (ACCOUNT_DELETE_GRACE_DAYS, default 7), DELETE cancels it.
  After it, purge_due() hard-deletes the tenant database files and control rows and logs that it happened (counts only).
  purge_due() runs from account calls (at most once an hour) and from `python -m app.account_api purge` (cron it daily).
- Privacy page: GET /privacy shows the draft policy with the grievance contact from GRIEVANCE_EMAIL.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import zipfile

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from . import config, control, db, tenancy

POLICY_VERSION = os.environ.get("FLATSPLIT_POLICY_VERSION", "2026-12-05-draft")
GRACE_DAYS = int(os.environ.get("FLATSPLIT_ACCOUNT_DELETE_GRACE_DAYS", "7"))
EXPORTS_PER_DAY = 3
FORMER_MEMBER = "Former member"

TABLES = """
CREATE TABLE IF NOT EXISTS consents(
    id TEXT PRIMARY KEY, email_hash TEXT, user_id TEXT, policy_version TEXT, adult INT, ip_hash TEXT, at TEXT);
CREATE INDEX IF NOT EXISTS ix_consent_email ON consents(email_hash);
CREATE TABLE IF NOT EXISTS deletion_requests(
    user_id TEXT PRIMARY KEY, tenant_id TEXT, scope TEXT, requested TEXT, purge_after TEXT);
CREATE TABLE IF NOT EXISTS deletion_log(id TEXT PRIMARY KEY, at TEXT, scope TEXT, ref_hash TEXT, detail TEXT);
"""


def consent_required() -> bool:
    return os.environ.get("FLATSPLIT_ACCOUNT_CONSENT_REQUIRED", "0") == "1"


def grievance_email() -> str:
    return os.environ.get("FLATSPLIT_GRIEVANCE_EMAIL", "grievance@example.invalid").strip()


def ensure_tables(con=None):
    if con is not None:
        for stmt in TABLES.split(";"):
            if stmt.strip():
                con.execute(stmt)
        return
    with control.tx() as c:
        ensure_tables(c)


def check_consent(consent, adult, policy_version):
    """Raise 400 unless signup carries consent to the current policy and an 18+ confirmation (when enforced)."""
    if consent_required() and not (consent and adult and policy_version == POLICY_VERSION):
        raise HTTPException(400, "Please accept the privacy policy and confirm you are 18 or older")


def store_consent(email, ip, consent, adult, policy_version, con=None):
    """Record consent for `email` (keyed by an email hash, so it works before the user row is confirmed)."""
    if not (consent and adult):
        return
    if con is None:
        with control.tx() as c:
            return store_consent(email, ip, consent, adult, policy_version, c)
    ensure_tables(con)
    control.record_consent(con, email, None, policy_version or POLICY_VERSION, adult, ip)


# ---------- export ----------

def _rows(con, sql, args=()):
    return [dict(r) for r in con.execute(sql, args)]


def build_export(tenant_id, person_id, is_owner, email):
    """The data as {name: [rows]}. Runs inside tenancy.use(tenant_id)."""
    with tenancy.use(tenant_id), db.tx() as con:
        if is_owner:
            data = {
                "people": _rows(con, "SELECT id, name, is_owner, active, email FROM people"),
                "expenses": _rows(con, "SELECT * FROM expenses"),
                "parts": _rows(con, "SELECT * FROM parts"),
                "allocations": _rows(con, "SELECT * FROM allocations"),
                "payments": _rows(con, "SELECT * FROM payments"),
            }
        else:
            data = {
                "people": _rows(con, "SELECT id, name, is_owner, active, email FROM people WHERE id=?", (person_id,)),
                "allocations": _rows(con, "SELECT * FROM allocations WHERE person_id=?", (person_id,)),
                "payments": _rows(con, "SELECT * FROM payments WHERE person_id=?", (person_id,)),
                "parts": _rows(con, "SELECT p.* FROM parts p JOIN allocations a ON a.part_id=p.id WHERE a.person_id=?",
                               (person_id,)),
                "expenses": _rows(con, "SELECT DISTINCT e.id, e.merchant, e.category, e.occurred_at, e.total, e.status,"
                                       " e.note, e.created_at FROM expenses e JOIN parts p ON p.expense_id=e.id"
                                       " JOIN allocations a ON a.part_id=p.id WHERE a.person_id=?", (person_id,)),
            }
    with control.tx() as con:
        u = control.get_user_by_email(con, email)
        ensure = con.execute("SELECT name FROM sqlite_master WHERE name='consents'").fetchone()
        consents = _rows(con, "SELECT policy_version, adult, at FROM consents WHERE email_hash=?",
                         (control.sha(control.norm_email(email)),)) if ensure else []
    data["account"] = [{"email": email, "created": u["created"] if u else None,
                        "scope": "household" if is_owner else "member"}]
    data["consents"] = consents
    return data


def export_zip(data) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("data.json", json.dumps(data, indent=1, default=str))
        for name, rows in data.items():
            out = io.StringIO()
            cols = sorted({k for r in rows for k in r})
            w = csv.DictWriter(out, fieldnames=cols)
            w.writeheader()
            for r in rows:
                w.writerow({k: _csv_safe(v) for k, v in r.items()})
            z.writestr(f"{name}.csv", out.getvalue())
    return buf.getvalue()


def _csv_safe(v):
    """Stop a spreadsheet from running =cmd or +cmd from a merchant or note when the owner opens the CSV."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


# ---------- delete ----------

def purge_due() -> int:
    """Hard-delete every request whose grace period ended. Returns how many were purged."""
    ensure_tables()
    with control.tx() as con:
        due = [dict(r) for r in control.due_deletions(con)]
    n = 0
    done = set()
    for d in due:
        if d["user_id"] in done:
            continue
        try:
            if d["scope"] == "household":
                _purge_household(d["tenant_id"], d["user_id"])
            else:
                _purge_member(d["user_id"], d["tenant_id"])
            n += 1
        except (sqlite3.Error, OSError):
            continue  # try again next run
    return n


_last_purge = 0.0


def maybe_purge(interval=3600.0) -> int:
    """purge_due() at most once per interval per process (it runs from account calls; cron runs it daily too)."""
    global _last_purge
    now = time.monotonic()
    if _last_purge and now - _last_purge < interval:
        return 0
    _last_purge = now
    return purge_due()


def _remove_tenant_files(tid):
    base = tenancy.tenant_db(tid)
    for suffix in ("", "-wal", "-shm", "-journal"):
        p = base.with_name(base.name + suffix)
        if p.exists():
            p.unlink()
    for p in (config.TENANTS_DIR / f"{tid}.lock",):
        if p.exists():
            p.unlink()
    shutil.rmtree(config.TENANTS_DIR / f"{tid}-tokens", ignore_errors=True)
    for p in (config.DATA_DIR / "premigrate").glob(f"{tid}-*"):  # pre-migration snapshots hold the same data
        p.unlink(missing_ok=True)


def _purge_household(tid, requester):
    with control.tx() as con:
        counts = control.hard_delete_household(con, tid)
        control.log_deletion(con, "household", tid, **counts)
    tenancy.mark_deleted(tid)  # db.connect refuses this tenant from now on, so nothing re-creates its file
    _remove_tenant_files(tid)


def _purge_member(uid, tid):
    """A member leaves: their login goes; their person row stays as 'Former member' so the household's shares still add up."""
    with control.tx() as con:
        m = con.execute("SELECT person_id FROM memberships WHERE user_id=? AND tenant_id=?", (uid, tid)).fetchone()
    if m and tenancy.tenant_db(tid).exists():
        with tenancy.use(tid), db.tx() as t:
            t.execute("UPDATE people SET name=?, email=NULL, pin_hash=NULL, active=0 WHERE id=? AND is_owner=0",
                      (f"{FORMER_MEMBER} {m['person_id']}", m["person_id"]))
    with control.tx() as con:
        control.hard_delete_user(con, uid)
        control.log_deletion(con, "account", uid, users=1)


# ---------- privacy page ----------

def privacy_text() -> str:
    p = config.ROOT / "docs" / "PRIVACY.md"
    txt = p.read_text(encoding="utf-8")
    mail = grievance_email()
    txt = txt.replace("[privacy@your-domain]", mail)
    txt = re.sub(r"Grievance Officer: \[name\], \[email\]", f"Grievance Officer: the founder, {mail}", txt)
    txt += ("\n\n## Deleted data and backups\n\nWhen a deletion completes we remove your live data and any "
            "pre-update snapshots at once. Encrypted backups that still contain it age out and are deleted within 30 days.")
    txt += (f"\n\n## Grievances\n\nWrite to {mail} about any privacy complaint or request (access, correction, "
            f"erasure, withdrawing consent). We reply within 7 days and resolve within the 90 days the DPDP Rules allow.\n"
            f"Policy version: {POLICY_VERSION}\n")
    return txt


# ---------- routes ----------

class ConsentIn(BaseModel):
    policy_version: str
    adult: bool


class DeleteIn(BaseModel):
    scope: str = "account"  # account | household
    confirm_email: str


def make_router():
    r = APIRouter(prefix="/api/account")

    def me(request: Request):
        a = getattr(request.state, "auth", None)
        if not a:
            raise HTTPException(401, "login required")
        ensure_tables()  # cheap CREATE IF NOT EXISTS; the purge itself is throttled
        maybe_purge()
        return a

    @r.get("/status")
    def status(a=Depends(me)):
        with control.tx() as con:
            d = control.pending_deletion(con, a["user_id"])
            c = control.latest_consent(con, a["email"])
        return {"email": a["email"], "role": a["role"], "policy_version": POLICY_VERSION,
                "consent": {"policy_version": c["policy_version"], "at": c["at"]} if c else None,
                "deletion": {"scope": d["scope"], "purge_after": d["purge_after"]} if d else None,
                "grievance_email": grievance_email()}

    @r.post("/consent")
    def consent(body: ConsentIn, request: Request, a=Depends(me)):
        from .auth import client_addr
        if not body.adult:
            raise HTTPException(400, "You must be 18 or older to use FlatSplit")
        with control.tx() as con:
            control.record_consent(con, a["email"], a["user_id"], body.policy_version, True, client_addr(request))
        return {"ok": True}

    @r.get("/export")
    def export(request: Request, a=Depends(me)):
        with control.tx() as con:
            if not control.hit(con, f"export:{a['user_id']}", 86400, EXPORTS_PER_DAY):
                raise HTTPException(429, "You can export your data 3 times a day. Try again tomorrow.")
        data = build_export(a["tenant_id"], a["person_id"], a["role"] == "owner", a["email"])
        return Response(export_zip(data), media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="flatsplit-export.zip"'})

    @r.post("/delete")
    def delete(body: DeleteIn, a=Depends(me)):
        if control.norm_email(body.confirm_email) != control.norm_email(a["email"]):
            raise HTTPException(400, "Type your account email to confirm")
        if body.scope not in ("account", "household"):
            raise HTTPException(400, "scope must be account or household")
        owner = a["role"] == "owner"
        if body.scope == "household" and not owner:
            raise HTTPException(403, "Only the household owner can delete the household")
        if body.scope == "account" and owner:
            raise HTTPException(409, "You own this household. Delete the household, or ask a flatmate to take over first.")
        with control.tx() as con:
            due = control.request_deletion(con, a["user_id"], a["tenant_id"], body.scope, GRACE_DAYS)
        return {"ok": True, "scope": body.scope, "purge_after": due, "grace_days": GRACE_DAYS}

    @r.delete("/delete")
    def cancel(a=Depends(me)):
        with control.tx() as con:
            n = control.cancel_deletion(con, a["user_id"])
        if not n:
            raise HTTPException(404, "No deletion is pending")
        return {"ok": True}

    return r


if __name__ == "__main__":
    if sys.argv[1:] == ["purge"]:
        control.init()
        print(f"purged {purge_due()}")
    else:
        print("usage: python -m app.account_api purge")
