"""SBI UPI text messages forwarded from the owner's Android phone.

SBI sends no email for UPI debits, so the phone's "SMS to URL Forwarder" app (tech.bogomolov.incomingsmsgateway)
POSTs each matching SMS here, signed with HMAC-SHA256 over the raw body in the X-Signature header:

    SaaS mode:   POST /api/sms/ingest/<token>   per-household token (like /inbound/<token>) and per-household HMAC
                 key, both in the control DB (sms_keys). The owner creates/rotates them with POST /api/household/sms
                 (the key is shown once); DELETE /api/household/sms turns SMS ingest off.
    single mode: POST /api/sms/ingest           key file secrets/sms_hmac_key (0600), home network only.

Only SBI sender headers and messages that end in the "-SBI" trailer and match a known template are kept. For those,
the parsed fields and the raw SMS text are stored in sms_messages; everything else is answered and discarded.
Booking goes through the same path as an email bank alert (money.personal_only -> ledger.create_expense ->
money.record_spend, or money.record_money for money in), with payment method UPI and source "sms".
De-duplication: one row per (Refno, kind), so a phone retry or a replayed request never books twice.

  python -m app.sms --init-secret   (single mode) create secrets/sms_hmac_key (0600) if missing; never prints it
"""
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sys
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from . import config, control, db, extract, ledger, modules, money, tenancy

SECRET_FILE = config.SECRETS_DIR / "sms_hmac_key"

# DLT headers: "<2-letter operator/circle>-<6-char header>" with an optional TRAI category suffix (-S/-T/-P/-G).
# The headers SBI uses for account and UPI alerts. A header alone is not proof (spoofable on some routes), so the
# parser also needs the "-SBI" trailer and a known template.
SBI_HEADERS = ("SBIUPI", "SBIINB", "SBIPSG", "CBSSBI", "SBIBNK", "ATMSBI")
SENDER_RE = re.compile(r"^(?:[A-Z]{2}-)?(?:" + "|".join(SBI_HEADERS) + r")(?:-[STPG])?$", re.I)
TRAILER_RE = re.compile(r"-\s?SBI\.?\s*$", re.I)

AMT = r"(?:Rs\.?\s?|INR\s?|₹\s?)?(?P<amt>\d[\d,]*(?:\.\d{1,2})?)"
ACCT = r"A/?c\s*(?:no\.?\s*)?[X*]*(?P<last4>\d{4})"
DATE = r"(?P<date>\d{1,2}[A-Za-z]{3}\d{2,4})"
REF = r"Ref\s*(?:no\.?)?\s*:?\s*(?P<ref>\d{9,16})"

# "Dear UPI user A/C X1234 debited by 250.00 on date 01Dec26 trf to Some Payee Refno 123456789012 If not u? call ..."
DEBIT_RE = re.compile(ACCT + r"\s+debited\s+(?:by|for|with)\s+" + AMT + r"\s+on\s+(?:date\s+)?" + DATE
                      + r"\s+(?:trf|transfer(?:red)?)\s+to\s+(?P<who>.+?)\s+" + REF, re.I | re.S)
# "Dear SBI UPI User, ur A/cX1234 credited by Rs500 on 01Dec26 by (Ref no 123456789012)"
# "Dear UPI user A/C X1234 credited by 500.00 on date 01Dec26 from Some Name Refno 123456789012"
CREDIT_RE = re.compile(ACCT + r"\s+credited\s+(?:by|for|with)\s+" + AMT + r"\s+on\s+(?:date\s+)?" + DATE
                       + r"\s*(?:(?:by|from|trf from)\s+(?P<who>[^()]*?))?\s*\(?\s*" + REF, re.I | re.S)
# Reversals: "... Refno 123456789012 for Rs 250.00 has been reversed/credited back to your A/C X1234 ..."
REVERSAL_RE = re.compile(r"revers(?:ed|al)|credited back|refunded", re.I)
FAILED_RE = re.compile(r"\b(?:failed|declined|unsuccessful)\b", re.I)
ANY_AMT = re.compile(r"(?:Rs\.?\s?|INR\s?|₹\s?|\bby\s+)(?P<amt>\d[\d,]*(?:\.\d{1,2})?)", re.I)
ANY_REF = re.compile(REF, re.I)
ANY_ACCT = re.compile(ACCT, re.I)
ANY_DATE = re.compile(r"\b" + DATE + r"\b")
MAX_TEXT = 1000
MAX_PAISE = 10**10  # 100 million rupees: anything above is garbage or abuse


