"""Ingest integrity: one email is read once, and a bank alert is only booked when the bank really sent it.

Dedup (audit P03). Every email row carries
- rfc_msgid: the RFC 5322 Message-ID, normalised (angle brackets and whitespace dropped, lower case). It is the same
  in every mailbox the mail reaches and survives auto-forwarding, so it works across Gmail accounts and channels.
- content_hash: sender address, subject without Re/Fwd prefixes, the local day and the normalised body. Used as the
  dedup key for mail without a Message-ID, and to catch a hand-forward (which gets a new Message-ID) of a mail
  already read another way.
- dedup_key: "mid:<rfc_msgid>" or, when there is none, "fwd:<outer id>" / "h:<content_hash>". UNIQUE per tenant
  (each tenant has its own database, so the index is per household).
- alert_ref_key / alert_card_key: for bank senders, "bank|paise|UTR" and "bank|paise|last-4". A bank re-send or the
  same alert under another Message-ID is a duplicate when the reference matches (within 3 days) or the card matches
  within 2 minutes. Checked before extraction.

Trust (audit P04). msg["auth"] is the authentication verdict for the mail: the relay's signed
Authentication-Results for forwarding (app/inbound.py), Google's for Gmail. A bank sender is accepted only when an
authenticated domain (DKIM d=, DMARC header.from, SPF mailfrom) is on that bank's allowlist and the From domain is
too. A hand-forward never proves the inner sender, so a hand-forwarded bank alert is never booked; other
hand-forwards need an authenticated household member as the forwarder. Anything else is stored as "unverified".
"""
import hashlib
import re
from datetime import datetime
from email.utils import parseaddr

from . import config, extract, ledger

TWIN_WINDOW_MS = 2 * 60 * 1000          # same card, same amount, within 2 minutes: one payment
REF_WINDOW_MS = 3 * 24 * 3600 * 1000     # same reference / UTR: one payment, even when re-sent days later
INACTIVE = ("error", "duplicate", "unverified")  # rows that never block a later copy

# Per-bank allowlist of sending domains (a subdomain of a listed domain also counts). The authenticated domain
# and the From domain must both be on the same bank's list. Extend with INBOUND_BANK_DOMAINS="bank:d1,d2;bank2:d3".
BANK_SENDERS = {
    "hdfc": ("hdfcbank.net", "hdfcbank.com", "hdfcbank.bank.in"),
    "icici": ("icicibank.com", "icicibank.bank.in"),
    "axis": ("axisbank.com", "axis.bank.in", "axisbank.bank.in"),
    "sbi": ("sbi.co.in", "sbicard.com", "sbi.bank.in"),
    "kotak": ("kotak.com", "kotakbank.com", "kotak.bank.in"),
    "idfcfirst": ("idfcfirstbank.com", "idfcfirst.bank.in"),
    "yes": ("yesbank.in", "yes.bank.in"),
    "indusind": ("indusind.com", "indusind.bank.in"),
    "federal": ("federalbank.co.in", "federal.bank.in"),
    "au": ("aubank.in", "au.bank.in"),
    "rbl": ("rblbank.com", "rbl.bank.in"),
    "hsbc": ("hsbc.co.in", "hsbc.com"),
    "sc": ("sc.com",),
    "citi": ("citi.com", "citibank.com", "citicorp.com"),
    "onecard": ("getonecard.app",),
    "slice": ("sliceit.com", "sliceit.in"),
    "amazonpay": ("amazonpay.in",),
    "paytm": ("paytm.com", "paytmbank.com", "paytm.in"),
    "phonepe": ("phonepe.com",),
    "cred": ("cred.club",),
    "bob": ("bobcard.co.in", "bankofbaroda.com", "bankofbaroda.co.in", "bobfinancial.com"),
    "canara": ("canarabank.com", "canarabank.in"),
    "pnb": ("pnb.co.in", "pnbindia.in", "pnb.bank.in"),
    "mobikwik": ("mobikwik.com",),
}
for _chunk in filter(None, config.env("INBOUND_BANK_DOMAINS", "").split(";")):
    _bank, _, _doms = _chunk.partition(":")
    BANK_SENDERS[_bank.strip().lower()] = BANK_SENDERS.get(_bank.strip().lower(), ()) + tuple(
        d.strip().lower() for d in _doms.split(",") if d.strip())

