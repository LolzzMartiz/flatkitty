"""Inbound mail forwarding (P1 ingest without Gmail OAuth, F05/B02).

Each household has a secret forwarding address, <token>@INBOUND_DOMAIN. Cloudflare Email Routing (catch-all to an
Email Worker) or any mail-to-webhook relay POSTs each message here:

    POST /inbound/<token>            body: the raw RFC 822 message (message/rfc822 or text/plain)
    POST /inbound                    JSON {"to": "<token>@domain", "raw": "<RFC 822>"}  (token from the address)
                                     or JSON {"to", "from", "subject", "text", "html", "date"} (already parsed)

Relay authentication. The relay signs every request with INBOUND_SECRET (HMAC-SHA256):

    X-FS-Timestamp      unix seconds; refused when more than INBOUND_SIG_MAX_SKEW (300 s) away from now
    X-FS-Nonce          16-64 chars [A-Za-z0-9_-]; each nonce is accepted once (replay protection, kept 24 h)
    X-FS-Envelope-From  the SMTP envelope sender (MAIL FROM) the relay saw
    X-FS-Auth           the relay's own Authentication-Results value (SPF/DKIM/DMARC verdicts), unfolded
    X-FS-Signature      hex HMAC over "v1\n<ts>\n<nonce>\n<path>\n<envelope>\n<auth>\n<sha256(body) hex>"

The "From:" line inside a hand-forwarded body is never proof of who sent the mail: app/ingest_guard.py decides from
the signed verdict whether the mail may be booked; anything else is stored as "unverified" (kept in inbound_queue
with status 'unverified', never auto-booked). The message goes through the same parsers as the Gmail sync
(sync.ingest). Rules run inline; an email that needs the LLM is queued for the worker (app/worker.py) and the call
answers 202.
"""
import email
import email.policy
import hashlib
import hmac
import json
import re
import time
from datetime import datetime
from email.utils import parseaddr, parsedate_to_datetime

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import ai, config, control, db, docs, extract, held_mail, ingest_guard, ledger, quota, sync, tenancy

router = APIRouter()
ACCOUNT = "forwarded"
MAX_BYTES = int(config.env("INBOUND_MAX_BYTES", str(5 * 1024 * 1024)))
PER_TOKEN_PER_HOUR = int(config.env("INBOUND_PER_HOUR", "300"))
SECRET = config.env("INBOUND_SECRET", "")
SIG_MAX_SKEW = int(config.env("INBOUND_SIG_MAX_SKEW", "300"))
NONCE_TTL = 86400
NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def require_secret():
    """SaaS mode only: the web process refuses to start without INBOUND_SECRET, so /inbound is never token-only."""
    if config.MODE != "single":
        if not SECRET:
            raise RuntimeError("INBOUND_SECRET is not set. In SaaS mode the inbound mail endpoint requires a relay secret; "
                               "set INBOUND_SECRET (for example `openssl rand -hex 24`) in .env, and the same value in the "
                               "Cloudflare email worker.")
        if SECRET.lower().startswith("change-me") or len(SECRET) < 24:
            raise RuntimeError("INBOUND_SECRET is a placeholder or shorter than 24 characters. Generate a real one "
                               "(for example `openssl rand -hex 24`) and set it in .env and in the Cloudflare email worker.")


# "---------- Forwarded message ---------" (Gmail), "Begin forwarded message:" (Apple Mail), "-----Original Message-----"
# (Outlook). The header block after the marker names the real sender, subject and date.
FWD_MARK = re.compile(r"^-{2,}\s*Forwarded message\s*-{2,}\s*$|^Begin forwarded message:\s*$|^-{2,}\s*Original Message\s*-{2,}\s*$",
                      re.I | re.M)
FWD_HEADER = re.compile(r"^\s*[>*]?\s*(From|Subject|Date|Sent|To|Cc)\s*:\s*\**\s*(.*?)\s*$", re.I)


class NeedsLLM(Exception):
    """Raised through extract() when the rules found nothing and the email needs the model (handled by the worker)."""


# ---------- parsing ----------

MAX_HEADER_BYTES = int(config.env("INBOUND_MAX_HEADER_BYTES", str(64 * 1024)))
MAX_PARTS = int(config.env("INBOUND_MAX_PARTS", "200"))
_PART_HDR = re.compile(rb"^content-type:", re.I | re.M)