class AmountTooLarge(ValueError):
    pass


def _check_amount(a):
    if a > MAX_PAISE:
        raise AmountTooLarge("amount too large")
    return a


def sender_ok(sender: str) -> bool:
    return bool(SENDER_RE.match((sender or "").strip()))


def _date(s: str, received_ms=None) -> str:
    """'28Nov26' -> ISO datetime; the phone's received time of day when it is the same day, else noon."""
    try:
        d = datetime.strptime(s, "%d%b%y" if len(s) <= 7 else "%d%b%Y")
    except ValueError:
        d = None
    local = datetime.now().astimezone().tzinfo
    if received_ms:
        rx = datetime.fromtimestamp(received_ms / 1000, tz=timezone.utc).astimezone()
        if d is None or rx.date() == d.date():
            return rx.isoformat(timespec="minutes")
    if d is None:
        return datetime.now().astimezone().isoformat(timespec="minutes")
    return d.replace(hour=12, tzinfo=local).isoformat(timespec="minutes")


def _who(raw: str) -> str:
    s = re.sub(r"\s+", " ", raw or "").strip(" .,:-()")
    return s[:60]


def parse(text: str, sender: str = "", received_ms=None):
    """An SBI UPI SMS -> dict(kind, direction, amount (paise), occurred_at, counterparty, last4, ref), or None."""
    if not text or len(text) > MAX_TEXT or not TRAILER_RE.search(text.strip()):
        return None
    if sender and not sender_ok(sender):
        return None
    t = re.sub(r"\s+", " ", text).strip()
    if REVERSAL_RE.search(t):
        ref, amt = ANY_REF.search(t), ANY_AMT.search(t)
        if not (ref and amt):
            return None
        _check_amount(extract._paise(amt.group("amt")))
        acct, date = ANY_ACCT.search(t), ANY_DATE.search(t)
        return {"kind": "reversal", "direction": "in", "amount": extract._paise(amt.group("amt")),
                "occurred_at": _date(date.group("date") if date else "", received_ms), "counterparty": "Reversal",
                "last4": acct.group("last4") if acct else "", "ref": ref.group("ref")}
    if FAILED_RE.search(t):
        return None
    for kind, pat, direction in (("debit", DEBIT_RE, "out"), ("credit", CREDIT_RE, "in")):
        m = pat.search(t)
        if not m:
            continue
        amount = _check_amount(extract._paise(m.group("amt")))
        if amount <= 0:
            return None
        return {"kind": kind, "direction": direction, "amount": amount,
                "occurred_at": _date(m.group("date"), received_ms), "counterparty": _who(m.groupdict().get("who") or ""),
                "last4": m.group("last4"), "ref": m.group("ref")}
    return None


def book(con, p, sender, raw_text):
    """Store and book one parsed SMS. Returns 'booked' or 'duplicate'. The caller commits."""
    key = f"sms:{p['ref']}:{p['kind']}"
    if con.execute("SELECT 1 FROM sms_messages WHERE dedup_key=?", (key,)).fetchone():
        return "duplicate"
    if p["kind"] in ("debit", "credit", "reversal") and p["ref"] and re.fullmatch(r"\d{9,16}", str(p["ref"])) and con.execute(  # already booked from a bank statement
            "SELECT 1 FROM txns WHERE msg_id LIKE ?",  # stmt:<ref>:<amount>:<direction>; a reversal is money in
            (f"stmt:{p['ref']}:%:{'out' if p['kind'] == 'debit' else 'in'}",)).fetchone():
        return "duplicate"
    inst = f"SBI A/c •{p['last4']}" if p["last4"] else "SBI A/c"
    eid = tid = None
    if p["kind"] == "debit":
        payee = extract.clean_merchant(p["counterparty"]) if p["counterparty"] else "UPI payment"
        rec = {"kind": "payment_alert", "merchant": payee, "occurred_at": p["occurred_at"], "total": p["amount"],
               "payment_method": "UPI", "instrument": inst, "parts": [], "parser": "rule:sbi_sms",
               "hint": f"UPI {p['counterparty']}"[:120]}
        skip = money.personal_only(con, rec)
        if skip:
            tid = money.record_money(con, skip["money"], msg_id=key, account="sms", source="sms")
        else:
            decided = money.prepare_spend(con, rec)
            eid = ledger.create_expense(con, rec, msg_id=key, account="sms", source="sms")
            tid = money.record_spend(con, eid, rec, decided=decided)
    else:
        name = extract._who(p["counterparty"]) or ("Reversal" if p["kind"] == "reversal" else "UPI credit")
        m = {"direction": "in", "merchant": name, "total": p["amount"], "occurred_at": p["occurred_at"],
             "payment_method": "Refund" if p["kind"] == "reversal" else "UPI", "instrument": inst,
             "summary": "UPI debit reversed" if p["kind"] == "reversal" else f"UPI credit from {name}",
             "hint": "refund reversal" if p["kind"] == "reversal" else f"UPI {p['counterparty']}"}
        if p["kind"] == "reversal":  # cancels the debit it undoes (ledger.cancel_reversed, via money.record_money)
            orig = con.execute("SELECT counterparty FROM sms_messages WHERE refno=? AND kind='debit'", (p["ref"],)).fetchone()
            m.update(effect="reversal", cancels={"total": p["amount"], "last4": p["last4"],
                                                 "merchant": extract.clean_merchant(orig[0]) if orig and orig[0] else ""})
        tid = money.record_money(con, m, msg_id=key, account="sms", source="sms")
    con.execute("INSERT INTO sms_messages(dedup_key, sender, raw_text, kind, direction, amount, occurred_at, counterparty,"
                " account_last4, refno, expense_id, txn_id, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, sender[:20], raw_text[:MAX_TEXT], p["kind"], p["direction"], p["amount"], p["occurred_at"],
                 p["counterparty"], p["last4"], p["ref"], eid, tid, ledger.now()))
    from . import silence
    silence.invalidate()  # a new SMS is activity: the cached silent-source answer is stale
    return "booked"