SECOND_LEVEL = {"co", "com", "net", "org", "bank", "gov", "ac", "edu", "firm", "gen", "ind"}
REF_RE = re.compile(r"(?:\bUTR|\bRRN|UPI\s*(?:Ref(?:erence)?|txn|transaction)?\.?\s*(?:No|ID|Number)?|"
                    r"\bRef(?:erence)?\.?\s*(?:No|Number|ID)?)\.?\s*(?:is|[:#-])?\s*([A-Z0-9]{8,22})\b", re.I)
LAST4_RE = re.compile(r"(?:ending(?:\s+(?:with|in))?|[Xx*•]{2,}|\bno\.?)\s*(\d{4})\b", re.I)
SUBJECT_PREFIX = re.compile(r"^\s*(?:(?:re|fwd?|fw|aw|wg)\s*:\s*)+", re.I)


# ---------- normalisation ----------

def norm_msgid(raw) -> str:
    """'<ABC@Mail.Example>' and ' abc@mail.example ' are one id. Empty when there is no usable id."""
    s = re.sub(r"\s+", "", str(raw or ""))
    m = re.search(r"<([^<>]+)>", s)
    s = (m.group(1) if m else s).strip("<>").lower()
    return s if "@" in s and len(s) <= 300 else ""


def _addr(sender) -> str:
    return parseaddr(sender or "")[1].strip().lower()


def org_domain(dom: str) -> str:
    labels = (dom or "").lower().strip(".").split(".")
    if len(labels) >= 3 and labels[-2] in SECOND_LEVEL and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _within(dom, allowed) -> bool:
    return bool(dom) and any(dom == a or dom.endswith("." + a) for a in allowed)


def bank_for(dom):
    return next((b for b, allowed in BANK_SENDERS.items() if _within(dom, allowed)), None)


def _day(ms) -> str:
    return datetime.fromtimestamp((ms or 0) / 1000, ledger.APP_TZ).date().isoformat()


def _text(msg) -> str:
    return extract.email_text({"text": msg.get("text") or "", "html": msg.get("html") or ""})


def content_hash(msg) -> str:
    body = _text(msg)
    body = re.sub(r"^[ \t]*>+[ \t]?", "", body, flags=re.M)
    body = re.sub(r"\s+", " ", body).strip().lower()[:2000]
    subject = re.sub(r"\s+", " ", SUBJECT_PREFIX.sub("", msg.get("subject") or "")).strip().lower()
    key = "\x1f".join((_addr(msg.get("sender")), subject, _day(msg.get("internal_ms")), body))
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()


def alert_keys(msg):
    """(ref_key, card_key) for a bank/wallet sender, read with light rules before extraction."""
    if not extract.is_bank(msg.get("sender", "")):
        return None, None
    dom = extract.sender_domain(msg["sender"])
    bank = bank_for(dom) or org_domain(dom)
    head = re.sub(r"\s+", " ", (msg.get("subject") or "") + " . " + _text(msg)[:3000])
    amt = extract.AMOUNT_RE.search(head)
    paise = extract._paise(amt.group(1)) if amt else 0
    if paise <= 0:
        return None, None
    ref = next((r.group(1).upper() for r in REF_RE.finditer(head) if re.search(r"\d{6,}", r.group(1))), None)
    last4 = LAST4_RE.search(head)
    return (f"{bank}|{paise}|{ref}" if ref else None), (f"{bank}|{paise}|{last4.group(1)}" if last4 else None)


