"""Audit an import range: coverage (did we miss mail?), processing (did we read all of it?) and
accuracy flags (what deserves a human look?)."""
import re
from datetime import datetime, timedelta

from . import config, extract, gmail_client

BIG_AMOUNT = 10000_00  # paise; anything above ₹10,000 gets a second look
WEAK_MERCHANTS = {"unknown", "upi payment", "card/upi payment"}


def _ms(day):
    return int(datetime.fromisoformat(day).astimezone().timestamp() * 1000)


def _metadata(svc, ids):
    """From/Subject/snippet for many messages, 50 per HTTP batch."""
    out = {}

    def cb(rid, resp, exc):
        if exc is None:
            h = {x["name"].lower(): x["value"] for x in resp.get("payload", {}).get("headers", [])}
            out[rid] = {"sender": h.get("from", ""), "subject": h.get("subject", ""), "snippet": resp.get("snippet", ""),
                        "internal_ms": int(resp.get("internalDate", 0)), "labels": resp.get("labelIds", [])}
    for i in range(0, len(ids), 50):
        batch = svc.new_batch_http_request(callback=cb)
        for mid in ids[i:i + 50]:
            batch.add(svc.users().messages().get(userId="me", id=mid, format="metadata",
                                                 metadataHeaders=["From", "Subject"]), request_id=mid)
        batch.execute()
    return out


PROMO = re.compile(r"\b(off|sale|deals?|offers?|save up to|only ₹|starting|discount|coupon|free|mela|festive|"
                   r"loan|missed call|webinar|course|% ?off)\b", re.I)


def possibly_missed(meta):
    """An unmatched email is suspicious if it shows an amount, or comes from a bank or a known shop,
    unless it is plainly a promotion or a bank notice."""
    text = f"{meta['subject']} {meta['snippet']}"
    if "CATEGORY_PROMOTIONS" in meta["labels"] or PROMO.search(meta["subject"]):
        return []
    if extract.is_bank(meta["sender"]) and extract.NOT_A_TXN_SUBJECT.search(meta["subject"]):
        return []
    reasons = []
    if extract.AMOUNT_RE.search(text):
        reasons.append("mentions an amount")
    if extract.is_bank(meta["sender"]):
        reasons.append("from a bank")
    elif extract.platform_for(meta["sender"]):
        reasons.append("from a shop/biller")
    return reasons


def run(con, range_from, range_to, accounts):
    after = _ms(range_from) // 1000
    before = _ms((datetime.fromisoformat(range_to) + timedelta(days=1)).date().isoformat()) // 1000
    coverage, missed = [], []
    for email in accounts:
        svc = gmail_client.service(email)
        all_ids = list(gmail_client.list_message_ids(svc, after, f"-in:spam -in:trash before:{before}"))
        matched = set(gmail_client.list_message_ids(svc, after, f"{config.GMAIL_QUERY} before:{before}"))
        read = {r[0] for r in con.execute("SELECT msg_id FROM emails WHERE account=? AND status<>'error'", (email,))}
        unmatched = [m for m in all_ids if m not in matched and m not in read]
        meta = _metadata(svc, unmatched)
        for mid, m in meta.items():
            why = possibly_missed(m)
            if why:
                missed.append({"msg_id": mid, "account": email, "sender": m["sender"], "subject": m["subject"],
                               "snippet": m["snippet"][:160], "received_at": extract._iso(m["internal_ms"]), "why": why})
        coverage.append({"account": email, "all": len(all_ids), "matched": len(matched),
                         "read": len(matched & read), "unread": len(matched - read)})

    lo, hi = range_from, range_to + "~"
    rows = [dict(r) for r in con.execute(
        "SELECT msg_id, account, received_at, sender, subject, status, parser, detail, amount, merchant, expense_id, attachments"
        " FROM emails WHERE received_at BETWEEN ? AND ? ORDER BY received_at", (lo, hi))]
    errors = [dict(r) for r in con.execute("SELECT msg_id, account, detail, subject, sender, received_at, attempts"
                                           " FROM emails WHERE status='error'")]
    # The reader said "not a spend" about something that looks like a receipt: worth a human look.
    doubts = [r for r in rows if r["status"] == "ignored" and (r["detail"] or "").startswith("AI said not a spend")]
    skipped = {}
    for r in rows:
        if r["status"] == "ignored":
            skipped.setdefault(re.sub(r":.*", "", r["detail"] or "skipped"), []).append(r)
    exp = {r["id"]: dict(r) for r in con.execute(
        "SELECT id, merchant, total, status, linked_to, kind, payment_method, occurred_at, note FROM expenses"
        " WHERE source='email' AND occurred_at BETWEEN ? AND ?", (lo, hi))}
    dupes = [{"alert": e, "invoice": exp.get(e["linked_to"]) or dict(con.execute(
        "SELECT id, merchant, total, occurred_at FROM expenses WHERE id=?", (e["linked_to"],)).fetchone() or {})}
        for e in exp.values() if e["status"] == "linked"]
    flags = []
    for e in exp.values():
        if e["status"] in ("ignored", "linked"):
            continue
        why = []
        if e["status"] == "review":
            why.append(e["note"] or "amount needs checking")
        if e["total"] >= BIG_AMOUNT:
            why.append("large amount")
        if (e["merchant"] or "").lower() in WEAK_MERCHANTS:
            why.append("merchant unclear")
        if e["kind"] == "payment_alert":
            why.append("card/UPI payment with no matching invoice")
        if why:
            flags.append({**e, "why": why})
    counted = [e for e in exp.values() if e["status"] not in ("ignored", "linked")]
    return {
        "range_from": range_from, "range_to": range_to, "coverage": coverage, "possibly_missed": missed,
        "spends": {"count": len(counted), "amount": sum(e["total"] for e in counted)},
        "duplicates": dupes, "skipped": [{"reason": k, "count": len(v), "examples": [x["subject"] for x in v[:4]]}
                                         for k, v in sorted(skipped.items(), key=lambda kv: -len(kv[1]))],
        "errors": errors, "ai_doubts": doubts,
        "flags": flags, "emails": rows,
    }