def ingest(con, sender, text, received_ms=None):
    """'booked' | 'duplicate' | 'ignored'. Nothing is stored for 'ignored'."""
    if not sender_ok(sender):
        return "ignored"
    p = parse(text, sender, received_ms)
    if not p:
        return "ignored"
    return book(con, p, sender, text)


# ---------- auth and network ----------

def load_secret():
    try:
        s = SECRET_FILE.read_text().strip()
    except OSError:
        return None
    return s or None


def init_secret():
    """Create the HMAC key file (0600) if missing. Returns its path; never returns or prints the key."""
    if not SECRET_FILE.exists():
        SECRET_FILE.parent.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(SECRET_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32) + "\n")
    os.chmod(SECRET_FILE, 0o600)
    return SECRET_FILE


def signature_ok(body: bytes, sig: str, secret: str) -> bool:
    if not secret or not sig:
        return False
    want = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, sig.strip().lower())


HOME_NETS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")]
FORWARD_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip", "cf-connecting-ip", "true-client-ip")


def lan_only(client_host, headers) -> bool:
    """The request comes straight from the home network or the host machine: no tunnel, no proxy, no public address."""
    if config.PUBLIC or any(h in headers for h in FORWARD_HEADERS):
        return False
    try:
        ip = ipaddress.ip_address(client_host or "")
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return ip.is_loopback or any(ip in n for n in HOME_NETS)


# ---------- per-household keys (SaaS) ----------

PER_TOKEN_PER_HOUR = int(config.env("SMS_PER_HOUR", "120"))
PER_DAY = int(config.env("SMS_PER_DAY", "500"))
FAIL_PER_HOUR = int(config.env("SMS_FAIL_PER_HOUR", "20"))  # failed token/HMAC attempts per client IP


def rotate_key(c, tenant_id):
    """New token + HMAC key for a household; the old pair stops working at once."""
    tok, sec = secrets.token_hex(16), secrets.token_hex(32)
    c.execute("INSERT INTO sms_keys(tenant_id, token, secret, created) VALUES(?,?,?,?) ON CONFLICT(tenant_id) DO UPDATE"
              " SET token=excluded.token, secret=excluded.secret, created=excluded.created",
              (tenant_id, tok, sec, ledger.now()))
    return tok, sec


def key_for_token(c, token):
    if not token or len(token) < 16:
        return None
    return c.execute("SELECT k.* FROM sms_keys k JOIN tenants t ON t.id=k.tenant_id WHERE k.token=? AND t.status='active'",
                     (token,)).fetchone()