def _check_complexity(raw: bytes):
    """The stdlib MIME parser is quadratic on hostile input (thousands of parts) and recursive on nesting. Refuse
    such a message with a 4xx before it is parsed: a huge header block, or more parts than any real mail has."""
    ends = [p for p in (raw.find(b"\r\n\r\n"), raw.find(b"\n\n")) if p >= 0]  # relayed mail is CRLF
    end = min(ends) if ends else len(raw)
    if end > MAX_HEADER_BYTES:
        raise HTTPException(413, "message headers too large")
    if len(_PART_HDR.findall(raw, 0, len(raw))) > MAX_PARTS:
        raise HTTPException(413, "message has too many parts")


def parse_raw(raw: bytes) -> dict:
    """RFC 822 bytes -> the dict shape gmail_client.get_message returns, plus attachment bytes.
    Raises HTTPException 4xx for a message too complex to parse safely."""
    _check_complexity(raw)
    try:
        m = email.message_from_bytes(raw, policy=email.policy.default)
        return _extract_parts(m)
    except RecursionError:
        raise HTTPException(400, "message nested too deeply")


def _extract_parts(m) -> dict:
    texts, htmls, atts = [], [], []
    for n, part in enumerate(m.walk()):
        if n > MAX_PARTS:
            raise HTTPException(413, "message has too many parts")
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        fname = part.get_filename()
        if fname or part.get_content_disposition() == "attachment":
            try:
                data = part.get_payload(decode=True) or b""
            except Exception:
                data = b""
            atts.append({"filename": fname or "attachment", "mime": ctype, "size": len(data), "data": data})
            continue
        if ctype in ("text/plain", "text/html"):
            try:
                body = part.get_content()
            except Exception:
                body = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
            (texts if ctype == "text/plain" else htmls).append(body)
    return {"sender": str(m.get("From", "")), "subject": str(m.get("Subject", "")), "date": str(m.get("Date", "")),
            "message_id": str(m.get("Message-ID", "")), "text": "\n".join(texts), "html": "\n".join(htmls),
            "attachments": atts}


def _ms(date_str):
    d = None
    try:
        d = parsedate_to_datetime(date_str)
    except (TypeError, ValueError, IndexError):
        d = None
    if d is None:
        for fmt in ("%a, %b %d, %Y at %I:%M %p", "%a, %d %b %Y at %H:%M", "%d %B %Y at %H:%M", "%A, %B %d, %Y %I:%M %p"):
            try:
                d = datetime.strptime((date_str or "").strip(), fmt)
                break
            except ValueError:
                continue
    if d is None:
        return int(datetime.now(ledger.APP_TZ).timestamp() * 1000)
    if d.tzinfo is None:
        d = d.replace(tzinfo=ledger.APP_TZ)
    return int(d.timestamp() * 1000)


def unwrap_forwarded(m: dict) -> dict:
    """A message forwarded by hand carries the original sender, subject and date in a header block inside the body.
    Use them, and the text after that block, so the parsers see the merchant's or bank's email as it was sent.
    Auto-forwarded mail (a mail filter) keeps the original headers and has no such block: returned unchanged."""
    text = m.get("text") or ""
    if not text.strip() and m.get("html"):
        text = extract.email_text({"text": "", "html": m["html"], "sender": m.get("sender", ""), "subject": m.get("subject", "")})
    mark = FWD_MARK.search(text)
    if not mark:
        return m
    lines = text[mark.end():].lstrip("\n").splitlines()
    hdr, i = {}, 0
    while i < len(lines) and i < 12:
        h = FWD_HEADER.match(lines[i])
        if h:
            hdr.setdefault(h.group(1).lower(), h.group(2).strip("* "))
            i += 1
        elif not lines[i].strip() and hdr:
            i += 1
            break
        elif not lines[i].strip():
            i += 1
        else:
            break
    if "from" not in hdr:
        return m
    out = dict(m)
    out["sender"] = hdr["from"]
    out["subject"] = hdr.get("subject", m.get("subject", ""))
    out["date"] = hdr.get("date") or hdr.get("sent") or m.get("date", "")
    out["text"] = "\n".join(lines[i:])
    out["html"] = ""  # the outer HTML is the forwarder's wrapper
    out["forwarded_by"] = m.get("sender", "")
    out["unwrapped"] = True
    out["outer_message_id"] = m.get("message_id", "")
    out["message_id"] = ""  # the outer id is the forwarder's mail, not the original's
    return out