def prepare(msg) -> dict:
    """The integrity columns for one message (stored on its emails row)."""
    rfc = norm_msgid(msg.get("message_id"))
    chash = content_hash(msg)
    outer = norm_msgid(msg.get("outer_message_id"))
    if rfc:
        key = "mid:" + rfc
    elif outer:
        key = "fwd:" + outer
    else:
        key = "h:" + chash
    ref_key, card_key = alert_keys(msg)
    return {"rfc_msgid": rfc or None, "dedup_key": key, "content_hash": chash, "alert_ref_key": ref_key,
            "alert_card_key": card_key, "internal_ms": msg.get("internal_ms"), "weak": not rfc}


def find_duplicate(con, meta, mid):
    """The emails row this message duplicates, or None. Rows that failed, were themselves duplicates or are held
    as unverified never block a later copy."""
    skip = "status NOT IN ('error','duplicate','unverified') AND msg_id<>?"
    r = con.execute(f"SELECT msg_id, 'same Message-ID' why FROM emails WHERE dedup_key=? AND {skip}",
                    (meta["dedup_key"], mid)).fetchone()
    if not r:  # a hand-forward (new Message-ID) of a mail read another way, or the other way round
        r = con.execute(f"SELECT msg_id, 'same sender, subject, day and body' why FROM emails WHERE content_hash=?"
                        f" AND (? OR rfc_msgid IS NULL) AND {skip}", (meta["content_hash"], int(meta["weak"]), mid)).fetchone()
    if not r and meta["alert_ref_key"]:
        r = con.execute(f"SELECT msg_id, 'same bank, amount and reference' why FROM emails WHERE alert_ref_key=?"
                        f" AND ABS(COALESCE(internal_ms,0)-?)<=? AND {skip}",
                        (meta["alert_ref_key"], meta["internal_ms"] or 0, REF_WINDOW_MS, mid)).fetchone()
    if not r and meta["alert_card_key"]:
        r = con.execute(f"SELECT msg_id, 'same bank, amount and card within 2 minutes' why FROM emails"
                        f" WHERE alert_card_key=? AND ABS(COALESCE(internal_ms,0)-?)<=? AND {skip}",
                        (meta["alert_card_key"], meta["internal_ms"] or 0, TWIN_WINDOW_MS, mid)).fetchone()
    return r


# ---------- authentication ----------

def _strip_comments(v):
    prev = None
    while prev != v:
        prev, v = v, re.sub(r"\([^()]*\)", " ", v)
    return v


def parse_auth_results(value):
    """An Authentication-Results value -> {"authserv", "spf", "dkim": [[result, d]], "dmarc", "verified": [...]}.
    verified lists the domains that passed: DKIM d=, DMARC header.from, SPF smtp.mailfrom's domain."""
    v = _strip_comments(re.sub(r"\s+", " ", value or ""))
    parts = [p.strip() for p in v.split(";")]
    out = {"authserv": parts[0].split(" ")[0].lower() if parts else "", "spf": "none", "dkim": [], "dmarc": "none",
           "dmarc_from": [], "verified": []}
    verified = set()
    for clause in parts[1:]:
        m = re.match(r"(spf|dkim|dmarc|arc)\s*=\s*(\w+)(.*)$", clause, re.I)
        if not m:
            continue
        method, result = m.group(1).lower(), m.group(2).lower()
        props = {k.lower(): val.strip('"').lower() for k, val in re.findall(r"([\w.-]+)\s*=\s*(\S+)", m.group(3))}
        if method == "dkim":
            d = props.get("header.d") or props.get("header.i", "").split("@")[-1]
            out["dkim"].append([result, d])
            if result == "pass" and d:
                verified.add(d)
        elif method == "spf":
            out["spf"] = result
            mf = props.get("smtp.mailfrom", "")
            dom = mf.split("@")[-1] if mf else ""
            if result == "pass" and dom:
                verified.add(dom)
        elif method == "dmarc":
            out["dmarc"] = result
            if result == "pass" and props.get("header.from"):
                verified.add(props["header.from"])
                out["dmarc_from"].append(props["header.from"])
    out["verified"] = sorted(verified)
    return out


