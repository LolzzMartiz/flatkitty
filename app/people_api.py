"""Household management (B01, F02): the owner adds, renames, deactivates and invites flatmates, and sees the
household's private forwarding address for receipts. No names are built into the code."""
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from . import config, control, db, ledger, mailer, tenancy
from . import modules as modules_mod

EMAIL_RE = re.compile(r"^[^@\s<>]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")


def clean_name(name):
    n = " ".join((name or "").split())[:30]
    if not n:
        raise HTTPException(400, "Type a name")
    return n


def clean_email(email):
    e = control.norm_email(email)
    if e and not EMAIL_RE.fullmatch(e):
        raise HTTPException(400, "That email address doesn't look right")
    return e or None


def inbound_address(token):
    return f"{token}@{config.INBOUND_DOMAIN}"


class PersonIn(BaseModel):
    name: str
    email: str | None = None
    modules: list[str] | None = None  # narrow the invitee to some of this household's modules


class PersonPatch(BaseModel):
    name: str | None = None
    email: str | None = None
    active: bool | None = None


def _person_out(con, pid):
    r = con.execute("SELECT id, name, is_owner, COALESCE(guest,0) guest, color, active, email FROM people WHERE id=?",
                    (pid,)).fetchone()
    return dict(r) if r else None


def make_router(owner_dep, member_dep):
    r = APIRouter()

    @r.get("/api/household")
    def household(request: Request, me=Depends(member_dep)):
        tid = tenancy.current()
        with db.tx() as con:
            ppl = [dict(x) for x in con.execute(
                "SELECT id, name, is_owner, COALESCE(guest,0) guest, color, active, email FROM people"
                " WHERE COALESCE(guest,0)=0 ORDER BY is_owner DESC, id")]
        out = {"people": ppl if me["is_owner"] else [{k: p[k] for k in ("id", "name", "color", "is_owner")}
                                                    for p in ppl if p["active"]]}
        with db.tx() as con:
            out["member_expense_approval"] = db.setting(con, "member_expense_approval") == "1"
        if tid:
            with control.tx() as c:
                t = c.execute("SELECT name, inbound_token FROM tenants WHERE id=?", (tid,)).fetchone()
            out["name"] = t["name"] if t else ""
            if me["is_owner"] and t:
                out["inbound_address"] = inbound_address(t["inbound_token"])
                out["inbound_url"] = f"{config.PUBLIC_URL}/inbound/{t['inbound_token']}" if config.PUBLIC_URL else \
                    f"/inbound/{t['inbound_token']}"
        return out

    @r.post("/api/people")
    def add_person(body: PersonIn, me=Depends(owner_dep)):
        name, email = clean_name(body.name), clean_email(body.email)
        if body.modules is not None and tenancy.current():  # refuse before anything is created
            with control.tx() as c:
                modules_mod.membership_modules(body.modules, modules_mod.tenant_entitlements(c, tenancy.current())["modules"])
        with db.tx() as con:
            if con.execute("SELECT 1 FROM people WHERE lower(name)=lower(?) AND active=1", (name,)).fetchone():
                raise HTTPException(409, "Someone in this household already has that name")
            prior = con.execute("SELECT id FROM people WHERE lower(name)=lower(?)", (name,)).fetchone()
            _guard_email(email, prior["id"] if prior else None)  # before any row is written
            n = con.execute("SELECT COUNT(*) FROM people").fetchone()[0]
            old = con.execute("SELECT id FROM people WHERE lower(name)=lower(?)", (name,)).fetchone()
            if old:  # a guest or a deactivated flatmate with this name becomes a full flatmate again
                con.execute("UPDATE people SET active=1, guest=0, email=COALESCE(?, email) WHERE id=?", (email, old["id"]))
                pid = old["id"]
            else:
                pid = con.execute("INSERT INTO people(name, is_owner, color, guest, email) VALUES(?,0,?,0,?)",
                                  (name, config.DEFAULT_COLORS[n % len(config.DEFAULT_COLORS)], email)).lastrowid
            person = _person_out(con, pid)
            people = ledger.people(con)
        if email:
            _invite(email, pid, me["name"], body.modules)
        return {"person": person, "people": people, "invited": bool(email)}

    @r.patch("/api/people/{pid}")
    def edit_person(pid: int, body: PersonPatch, me=Depends(owner_dep)):
        with db.tx() as con:
            p = con.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone()
            if not p:
                raise HTTPException(404, "No such person")
            if body.name is not None:
                name = clean_name(body.name)
                if con.execute("SELECT 1 FROM people WHERE lower(name)=lower(?) AND id<>?", (name, pid)).fetchone():
                    raise HTTPException(409, "Someone in this household already has that name")
                con.execute("UPDATE people SET name=? WHERE id=?", (name, pid))
            if body.active is not None:
                if p["is_owner"] and not body.active:
                    raise HTTPException(400, "The owner can't be removed")
                if not body.active and p["active"]:
                    # removing someone with a balance would hide the debt. Settle up first; their history
                    # (charges, payments, change log) is kept either way.
                    net = ledger.person_net(con, pid)
                    out = (ledger.balances(con).get(pid) or {}).get("outstanding", 0)
                    if net or out:
                        owed = net or out
                        who = f"{p['name']} owes ₹{owed / 100:,.2f}" if owed > 0 else \
                            f"{p['name']} is owed ₹{-owed / 100:,.2f}"
                        raise HTTPException(409, f"{who}. Settle up before removing them.")
                con.execute("UPDATE people SET active=? WHERE id=?", (int(body.active), pid))
            new_email = None
            if body.email is not None:
                new_email = clean_email(body.email)
                if new_email != p["email"]:
                    _guard_email(new_email, pid)
                con.execute("UPDATE people SET email=? WHERE id=?", (new_email, pid))
            person = _person_out(con, pid)
        if body.active is False or (new_email != p["email"] and body.email is not None and not p["is_owner"]):
            _drop_member(pid)  # a removed flatmate, or one whose address changed, loses the old access at once
        if new_email and new_email != p["email"] and not p["is_owner"] and body.active is not False:
            _invite(new_email, pid, me["name"])
        return {"person": person}

    @r.post("/api/household/inbound/rotate")
    def rotate(_=Depends(owner_dep)):
        with control.tx() as c:
            tok = control.rotate_inbound_token(c, tenancy.current())
        return {"inbound_address": inbound_address(tok)}

    return r