def to_msg(parsed: dict, auth=None) -> dict:
    """auth: the relay's verified Authentication-Results (ingest_guard.parse_auth_results), or None for no verdict
    (then nothing from a bank, and no hand-forward, is booked)."""
    p = unwrap_forwarded(parsed)
    key = (p.get("outer_message_id") or p.get("message_id")
           or f"{p['sender']}|{p['subject']}|{p.get('date')}|{(p.get('text') or '')[:4000]}")
    return {"id": "fwd-" + hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:24],
            "internal_ms": _ms(p.get("date", "")), "sender": p["sender"], "subject": p["subject"],
            "text": p.get("text", ""), "html": p.get("html", ""), "labels": [],
            "message_id": p.get("message_id", ""), "outer_message_id": p.get("outer_message_id", ""),
            "unwrapped": bool(p.get("unwrapped")), "forwarded_by": p.get("forwarded_by", ""),
            "channel": "forward", "auth": auth if auth is not None else {"verified": [], "relay": "none"},
            "attachments": [{k: a[k] for k in ("filename", "mime", "size")} for a in p.get("attachments", [])],
            "_files": p.get("attachments", [])}


def attachment_reader(msg):
    """The PDF text of a forwarded email's attachments (text layer; OCR only if that extra is installed)."""
    def read():
        chunks, log = [], []
        for a in msg.get("_files", [])[:docs.MAX_FILES]:
            name, mime = a["filename"], (a["mime"] or "").lower()
            if not (name.lower().endswith(".pdf") or "pdf" in mime) or not a["data"] or a["size"] > docs.MAX_BYTES:
                continue
            try:
                text, method = docs.pdf_text(a["data"])
            except Exception as e:
                log.append(f"{name}:failed ({type(e).__name__})")
                continue
            text = re.sub(r"[ \t]+", " ", text or "").strip()
            if text:
                chunks.append(f"--- attachment: {name} ({method}) ---\n{text}")
                log.append(f"{name}:{method}")
        return "\n\n".join(chunks)[:docs.MAX_CHARS], log
    return read


# ---------- processing ----------

def _queue(con, msg, reason, status="queued"):
    """status 'queued': waiting for the worker. 'unverified': held for the owner, never drained or auto-booked."""
    stored = {k: v for k, v in msg.items() if k != "_files"}
    stored["_files"] = [{**a, "data": a["data"].hex()} for a in msg.get("_files", []) if a.get("size", 0) <= docs.MAX_BYTES]
    con.execute("INSERT INTO inbound_queue(msg_id, payload, received_at, status, attempts, detail) VALUES(?,?,?,?,0,?)"
                " ON CONFLICT(msg_id) DO UPDATE SET status=excluded.status, detail=excluded.detail",
                (msg["id"], json.dumps(stored), ledger.now(), status, reason[:200]))


def _settle_queue(con, msg, status):
    """After sync.ingest: an unverified mail stays in the queue as 'unverified' (its payload kept for review)."""
    if status == "unverified":
        row = con.execute("SELECT detail FROM emails WHERE msg_id=?", (msg["id"],)).fetchone()
        _queue(con, msg, (row[0] if row else "") or "unverified sender", status="unverified")
    else:
        con.execute("DELETE FROM inbound_queue WHERE msg_id=?", (msg["id"],))


def _unqueue_payload(payload):
    msg = json.loads(payload)
    msg["_files"] = [{**a, "data": bytes.fromhex(a["data"])} for a in msg.get("_files", [])]
    return msg


def _blocked(con, msg):
    """Why this mail will never be read by the model: a copy of one already seen, or a sender that fails the
    authentication check (app/ingest_guard.py). sync.ingest logs those without extracting, so they must neither be
    queued for the worker nor draw on the household's AI budget."""
    meta = ingest_guard.prepare(msg)
    return bool(ingest_guard.find_duplicate(con, meta, msg["id"]) or ingest_guard.untrusted(con, msg))