def _payload(body):
    try:
        data = json.loads(body)
        ms = int(data.get("receivedStamp") or data.get("sentStamp") or 0) or None
        if ms is not None and not (946684800000 <= ms <= time.time() * 1000 + 2 * 86400 * 1000):  # 2000 .. +2 days
            raise ValueError("receivedStamp out of range")
        return str(data.get("from") or ""), str(data.get("text") or ""), ms
    except (ValueError, TypeError, AttributeError, OverflowError):
        raise HTTPException(400, "expected JSON with from, text, receivedStamp (milliseconds since 1970)")


async def _body(request):
    if int(request.headers.get("content-length") or 0) > 8192:
        raise HTTPException(413, "too large")
    body = await request.body()
    if len(body) > 8192:
        raise HTTPException(413, "too large")
    return body


def _ingest_tenant(tid, sender, text, received):
    with tenancy.use(tid):
        with db.tx() as con:
            return ingest(con, sender, text, received)


def make_router(owner_dep):
    r = APIRouter()

    @r.post("/api/sms/ingest/{token}")
    async def ingest_token(token: str, request: Request):
        body = await _body(request)
        from .auth import client_ip
        ip_key = f"fail:sms:{client_ip(request)}"
        err = None
        with control.tx() as c:
            if control.count(c, ip_key, 3600) >= FAIL_PER_HOUR:
                err = (429, "too many failed attempts; try again later")
            else:
                k = key_for_token(c, token.lower())
                if not k:
                    control.record(c, ip_key)
                    err = (404, "unknown address")
                elif not signature_ok(body, request.headers.get("x-signature", ""), k["secret"]):
                    control.record(c, ip_key)
                    err = (401, "bad signature")
                elif "sms" not in modules.tenant_entitlements(c, k["tenant_id"])["modules"]:
                    err = (403, "SMS forwarding isn't included in this household's plan")
                elif not control.hit(c, f"sms-day:{k['tenant_id']}", 86400,
                                     (cap := modules.limit(c, k["tenant_id"], "sms", PER_DAY))):
                    err = (429, f"daily limit of {cap} texts reached for this household; try again tomorrow")
                elif not control.hit(c, f"sms:{k['tenant_id']}", 3600, PER_TOKEN_PER_HOUR):
                    err = (429, "too many messages")
                else:
                    tid = k["tenant_id"]
        if err:  # raised after the transaction commits, so the failure count is kept
            raise HTTPException(*err)
        sender, text, received = _payload(body)
        try:
            return {"ok": True, "result": await run_in_threadpool(_ingest_tenant, tid, sender, text, received)}
        except AmountTooLarge:
            raise HTTPException(400, "amount too large")

    @r.post("/api/sms/ingest")
    async def ingest_single(request: Request):
        if config.MODE != "single":
            raise HTTPException(404, "use the household's /api/sms/ingest/<token> address")
        if not request.client or not lan_only(request.client.host, request.headers):
            raise HTTPException(403, "SMS ingest is accepted from the home network only")
        body = await _body(request)
        from .auth import client_ip
        ip_key = f"fail:sms:{client_ip(request)}"
        with control.tx() as c:
            blocked = control.count(c, ip_key, 3600) >= FAIL_PER_HOUR
        if blocked:
            raise HTTPException(429, "too many failed attempts; try again later")
        if not signature_ok(body, request.headers.get("x-signature", ""), load_secret()):
            with control.tx() as c:
                control.record(c, ip_key)
            raise HTTPException(401, "bad signature")
        sender, text, received = _payload(body)

        def run():
            with db.tx() as con:
                return ingest(con, sender, text, received)
        try:
            return {"ok": True, "result": await run_in_threadpool(run)}
        except AmountTooLarge:
            raise HTTPException(400, "amount too large")

    @r.post("/api/household/sms")
    def rotate(_=Depends(owner_dep)):
        """Create or rotate this household's SMS address and HMAC key. The key is returned once, here."""
        with control.tx() as c:
            tok, sec = rotate_key(c, tenancy.current())
        path = f"/api/sms/ingest/{tok}"
        return {"url": f"{config.PUBLIC_URL}{path}" if config.PUBLIC_URL else path, "hmac_key": sec,
                "header": "X-Signature", "algorithm": "hex HMAC-SHA256 of the raw body"}

    @r.delete("/api/household/sms")
    def disable(_=Depends(owner_dep)):
        with control.tx() as c:
                    c.execute("DELETE FROM sms_keys WHERE tenant_id=?", (tenancy.current(),))
        return {"ok": True}

    return r


if __name__ == "__main__":
    if "--init-secret" in sys.argv:
        print(f"HMAC key file: {init_secret()} (0600; contents not shown)")
    else:
        sys.exit(__doc__)
