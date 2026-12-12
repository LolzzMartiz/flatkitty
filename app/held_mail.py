"""Forwarding setup and held mail (Lane Q).

1. Gmail forwarding confirmation. Gmail will not forward until the owner confirms the address with a link/code that
   Google mails (from forwarding-noreply@google.com) to the household's forwarding address. /inbound recognises that
   mail (detect()), keeps only its https google.com link and code (store()), and the setup screen shows them
   (GET /api/forwarding/confirmations). The link is never fetched by the server: the owner clicks it.
2. Held mail. Mail held as 'unverified' in inbound_queue is listed (GET /api/held-mail); the owner can approve one
   (books it once, as an owner action, no sender check; audited) or discard it (payload deleted).

Tables `forwarding_confirmations` and `held_mail_audit` are created in the tenant DB by ensure() on first use
(not in db.py).
"""
import json
import re
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException
from email.utils import parseaddr

from . import db, ledger

GOOGLE_SENDER = "forwarding-noreply@google.com"
_LINK = re.compile(r"https://[A-Za-z0-9.-]*google\.com/[^\s\"'<>)\]]+")
_CODE = re.compile(r"(?:confirmation\s+code|code)\s*(?:is|:)?\s*[:\-]?\s*(\d{6,12})", re.I)
_FOR = re.compile(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+)\s+(?:has requested|requested|wants)", re.I)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS forwarding_confirmations(
    id INTEGER PRIMARY KEY, received_at TEXT, requester TEXT, code TEXT, link TEXT, dismissed INT DEFAULT 0,
    relay_verified INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS held_mail_audit(
    id INTEGER PRIMARY KEY, at TEXT, action TEXT, msg_id TEXT, actor TEXT, detail TEXT);
"""


def ensure(con):
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN"
                                      " ('forwarding_confirmations','held_mail_audit')")}
    if len(have) < 2:
        for stmt in _SCHEMA.split(";"):
            if stmt.strip():
                con.execute(stmt)


def _safe_link(url):
    u = urlparse(url)
    host = u.hostname or ""
    return url if u.scheme == "https" and (host == "google.com" or host.endswith(".google.com")) else None


def detect(parsed):
    """{'code','link','requester'} when this is Gmail's forwarding-confirmation mail, else None."""
    if parseaddr(parsed.get("sender", ""))[1].lower() != GOOGLE_SENDER:
        return None
    text = (parsed.get("text") or "") + "\n" + (parsed.get("html") or "")
    code = _CODE.search(text)
    link = next((m.group(0).rstrip(".,") for m in _LINK.finditer(text) if _safe_link(m.group(0).rstrip(".,"))), None)
    if not (code or link):
        return None
    who = _FOR.search(parsed.get("text") or "")
    return {"code": code.group(1) if code else "", "link": link or "", "requester": who.group(1) if who else ""}


def store(con, info, auth):
    ensure(con)
    verified = any(d.lower() == "google.com" or d.lower().endswith(".google.com") for d in (auth or {}).get("verified", []))
    con.execute("INSERT INTO forwarding_confirmations(received_at, requester, code, link, relay_verified) VALUES(?,?,?,?,?)",
                (ledger.now(), info["requester"][:200], info["code"], info["link"][:2000], int(verified)))


def _audit(con, action, msg_id, actor, detail=""):
    ensure(con)
    con.execute("INSERT INTO held_mail_audit(at, action, msg_id, actor, detail) VALUES(?,?,?,?,?)",
                (ledger.now(), action, msg_id, actor, detail[:300]))


def list_held(con):
    rows = con.execute("SELECT q.msg_id, q.received_at, q.detail, e.sender, e.subject FROM inbound_queue q"
                       " LEFT JOIN emails e ON e.msg_id=q.msg_id WHERE q.status='unverified' ORDER BY q.received_at DESC"
                       " LIMIT 200").fetchall()
    return [{"msg_id": r["msg_id"], "received_at": r["received_at"], "reason": r["detail"], "sender": r["sender"],
             "subject": r["subject"]} for r in rows]


def approve(con, msg_id, actor):
    """Prepare one held mail for booking, skipping the sender check (the owner vouches for it). The delete is left
    uncommitted so a failed booking rolls back and the mail stays held."""
    from . import inbound  # late: inbound imports this module
    row = con.execute("SELECT payload FROM inbound_queue WHERE msg_id=? AND status='unverified'", (msg_id,)).fetchone()
    if not row:
        raise HTTPException(404, "no such held mail (it may have been approved, discarded or expired)")
    msg = inbound._unqueue_payload(row["payload"])
    msg["auth"] = None  # the same trust as the household's own mailbox, for this one message
    msg["owner_approved"] = True
    con.execute("DELETE FROM emails WHERE msg_id=? AND status='unverified'", (msg_id,))
    con.execute("DELETE FROM inbound_queue WHERE msg_id=?", (msg_id,))
    _audit(con, "approve", msg_id, actor)
    return msg  # NOT committed: the caller books it and commits, or rolls everything back


def discard(con, msg_id, actor):
    n = con.execute("DELETE FROM inbound_queue WHERE msg_id=? AND status='unverified'", (msg_id,)).rowcount
    if not n:
        raise HTTPException(404, "no such held mail")
    _audit(con, "discard", msg_id, actor)


def make_router(owner_dep):
    r = APIRouter()

    def who(me):
        return str(me.get("email") or me.get("name") or me.get("id"))

    @r.get("/api/forwarding/confirmations")
    def confirmations(_=Depends(owner_dep)):
        with db.tx() as con:
            ensure(con)
            rows = con.execute("SELECT id, received_at, requester, code, link, relay_verified FROM forwarding_confirmations"
                               " WHERE dismissed=0 ORDER BY id DESC LIMIT 5").fetchall()
        return {"confirmations": [dict(x) for x in rows]}

    @r.post("/api/forwarding/confirmations/{cid}/dismiss")
    def dismiss(cid: int, _=Depends(owner_dep)):
        with db.tx() as con:
            ensure(con)
            con.execute("UPDATE forwarding_confirmations SET dismissed=1 WHERE id=?", (cid,))
        return {"ok": True}

    @r.get("/api/held-mail")
    def held(_=Depends(owner_dep)):
        with db.tx() as con:
            return {"held": list_held(con)}

    @r.post("/api/held-mail/{msg_id}/approve")
    def do_approve(msg_id: str, me=Depends(owner_dep)):
        from . import inbound
        con = db.connect()
        try:
            msg = approve(con, msg_id, who(me))
            res = inbound.process(msg, use_llm=False, con=con)  # commits the delete together with the booking
            con.commit()
            return res
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    @r.post("/api/held-mail/{msg_id}/discard")
    def do_discard(msg_id: str, me=Depends(owner_dep)):
        with db.tx() as con:
            discard(con, msg_id, who(me))
        return {"ok": True}

    return r