def process(msg, use_llm=None, log=print, con=None):
    """Ingest one parsed message into the current tenant. Returns {"status": ..., "expense_id"?: ...}.
    use_llm=False: rules only, and emails that need the model are queued (the web request path)."""
    stats = {"created": 0, "ignored": 0, "failed": 0, "amount": 0}
    own = con is None  # a caller-supplied connection carries the caller's open transaction and stays open
    if own:
        con = db.connect()
    try:
        row = con.execute("SELECT status, expense_id FROM emails WHERE msg_id=?", (msg["id"],)).fetchone()
        if row and row["status"] != "error":
            return {"status": "duplicate", "expense_id": row["expense_id"], "msg_id": msg["id"]}
        if not use_llm and msg.get("_files") and not _blocked(con, msg):  # PDF parsing is CPU-heavy: never inside the web request, always the worker
            _queue(con, msg, "attachments are read by the worker")
            con.commit()
            return {"status": "queued", "msg_id": msg["id"]}
        if use_llm:
            try:
                reader = ai.resolve(con)
            except RuntimeError as e:
                reader = e
        else:
            reader = NeedsLLM() if db.setting(con, "ai_provider") != "off" else None
        try:
            status = sync.ingest(con, msg, msg["id"], ACCOUNT, reader, attachment_reader(msg), stats, log)
        except NeedsLLM:
            con.rollback()
            _queue(con, msg, "waiting for the local model")
            con.commit()
            return {"status": "queued", "msg_id": msg["id"]}
        _settle_queue(con, msg, status)
        con.commit()
        eid = con.execute("SELECT expense_id FROM emails WHERE msg_id=?", (msg["id"],)).fetchone()[0]
        return {"status": status, "expense_id": eid, "msg_id": msg["id"]}
    finally:
        if own:
            con.close()


def drain_queue(max_items=20, log=print):
    """Worker: read queued emails of the current tenant with the LLM. A timeout is turned into "needs review" by
    extract(); an unreachable model is retried, and after 3 tries the email is saved for review by rules alone."""
    done = 0
    con = db.connect()
    try:
        rows = con.execute("SELECT msg_id, payload, attempts FROM inbound_queue WHERE status='queued'"
                           " ORDER BY received_at LIMIT ?", (max_items,)).fetchall()
    finally:
        con.close()
    tid = tenancy.current()
    for r in rows:
        msg = _unqueue_payload(r["payload"])
        try:
            if tid:
                with db.tx() as c:
                    blocked = _blocked(c, msg)
                if blocked:  # untrusted or duplicate: logged by the rules path, no model call, no budget
                    res = process(msg, use_llm=False, log=log)
                    done += 1
                    log(f"inbound {r['msg_id']}: {res['status']}")
                    continue
            if tid and not quota.charge_llm(tid):  # daily AI budget spent: rules only, saved as "needs review"
                log("inbound: daily AI budget used up, saving for review")
                res = _rules_review(msg, log)
                done += 1
                continue
            res = process(msg, use_llm=True, log=log)
        except ai.LLMDown as e:
            if r["attempts"] + 1 >= 3:
                res = _rules_review(msg, log)
            else:
                with db.tx() as c:
                    c.execute("UPDATE inbound_queue SET attempts=attempts+1, detail=? WHERE msg_id=?", (str(e)[:200], r["msg_id"]))
                continue
        except Exception as e:
            log(f"inbound {r['msg_id']} failed: {type(e).__name__}: {e}")
            with db.tx() as c:
                c.execute("UPDATE inbound_queue SET attempts=attempts+1, detail=?, status=CASE WHEN attempts+1>=5"
                          " THEN 'failed' ELSE status END WHERE msg_id=?", (f"{type(e).__name__}: {e}"[:200], r["msg_id"]))
            continue
        done += 1
        log(f"inbound {r['msg_id']}: {res['status']}")
    return done


def _rules_review(msg, log):
    """The model stayed unreachable: save what the rules can guess, marked for review."""
    stats = {"created": 0, "ignored": 0, "failed": 0, "amount": 0}
    with db.tx() as con:
        status = sync.ingest(con, msg, msg["id"], ACCOUNT, None, attachment_reader(msg), stats, log)
        _settle_queue(con, msg, status)
    return {"status": status}


# ---------- HTTP ----------

def _token_from_address(addr):
    local = parseaddr(addr or "")[1].split("@")[0].lower()
    return local.split("+")[0] if local else ""


async def _read_body(request: Request):
    n = int(request.headers.get("content-length") or 0)
    if n > MAX_BYTES:
        raise HTTPException(413, "message too large")
    body = await request.body()
    if len(body) > MAX_BYTES:
        raise HTTPException(413, "message too large")
    return body


def relay_signature(secret, ts, nonce, path, envelope, auth, body: bytes) -> str:
    canon = "\n".join(["v1", str(ts), nonce, path, envelope, auth, hashlib.sha256(body).hexdigest()])
    return hmac.new(secret.encode(), canon.encode("utf-8", "surrogateescape"), hashlib.sha256).hexdigest()