def _guard_email(email, pid):
    """409 if this address already belongs to a different person in this household (e.g. the owner's own email):
    add_membership is INSERT OR REPLACE and would silently overwrite that membership."""
    tid = tenancy.current()
    if not tid or not email:
        return
    with control.tx() as c:
        user = control.get_user_by_email(c, email)
        m = c.execute("SELECT person_id FROM memberships WHERE user_id=? AND tenant_id=?",
                      (user["id"], tid)).fetchone() if user else None
    if m and m["person_id"] != pid:
        raise HTTPException(409, "That email already belongs to someone in this household")


def _invite(email, pid, inviter, modules=None):
    """modules: optional subset of this household's modules for the invitee. Asking for one the household doesn't
    have is a 403: an owner can never grant more than the household holds."""
    tid = tenancy.current()
    if not tid:
        return
    with control.tx() as c:
        mods = modules_mod.membership_modules(modules, modules_mod.tenant_entitlements(c, tid)["modules"])
        user = control.get_user_by_email(c, email)
        if user and user["verified"]:  # a proven inbox with an account: join now
            control.add_membership(c, user["id"], tid, pid, "member", modules=mods)
        else:  # new, or registered but unverified (anyone could have typed the address): pending until the OTP is verified
            control.add_invite(c, email, tid, pid, modules=mods)
        t = c.execute("SELECT name FROM tenants WHERE id=?", (tid,)).fetchone()
    mailer.send(email, "You're invited to a FlatSplit household",
                f"{inviter} added you to '{t['name'] if t else 'their household'}' on FlatSplit.\n\n"
                f"Sign in with this email address (a one-time code is sent to it): {config.PUBLIC_URL or '/'}\n")


def _drop_member(pid):
    tid = tenancy.current()
    if not tid:
        return
    with control.tx() as c:
        users = [r[0] for r in c.execute("SELECT user_id FROM memberships WHERE tenant_id=? AND person_id=?", (tid, pid))]
        c.execute("DELETE FROM memberships WHERE tenant_id=? AND person_id=?", (tid, pid))
        c.execute("DELETE FROM invites WHERE tenant_id=? AND person_id=?", (tid, pid))
        for u in users:
            c.execute("UPDATE sessions SET revoked=1 WHERE user_id=? AND tenant_id=?", (u, tid))
            c.execute("DELETE FROM passkeys WHERE user_id=? AND tenant_id=?", (u, tid))
            c.execute("DELETE FROM passkey_challenges WHERE user_id=? AND tenant_id=?", (u, tid))