def _members(con):
    try:
        return {(r[0] or "").strip().lower() for r in con.execute(
            "SELECT email FROM people WHERE email IS NOT NULL AND COALESCE(active,1)=1")}
    except Exception:
        return set()


def untrusted(con, msg):
    """None when the message may be booked, else the reason it is held as unverified."""
    auth = msg.get("auth")
    if auth is None:
        return None  # Gmail without an Authentication-Results header: the household's own mailbox (legacy trust)
    verified = [d.lower() for d in auth.get("verified") or []]
    sender = msg.get("sender", "")
    if extract.is_bank(sender):
        if msg.get("unwrapped"):
            return "hand-forwarded bank alert: the bank's signature cannot be checked, so it is not booked"
        dom = extract.sender_domain(sender)
        bank = bank_for(dom)
        if not bank:
            return f"bank sender {dom} is not on the bank allowlist"
        # SPF alone proves only the envelope sender (a forwarder's). A bank mail needs DMARC pass for the From
        # domain, or a DKIM pass whose d= is aligned with it.
        strong = [d.lower() for d in auth.get("dmarc_from") or []
                  if org_domain(d.lower()) == org_domain(dom)]
        strong += [d.lower() for r, d in auth.get("dkim") or [] if r == "pass" and d and org_domain(d.lower()) == org_domain(dom)]
        if not any(_within(d, BANK_SENDERS[bank]) for d in strong):
            return f"sender {dom} is not authenticated (needs DMARC pass, or DKIM pass aligned with the From domain, for {bank})"
        return None
    if msg.get("channel") == "gmail":
        return None
    if msg.get("unwrapped"):
        fwd = _addr(msg.get("forwarded_by"))
        if fwd not in _members(con):
            return "forwarded by an address that is not in this household"
        if org_domain(fwd.split("@")[-1]) not in {org_domain(d) for d in verified}:
            return f"forwarder {fwd} is not authenticated"
        return None
    dom = extract.sender_domain(sender)
    if not dom or org_domain(dom) not in {org_domain(d) for d in verified}:
        return f"sender {dom or '?'} is not authenticated"
    return None


# ---------- migration ----------

def backfill(con):
    """One-time, idempotent fill of the new columns for rows written before them. Only columns that are NULL are
    written; no row is deleted or changes status. Old rows never stored the Message-ID or body, so their dedup_key
    stays NULL (the UNIQUE index ignores NULL); what can be derived is the receive time and, for bank alerts, the
    bank|amount|last-4 twin key, so a re-send of an old alert is still caught."""
    rows = con.execute("SELECT msg_id, sender, received_at, amount FROM emails WHERE internal_ms IS NULL"
                       " OR (alert_card_key IS NULL AND amount IS NOT NULL)").fetchall()
    for r in rows:
        ms = None
        try:
            ms = int(datetime.fromisoformat(r["received_at"]).timestamp() * 1000) if r["received_at"] else None
        except ValueError:
            pass
        card = None
        if r["amount"] and extract.is_bank(r["sender"] or ""):
            inst = con.execute("SELECT t.instrument FROM txns t LEFT JOIN expenses e ON e.id=t.expense_id"
                               " WHERE (t.msg_id=? OR e.msg_id=?) AND t.instrument LIKE '%•%' LIMIT 1",
                               (r["msg_id"], r["msg_id"])).fetchone()
            last4 = re.search(r"•\s*(\d{4})", inst[0]) if inst else None
            if last4:
                dom = extract.sender_domain(r["sender"])
                card = f"{bank_for(dom) or org_domain(dom)}|{r['amount']}|{last4.group(1)}"
        con.execute("UPDATE emails SET internal_ms=COALESCE(internal_ms,?), alert_card_key=COALESCE(alert_card_key,?),"
                    " auth=COALESCE(auth,'legacy') WHERE msg_id=?", (ms, card, r["msg_id"]))