def _verify_relay(request, body):
    """Check the relay's HMAC and freshness. Returns {"nonce", "auth"}; the nonce is consumed in _handle. Without
    INBOUND_SECRET (single mode only; SaaS refuses to start) the request is accepted with no verdict, so nothing it
    carries from a bank, or by hand-forward, is booked."""
    if not SECRET:
        return {"nonce": None, "auth": {"verified": [], "relay": "unsigned"}}
    h = request.headers
    ts, nonce, sig = h.get("x-fs-timestamp", ""), h.get("x-fs-nonce", ""), h.get("x-fs-signature", "").lower()
    envelope, auth = h.get("x-fs-envelope-from", ""), h.get("x-fs-auth", "")
    if not (ts.isdigit() and NONCE_RE.match(nonce) and sig):
        raise HTTPException(401, "missing relay signature")
    if abs(time.time() - int(ts)) > SIG_MAX_SKEW:
        raise HTTPException(401, "stale relay signature")
    if not hmac.compare_digest(relay_signature(SECRET, ts, nonce, request.url.path, envelope, auth, body), sig):
        raise HTTPException(401, "bad relay signature")
    verdict = ingest_guard.parse_auth_results(auth) if auth else {"verified": [], "relay": "no verdict"}
    verdict["envelope_from"] = envelope[:300]
    return {"nonce": nonce, "auth": verdict}


def _handle(token, parsed, relay=None, nbytes=0):
    relay = relay or {"nonce": None, "auth": None}
    with control.tx() as c:
        if relay["nonce"] and not control.hit(c, f"inbound-nonce:{relay['nonce']}", NONCE_TTL, 1):
            raise HTTPException(409, "replayed request")
        t = control.tenant_by_inbound_token(c, token)
        if not t:
            raise HTTPException(404, "unknown address")
        if not control.hit(c, f"inbound:{t['id']}", 3600, PER_TOKEN_PER_HOUR):
            raise HTTPException(429, "too many messages for this address")
        tid = t["id"]
        quota.charge_inbound(c, tid, nbytes)  # per-tenant mails/day, bytes/day, payload size: 429/413 with a message
    with tenancy.use(tid):
        info = held_mail.detect(parsed)
        with db.tx() as con:
            quota.purge_due(con, tid)
            if info:  # Gmail's forwarding-confirmation mail: shown on the setup screen, never booked or auto-clicked
                held_mail.store(con, info, relay["auth"])
        if info:
            return JSONResponse({"status": "forwarding_confirmation"}, status_code=200)
        msg = to_msg(parsed, relay["auth"])
        res = process(msg, use_llm=False)
    return JSONResponse(res, status_code=202 if res["status"] == "queued" else 200)


def _parsed_from_json(data):
    if data.get("raw"):
        return parse_raw(data["raw"].encode("utf-8", "surrogateescape"))
    return {"sender": data.get("from", ""), "subject": data.get("subject", ""), "date": data.get("date", ""),
            "message_id": data.get("message_id", ""), "text": data.get("text", ""), "html": data.get("html", ""),
            "attachments": []}


def _json(body):
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        raise HTTPException(400, "bad JSON")
    if not isinstance(data, dict):
        raise HTTPException(400, "bad JSON")
    return data


def _token_known(token):
    with control.tx() as c:
        return bool(control.tenant_by_inbound_token(c, token))


def _parse_body(body, is_json, data=None):
    if is_json:
        return _parsed_from_json(data if data is not None else _json(body))
    return parse_raw(body)


@router.post("/inbound/{token}")
async def inbound_token(token: str, request: Request):
    body = await _read_body(request)
    relay = _verify_relay(request, body)
    token = token.lower()
    if not await run_in_threadpool(_token_known, token):  # the cheap lookup first: strangers never reach the parser
        raise HTTPException(404, "unknown address")
    # parsing is CPU work: off the event loop, so one hostile message cannot stall every other request
    parsed = await run_in_threadpool(_parse_body, body, request.headers.get("content-type", "").startswith("application/json"))
    return await run_in_threadpool(_handle, token, parsed, relay, len(body))


@router.post("/inbound")
async def inbound_any(request: Request):
    body = await _read_body(request)
    relay = _verify_relay(request, body)
    data = _json(body) if request.headers.get("content-type", "").startswith("application/json") else {}
    to = data.get("to") or request.headers.get("x-original-to") or request.headers.get("x-envelope-to") or ""
    token = _token_from_address(to)
    if not token:
        raise HTTPException(400, "no recipient address")
    if not await run_in_threadpool(_token_known, token):
        raise HTTPException(404, "unknown address")
    parsed = await run_in_threadpool(_parse_body, body, bool(data), data)
    return await run_in_threadpool(_handle, token, parsed, relay, len(body))
