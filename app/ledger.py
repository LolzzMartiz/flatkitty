"""Expenses, carts (parts), who-owes-what, payments. All amounts in paise."""
import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import config

COUNTED = "e.status NOT IN ('ignored','linked','merged','pending')"  # merged: counted through its combined order
MATCH_WINDOW = timedelta(hours=8)  # food-delivery "delivered" mails can trail the card alert by an hour+
MATCH_TOLERANCE = 100  # paise: card alerts sometimes round to the rupee
TWIN_WINDOW = timedelta(hours=2)  # "order confirmed" + "payment successful" + gateway receipt for one order
GATEWAYS = ("razorpay", "payu", "cashfree", "ccavenue", "billdesk", "juspay", "paytmpayments", "instamojo")


APP_TZ = ZoneInfo(config.APP_TZ_NAME)  # India time in app logic, whatever the server clock's zone (K09)


def now():
    return datetime.now(APP_TZ).isoformat(timespec="seconds")


def distribute(total, weights):
    """Split integer `total` (paise) across weights by the largest-remainder (Hamilton) method.

    Each share starts at floor(total * w / sum); the paise left over go one each to the shares with the
    largest fractional remainders. Ties break by larger weight, then lower index, so the result is
    deterministic. The shares always sum to `total` exactly. A negative total (a refund) is split as its
    magnitude and negated, so rounding never pushes a share the wrong way. Zero weights get nothing."""
    if not weights or sum(weights) <= 0:
        return [total]
    if total < 0:
        return [-x for x in distribute(-total, weights)]
    s = sum(weights)
    shares = [total * w // s for w in weights]
    rems = [total * w % s for w in weights]
    left = total - sum(shares)  # 0 <= left < number of positive weights
    order = sorted(range(len(weights)), key=lambda i: (-rems[i], -weights[i], i))
    for i in order[:left]:
        shares[i] += 1
    return shares


def local_tz():
    return APP_TZ


def _dt(s):
    """Parse a stored date. Old rows (and anything typed into the Edit sheet) may lack a zone: read them as local
    time, so comparing them with email dates (always zoned) can't raise."""
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=local_tz())


def norm_at(s):
    """Every date the API accepts is stored the way email dates are: local time with its zone, to the minute
    ('2026-10-28T23:21+05:30'). A bare date means noon. Raises ValueError for anything that isn't a date."""
    s = (s or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        s += "T12:00"
    d = datetime.fromisoformat(s)
    if not d.tzinfo:
        d = d.replace(tzinfo=local_tz())
    # Month and day totals bucket rows by the text of the date, so it must be local time: '2026-10-31T19:00+00:00'
    # is 1 November in India and is stored as '2026-11-01T00:30+05:30'.
    return d.astimezone(local_tz()).isoformat(timespec="minutes")


def local_at(s):
    """A stored date moved into local time when it carries another zone; anything else is returned unchanged
    (bare dates, unparseable text, and dates already in local time keep their exact text)."""
    try:
        d = datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return s
    if not d.tzinfo or d.utcoffset() == d.astimezone(local_tz()).utcoffset():
        return s
    return d.astimezone(local_tz()).isoformat(timespec="minutes")


def create_expense(con, rec, msg_id=None, account=None, source="email"):
    rec["occurred_at"] = local_at(rec["occurred_at"])
    status = "review" if rec.get("review") else "unassigned"
    cat = rec.get("category") or config.category_for(rec["merchant"])
    cur = con.execute(
        "INSERT INTO expenses(msg_id, account, source, kind, merchant, category, occurred_at, total, status,"
        " note, payment_method, paid_by, ref, client_key, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (msg_id, account, source, rec["kind"], rec["merchant"], cat, rec["occurred_at"], rec["total"], status,
         rec.get("note", ""), rec.get("payment_method", ""), rec.get("paid_by"), rec.get("ref"), rec.get("client_key"),
         now(), now()))
    eid = cur.lastrowid
    parts = rec.get("parts") or []
    if len(parts) > 1 or (parts and parts[0].get("items")):
        amounts = distribute(rec["total"], [max(p.get("subtotal", 0), 0) for p in parts])
        if len(amounts) != len(parts):  # all subtotals zero: even split
            amounts = distribute(rec["total"], [1] * len(parts))
    else:
        parts = [{"label": rec["merchant"], "subtotal": rec["total"], "items": []}]
        amounts = [rec["total"]]
    for i, (p, amt) in enumerate(zip(parts, amounts)):
        con.execute("INSERT INTO parts(expense_id, label, amount, subtotal, items_json, position) VALUES(?,?,?,?,?,?)",
                    (eid, p["label"], amt, p.get("subtotal", amt), json.dumps(p.get("items", [])), i))
    if source in ("email", "sms"):  # sms: an SBI UPI text from the phone (app/sms.py) links like an email alert
        link_duplicates(con, eid, rec.get("sender"), rec)
    return eid


def _note(con, eid, text):
    con.execute("UPDATE expenses SET status='review', note=TRIM(COALESCE(NULLIF(note,''),'') || ' ' || ?), updated_at=?"
                " WHERE id=?", (text, now(), eid))


def _has_alert(con, invoice_id):
    return bool(con.execute("SELECT 1 FROM expenses WHERE linked_to=? AND status='linked' AND kind='payment_alert'",
                            (invoice_id,)).fetchone())


def _instrument_of(con, e):
    t = con.execute("SELECT instrument FROM txns WHERE expense_id=? LIMIT 1", (e["id"],)).fetchone()
    return (t["instrument"] if t else "") or (e["payment_method"] or "")


def _sender_of(con, e):
    r = con.execute("SELECT sender FROM emails WHERE msg_id=?", (e["msg_id"],)).fetchone() if e["msg_id"] else None
    return (r and r["sender"]) or ""


def _pair_score(alert, invoice, a_hint="", a_inst="", i_sender="", i_inst=""):
    """one score for 'this card/UPI alert and this invoice are the same payment'. The alert's payee (and its
    raw text) is compared with the invoice's merchant and its sender's domain; the best comparison counts."""
    sims = [merchant_similarity(x, y) for x in (alert["merchant"], a_hint) for y in (invoice["merchant"], i_sender) if x and y]
    known = [v for v in sims if v is not None]
    best_m = max(known) if known else None
    score, parts = match_score(alert["total"], invoice["total"], alert["occurred_at"], invoice["occurred_at"],
                               "", "", a_inst, i_inst)
    if not parts:
        return 0.0, {}
    parts["merchant"] = 0.5 if best_m is None else round(best_m, 2)
    score = 0.35 * parts["amount"] + 0.25 * parts["time"] + 0.30 * parts["merchant"] + 0.10 * parts["instrument"]
    return round(score, 3), parts


def link_duplicates(con, eid, sender=None, rec=None):
    """A card/UPI alert and an invoice for one payment: hide the alert behind the invoice. candidates (same
    amount ±₹1, within 8 h) are scored on amount, time, merchant similarity (alias-aware: Bundl = Swiggy) and card;
    only a score of LINK_AT or more links silently. A lower score never merges: the newcomer goes to review with
    "probably the same payment as #n?". Never silently counts one payment twice either way."""
    e = con.execute("SELECT * FROM expenses WHERE id=?", (eid,)).fetchone()
    if e["kind"] not in ("invoice", "payment_alert"):
        return
    rec = rec or {}
    other_kind = "invoice" if e["kind"] == "payment_alert" else "payment_alert"
    at = _dt(e["occurred_at"])
    lo = (at - timedelta(days=1)).date().isoformat()
    hi = (at + timedelta(days=1)).date().isoformat() + "~"
    cands = con.execute(
        "SELECT * FROM expenses WHERE kind=? AND source IN ('email','sms') AND id<>? AND status IN ('unassigned','review','assigned','merged')"
        " AND ABS(total-?)<=? AND occurred_at BETWEEN ? AND ?",
        (other_kind, eid, e["total"], MATCH_TOLERANCE, lo, hi)).fetchall()
    cands = [c for c in cands if abs(_dt(c["occurred_at"]) - at) <= MATCH_WINDOW]
    scored = []
    for c in cands:
        if e["kind"] == "payment_alert":
            alert, invoice = e, c
            sc, why = _pair_score(e, c, rec.get("hint", ""), rec.get("instrument", ""), _sender_of(con, c), _instrument_of(con, c))
        else:
            alert, invoice = c, e
            sc, why = _pair_score(c, e, "", _instrument_of(con, c), sender or "", rec.get("payment_method", ""))
        if c["status"] != "merged" and _has_alert(con, invoice["id"]):
            continue  # that invoice already has its alert
        scored.append((sc, -abs((_dt(c["occurred_at"]) - at).total_seconds()), c, why))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    if scored and scored[0][0] >= LINK_AT:
        best = scored[0][2]
        if best["status"] == "merged":  # already counted inside a combined order: hide the newcomer instead
            con.execute("UPDATE expenses SET status='linked', linked_to=?, updated_at=? WHERE id=?", (best["id"], now(), eid))
            return
        alert, invoice = (e, best) if e["kind"] == "payment_alert" else (best, e)
        if alert["status"] == "assigned":  # the newcomer is the invoice; the alert was already split by hand
            _adopt_split(con, alert, invoice)
            return
        con.execute("UPDATE expenses SET status='linked', linked_to=?, payment_method=COALESCE(NULLIF(payment_method,''),?),"
                    " updated_at=? WHERE id=?", (invoice["id"], alert["payment_method"], now(), alert["id"]))
        _take_paid_amount(con, invoice, alert)
        if alert["payment_method"]:
            con.execute("UPDATE expenses SET payment_method=? WHERE id=? AND COALESCE(payment_method,'')=''",
                        (alert["payment_method"], invoice["id"]))
        return
    if scored and scored[0][0] >= REVIEW_AT:
        sc, _, c, why = scored[0]
        _note(con, eid, f"Probably the same payment as #{c['id']} ({c['merchant']}, ₹{c['total'] / 100:,.2f})?"
                        f" Ignore this one if so (match {sc:.2f}: merchant {why.get('merchant')}, time {why.get('time')}).")
        return
    if e["kind"] == "invoice":
        _invoice_twins(con, e, sender)


def _take_paid_amount(con, invoice, alert):
    """The owner rounds payments up (every Uber ride: ₹251.29 fare, ₹252 paid by UPI). The amount that really left the account
    is the alert's: when it is a little higher than the invoice, the invoice takes it — only while not yet split by hand."""
    diff = alert["total"] - invoice["total"]
    if diff <= 0 or diff > MATCH_TOLERANCE or invoice["status"] not in ("unassigned", "review"):
        return
    parts = con.execute("SELECT id, amount FROM parts WHERE expense_id=? ORDER BY position, id", (invoice["id"],)).fetchall()
    if parts:   # the round-up goes to the last cart; carts still add up to the total
        con.execute("UPDATE parts SET amount=amount+? WHERE id=?", (diff, parts[-1]["id"]))
    con.execute("UPDATE expenses SET total=?, updated_at=? WHERE id=?", (alert["total"], now(), invoice["id"]))


def _adopt_split(con, alert, invoice):
    """An invoice arrived after its card/UPI alert was split by hand. The hand-made split wins: when the invoice is
    one cart for exactly the same amount it takes over the alert's split (and the alert becomes the duplicate);
    otherwise the invoice waits in review so the payment is never counted twice without anyone noticing."""
    ip = con.execute("SELECT * FROM parts WHERE expense_id=?", (invoice["id"],)).fetchall()
    ap = con.execute("SELECT * FROM parts WHERE expense_id=?", (alert["id"],)).fetchall()
    if alert["total"] == invoice["total"] and len(ip) == 1 and len(ap) == 1 and ip[0]["amount"] == ap[0]["amount"]:
        con.execute("DELETE FROM allocations WHERE part_id=?", (ip[0]["id"],))
        con.execute("INSERT INTO allocations SELECT ?, person_id, amount FROM allocations WHERE part_id=?", (ip[0]["id"], ap[0]["id"]))
        con.execute("UPDATE parts SET paid_by=? WHERE id=?", (ap[0]["paid_by"], ip[0]["id"]))
        con.execute("UPDATE expenses SET paid_by=?, payment_method=COALESCE(NULLIF(payment_method,''),?), updated_at=? WHERE id=?",
                    (alert["paid_by"], alert["payment_method"], now(), invoice["id"]))
        con.execute("UPDATE expenses SET status='linked', linked_to=?, updated_at=? WHERE id=?", (invoice["id"], now(), alert["id"]))
        refresh_status(con, invoice["id"])
    else:
        _note(con, invoice["id"], f"Probably the same payment as #{alert['id']} ({alert['merchant']}), which is already split."
                                  " Ignore this one if so.")


def _gateway(sender):
    return any(g in (sender or "").lower() for g in GATEWAYS)


def _invoice_twins(con, e, sender):
    """Several mails about one order ("order confirmed", "payment successful", the payment gateway's receipt, a
    later trip reminder) each become an invoice. Same order/booking reference -> the newcomer is hidden as a
    duplicate. Same merchant (or a gateway receipt), same amount, within 2 h -> flagged for review, not hidden:
    two real orders of the same price do happen."""
    at = _dt(e["occurred_at"])
    if e["ref"]:
        twin = con.execute("SELECT * FROM expenses WHERE source='email' AND kind='invoice' AND id<>? AND ref=?"
                           " AND status<>'linked' ORDER BY occurred_at LIMIT 1", (e["id"], e["ref"])).fetchone()
        if twin:
            if abs(twin["total"] - e["total"]) <= MATCH_TOLERANCE:
                con.execute("UPDATE expenses SET status='linked', linked_to=?, updated_at=? WHERE id=?", (twin["id"], now(), e["id"]))
            else:
                _note(con, e["id"], f"Same booking/order {e['ref']} as #{twin['id']} ({twin['merchant']}). Ignore this one if it's a copy.")
            return
    lo, hi = (at - TWIN_WINDOW).isoformat(), (at + TWIN_WINDOW).isoformat()
    for c in con.execute(
            "SELECT x.*, m.sender FROM expenses x LEFT JOIN emails m ON m.msg_id=x.msg_id WHERE x.source='email'"
            " AND x.kind='invoice' AND x.id<>? AND x.status IN ('unassigned','review','assigned','merged','ignored')"
            " AND ABS(x.total-?)<=? AND substr(x.occurred_at,1,10) BETWEEN ? AND ?",
            (e["id"], e["total"], MATCH_TOLERANCE, lo[:10], hi[:10])).fetchall():
        if abs(_dt(c["occurred_at"]) - at) > TWIN_WINDOW:
            continue
        if c["merchant"].lower() == e["merchant"].lower() or _gateway(sender) or _gateway(c["sender"]):
            _note(con, e["id"], f"Possible duplicate of #{c['id']} ({c['merchant']}, same amount). Ignore this one if it's the same order.")
            return


# ---------- evidence scoring: bank alert <-> invoice, reversal/refund -> original ----------
# Payee strings a bank shows for a brand (gateway or legal names) -> the brand. Merchant text is untrusted: it only
# feeds this comparison.
MERCHANT_ALIASES = {
    "swiggy": ("swiggy", "bundl", "instamart"), "zomato": ("zomato", "eternal", "zomato ltd"),
    "blinkit": ("blinkit", "grofers", "blink commerce"), "zepto": ("zepto", "kiranakart"),
    "cred": ("cred", "dreamplug"), "bookmyshow": ("bookmyshow", "bigtree"), "amazon": ("amazon", "amzn"),
    "flipkart": ("flipkart",), "myntra": ("myntra",), "uber": ("uber",), "ola": ("olacabs", "ola cabs", "ani technologies"),
    "rapido": ("rapido", "roppen"), "netflix": ("netflix",), "spotify": ("spotify",), "airtel": ("airtel", "bharti"),
    "jio": ("jio", "reliance jio"), "tata play": ("tata play", "tataplay", "tata p", "tata sky"), "bescom": ("bescom",),
    "bigbasket": ("bigbasket", "supermarket grocery", "innovative retail"), "dominos": ("domino", "jubilant"),
    "urban company": ("urban company", "urbanclap"), "irctc": ("irctc",), "eatsure": ("eatsure", "rebel foods"),
    "nykaa": ("nykaa", "fsn e-commerce"), "ajio": ("ajio",), "meesho": ("meesho", "fashnear"),
}
GENERIC_PAYEES = re.compile(r"^(?:upi payment|bank transfer|unknown|reversal|refund|card refund|bank credit|failed payment|"
                            r"card/bank|card bill.*|atm cash|" + "|".join(GATEWAYS) + r")$", re.I)
LINK_AT = 0.75     # auto-link an alert to an invoice at or above this score
REVIEW_AT = 0.40   # below LINK_AT but at least this: "probably the same payment?" goes to review


def _brands(s):
    low = (s or "").lower()
    return {b for b, al in MERCHANT_ALIASES.items() if any(a in low for a in al)}


def _tokens(s):
    return {w for w in re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower()).split() if len(w) >= 3}


def merchant_similarity(a, b):
    """1.0 same payee, 0.0 clearly different, None when either side is too generic to tell."""
    a, b = (a or "").strip(), (b or "").strip()
    if not a or not b or GENERIC_PAYEES.match(a) or GENERIC_PAYEES.match(b):
        return None
    ba, bb = _brands(a), _brands(b)
    if ba and bb:
        return 1.0 if ba & bb else 0.0
    ta, tb = _tokens(a), _tokens(b)
    if ta & tb:
        return max(0.7, len(ta & tb) / len(ta | tb))
    return 0.0 if (ba or bb) else 0.2


def _last4(s):
    m = re.search(r"(\d{4})\b(?!.*\d{4}\b)", s or "")
    return m.group(1) if m else ""


def match_score(a_total, b_total, a_at, b_at, a_merchant, b_merchant, a_inst="", b_inst="", window=MATCH_WINDOW):
    """0..1 that two records are one money movement: amount 0.35, time 0.25, merchant 0.30, card/VPA 0.10.
    An unknown merchant or instrument scores the neutral 0.5; a wrong amount scores 0 overall."""
    diff = abs(a_total - b_total)
    amount = 1.0 if diff == 0 else 0.8 if diff <= MATCH_TOLERANCE else 0.0
    if not amount:
        return 0.0, {}
    dt = abs((_dt(a_at) - _dt(b_at)).total_seconds())
    time = max(0.0, 1 - dt / window.total_seconds())
    sim = merchant_similarity(a_merchant, b_merchant)
    l1, l2 = _last4(a_inst), _last4(b_inst)
    inst = 0.5 if not (l1 and l2) else 1.0 if l1 == l2 else 0.0
    parts = {"amount": amount, "time": round(time, 2), "merchant": 0.5 if sim is None else round(sim, 2), "instrument": inst}
    score = 0.35 * amount + 0.25 * time + 0.30 * parts["merchant"] + 0.10 * inst
    return round(score, 3), parts


def cancel_reversed(con, m):
    """a reversal or failed-debit record cancels the counted expense it undoes: same amount, within 10 days
    before, merchant not contradicting, card not contradicting. One clear match -> that expense is ignored (and its
    personal mirror excluded) with a note. Several -> the newest gets a review note; none -> nothing. Returns the
    cancelled expense id or None."""
    c = m.get("cancels") or {}
    total = c.get("total") or m.get("total")
    at = _dt(m["occurred_at"])
    lo = (at - timedelta(days=10)).isoformat()
    cands = []
    for e in con.execute("SELECT * FROM expenses WHERE source IN ('email','sms') AND kind IN ('payment_alert','invoice') AND total=?"
                         " AND status IN ('unassigned','review','assigned') AND substr(occurred_at,1,10)>=?",
                         (total, lo[:10])).fetchall():
        if _dt(e["occurred_at"]) > at + timedelta(hours=1) or _dt(e["occurred_at"]) < at - timedelta(days=10):
            continue
        sim = merchant_similarity(c.get("merchant"), e["merchant"])
        txn = con.execute("SELECT instrument FROM txns WHERE expense_id=?", (e["id"],)).fetchone()
        l1, l2 = c.get("last4") or "", _last4(txn["instrument"] if txn else "")
        if sim == 0.0 or (l1 and l2 and l1 != l2):
            continue
        strength = (sim or 0) + (1 if l1 and l1 == l2 else 0)
        cands.append((strength, e["occurred_at"], e))
    if not cands:
        return None
    cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
    best = cands[0]
    clear = len(cands) == 1 or best[0] > cands[1][0]
    when = m["occurred_at"][:10]
    word = "Reversed" if m.get("effect") == "reversal" else "Payment failed"
    if not clear:
        _note(con, best[2]["id"], f"A {word.lower()} notice for ₹{total / 100:,.2f} arrived on {when}; ignore this one if it was that payment.")
        return None
    e = best[2]
    con.execute("UPDATE expenses SET status='ignored', note=TRIM(COALESCE(NULLIF(note,''),'') || ' ' || ?), updated_at=?"
                " WHERE id=?", (f"{word} on {when} (₹{total / 100:,.2f} back); not counted.", now(), e["id"]))
    con.execute("UPDATE txns SET status='excluded', note=?, updated_at=? WHERE expense_id=?",
                (f"{word} on {when}", now(), e["id"]))
    # an alert already hidden behind this invoice goes with it
    con.execute("UPDATE expenses SET status='ignored', updated_at=? WHERE linked_to=? AND status='linked'", (now(), e["id"]))
    return e["id"]


# refund netting lives in app/lifecycle.py (the one owner); app/lifecycle_wire.py picks the source expense.


def refresh_status(con, eid):
    e = con.execute("SELECT status FROM expenses WHERE id=?", (eid,)).fetchone()
    if e["status"] in ("ignored", "linked", "merged", "pending"):
        return
    rows = con.execute("SELECT p.amount, COALESCE(SUM(a.amount),0) alloc FROM parts p LEFT JOIN allocations a"
                       " ON a.part_id=p.id WHERE p.expense_id=? GROUP BY p.id", (eid,)).fetchall()
    done = rows and all(r["alloc"] == r["amount"] for r in rows)
    new = "assigned" if done else ("review" if e["status"] == "review" else "unassigned")
    con.execute("UPDATE expenses SET status=?, updated_at=? WHERE id=?", (new, now(), eid))


def allocate(con, part_id, split):
    """split: {"mode":"person","people":[id]} | {"mode":"equal","people":[ids]} |
    {"mode":"custom","amounts":{person_id: paise}} | {"mode":"clear"}"""
    part = con.execute("SELECT * FROM parts WHERE id=?", (part_id,)).fetchone()
    if not part:
        raise ValueError("unknown cart")
    mode = split.get("mode")
    if mode == "clear":
        rows = []
    elif mode in ("person", "equal"):
        people = sorted({int(p) for p in split.get("people", [])})
        if not people:
            raise ValueError("pick at least one person")
        rows = list(zip(people, distribute(part["amount"], [1] * len(people))))
    elif mode == "custom":
        rows = [(int(k), int(v)) for k, v in split.get("amounts", {}).items() if int(v) != 0]
        if sum(v for _, v in rows) != part["amount"]:
            raise ValueError(f"custom amounts must add up to ₹{part['amount'] / 100:.2f}")
    else:
        raise ValueError("unknown split mode")
    valid = {r[0] for r in con.execute("SELECT id FROM people WHERE active=1")}
    if any(pid not in valid for pid, _ in rows):
        raise ValueError("unknown person")
    if part["amount"] >= 0 and any(amt < 0 for _, amt in rows):
        raise ValueError("a share can't be negative")
    con.execute("DELETE FROM allocations WHERE part_id=?", (part_id,))
    con.executemany("INSERT INTO allocations VALUES(?,?,?)", [(part_id, pid, amt) for pid, amt in rows])
    refresh_status(con, part["expense_id"])


def set_part_amounts(con, eid, total, parts):
    """Owner edits: new total and/or cart amounts. Clears allocations of changed carts."""
    existing = {r["id"]: r for r in con.execute("SELECT * FROM parts WHERE expense_id=?", (eid,))}
    if total >= 0 and any(p["amount"] < 0 for p in parts):
        raise ValueError("a cart can't be negative (only a refund order can)")
    sent = {p.get("id") for p in parts}
    if any(r["merged_from"] and pid not in sent for pid, r in existing.items()):
        # dropping an original order's cart would leave that order 'merged' but counted nowhere
        raise ValueError("To take an order out of a combined order, use Separate.")
    con.execute("UPDATE expenses SET total=?, updated_at=? WHERE id=?", (total, now(), eid))
    keep = set()
    for i, p in enumerate(parts):
        pid = p.get("id")
        if pid in existing:
            keep.add(pid)
            if existing[pid]["amount"] != p["amount"]:
                con.execute("DELETE FROM allocations WHERE part_id=?", (pid,))
            con.execute("UPDATE parts SET label=?, amount=?, position=?, paid_by=? WHERE id=?",
                        (p["label"], p["amount"], i, p.get("paid_by"), pid))
        else:
            con.execute("INSERT INTO parts(expense_id,label,amount,subtotal,items_json,position,paid_by) VALUES(?,?,?,?,?,?,?)",
                        (eid, p["label"], p["amount"], p["amount"], "[]", i, p.get("paid_by")))
    for pid in set(existing) - keep:
        con.execute("DELETE FROM allocations WHERE part_id=?", (pid,))
        con.execute("DELETE FROM parts WHERE id=?", (pid,))
    if sum(p["amount"] for p in parts) != total:
        raise ValueError("cart amounts must add up to the total")
    refresh_status(con, eid)


def _short_when(iso):
    d = _dt(iso)
    return f"{d.day} {d:%b}, {d.hour % 12 or 12}:{d:%M} {'am' if d.hour < 12 else 'pm'}"


def combine(con, ids):
    """Club several to-assign orders (say two UPI payments to the same person) into one order.
    Each original cart becomes a cart of the new one, so "split the whole order" covers them all at once.
    The originals are kept as status 'merged' (not counted) and come back with separate()."""
    ids = sorted({int(i) for i in ids})
    if len(ids) < 2:
        raise ValueError("pick at least two orders to combine")
    src = []
    for i in ids:
        r = con.execute("SELECT * FROM expenses WHERE id=?", (i,)).fetchone()
        if not r or r["status"] not in ("unassigned", "review", "assigned"):
            raise ValueError("only orders that are still counted can be combined")
        src.append(r)
    src.sort(key=lambda r: r["occurred_at"])
    merchants = list(dict.fromkeys(r["merchant"] for r in src))
    total = sum(r["total"] for r in src)
    methods = set()
    for r in src:
        alert = con.execute("SELECT payment_method FROM expenses WHERE linked_to=? AND status='linked'", (r["id"],)).fetchone()
        methods.add((alert and alert["payment_method"]) or r["payment_method"] or "")
    payers = {r["paid_by"] for r in src}
    biggest = max(src, key=lambda r: r["total"])
    eid = con.execute(
        "INSERT INTO expenses(source, kind, merchant, category, occurred_at, total, status, note, payment_method, paid_by,"
        " created_at, updated_at) VALUES('combined','combined',?,?,?,?,'unassigned',?,?,?,?,?)",
        (merchants[0] if len(merchants) == 1 else " + ".join(merchants), biggest["category"], src[-1]["occurred_at"], total,
         f"Combined from {len(src)} orders", methods.pop() if len(methods) == 1 else "",
         payers.pop() if len(payers) == 1 else None, now(), now())).lastrowid
    pos = 0
    for r in src:
        parts = con.execute("SELECT * FROM parts WHERE expense_id=? ORDER BY position", (r["id"],)).fetchall()
        for p in parts:
            label = _short_when(r["occurred_at"])
            if len(merchants) > 1:
                label = f"{r['merchant']} · {label}"
            if len(parts) > 1:
                label = f"{p['label']} · {label}"
            new = con.execute(
                "INSERT INTO parts(expense_id, label, amount, subtotal, items_json, position, paid_by, merged_from)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (eid, label, p["amount"], p["subtotal"], p["items_json"], pos, p["paid_by"] or r["paid_by"], p["id"])).lastrowid
            con.execute("INSERT INTO allocations SELECT ?, person_id, amount FROM allocations WHERE part_id=?", (new, p["id"]))
            pos += 1
        con.execute("UPDATE expenses SET status='merged', linked_to=?, updated_at=? WHERE id=?", (eid, now(), r["id"]))
    refresh_status(con, eid)
    return eid


class SeparateLoses(ValueError):
    """Separating would throw away work done on the combined order."""
    def __init__(self, problems):
        super().__init__("Separating would lose: " + "; ".join(problems))
        self.problems = problems


def separate(con, eid, force=False):
    """Undo combine(): the originals come back, keeping any split made on the combined order.
    Carts added on the combined order, carts whose amount was changed and changed payers can't go back to an
    original order; unless force=True this refuses and says what would be lost."""
    e = con.execute("SELECT source, paid_by FROM expenses WHERE id=?", (eid,)).fetchone()
    if not e or e["source"] != "combined":
        raise ValueError("this isn't a combined order")
    parts = con.execute("SELECT id, label, amount, merged_from, paid_by FROM parts WHERE expense_id=?", (eid,)).fetchall()
    problems, back_ok = [], {}
    for p in parts:
        orig = con.execute("SELECT pt.amount, pt.paid_by, x.paid_by x_paid_by FROM parts pt JOIN expenses x ON x.id=pt.expense_id"
                           " WHERE pt.id=?", (p["merged_from"],)).fetchone() if p["merged_from"] else None
        if not orig:
            if p["amount"]:
                problems.append(f"the cart '{p['label']}' (₹{p['amount'] / 100:,.2f}) was added here and would be deleted")
            continue
        if orig["amount"] != p["amount"]:
            problems.append(f"'{p['label']}' was changed from ₹{orig['amount'] / 100:,.2f} to ₹{p['amount'] / 100:,.2f},"
                            " so its split can't go back")
            continue
        back_ok[p["id"]] = (p, orig)
        if (p["paid_by"] or None) != (orig["paid_by"] or orig["x_paid_by"] or None) and not e["paid_by"]:
            problems.append(f"who paid for '{p['label']}' was changed")
    if problems and not force:
        raise SeparateLoses(problems)
    for pid, (p, orig) in back_ok.items():  # amounts match: the split (and a changed payer) go back to the original
        con.execute("DELETE FROM allocations WHERE part_id=?", (p["merged_from"],))
        con.execute("INSERT INTO allocations SELECT ?, person_id, amount FROM allocations WHERE part_id=?", (p["merged_from"], p["id"]))
        if not e["paid_by"] and (p["paid_by"] or None) != (orig["paid_by"] or orig["x_paid_by"] or None):
            con.execute("UPDATE parts SET paid_by=? WHERE id=?", (p["paid_by"], p["merged_from"]))
    for p in parts:
        con.execute("DELETE FROM allocations WHERE part_id=?", (p["id"],))
    con.execute("DELETE FROM parts WHERE expense_id=?", (eid,))
    back = [r[0] for r in con.execute("SELECT id FROM expenses WHERE linked_to=? AND status='merged'", (eid,))]
    con.execute("UPDATE expenses SET status='unassigned', linked_to=NULL, updated_at=? WHERE linked_to=? AND status='merged'",
                (now(), eid))
    con.execute("DELETE FROM expenses WHERE id=?", (eid,))
    for i in back:
        refresh_status(con, i)
    return back


# ---------- reporting ----------

def people(con):
    return [dict(r) for r in con.execute("SELECT id, name, is_owner, COALESCE(guest,0) guest, color, pin_hash IS NOT NULL has_pin"
                                         " FROM people WHERE active=1 ORDER BY is_owner DESC, id")]


def balances(con, as_of=None):
    """Per non-owner person: charged, paid, fronted, outstanding (positive = owes the owner).
    fronted: whole bills or single carts this person paid for themselves; the owner owes them that back, less their own share.
    Every cart is dated by the payment it came from (CART_AT), like the month totals and the statement, so a
    balance "as of" a date agrees with the statement's running balance on that date."""
    cond, args = "", []
    if as_of:
        cond, args = f" AND {CART_AT} <= ?", [as_of + "~"]
    out = {}
    for p in people(con) + archived_people(con):
        charged = con.execute(f"SELECT COALESCE(SUM(a.amount),0) {CART_JOIN} JOIN allocations a ON a.part_id=pt.id"
                              f" WHERE a.person_id=? AND {COUNTED}{cond}", [p["id"], *args]).fetchone()[0]
        pcond = " AND paid_on <= ?" if as_of else ""
        # A payment someone made to this person (a flatmate paying a flatmate) counts against what they paid:
        # the payer's debt drops, and the receiver now holds that money, so their own balance rises by it.
        paid = con.execute(f"SELECT COALESCE(SUM(CASE WHEN person_id=? THEN amount ELSE -amount END),0) FROM payments"
                           f" WHERE (person_id=? OR to_person=?){pcond}", [p["id"], p["id"], p["id"], *args]).fetchone()[0]
        fronted = con.execute(f"SELECT COALESCE(SUM(pt.amount),0) {CART_JOIN} WHERE {CART_PAYER}=? AND {COUNTED}{cond}",
                              [p["id"], *args]).fetchone()[0]
        outstanding = 0 if p["is_owner"] else charged - paid - fronted
        if p.get("archived") and not outstanding:
            continue  # a former flatmate who is settled drops out of the balances; their history stays
        out[p["id"]] = {**p, "charged": charged, "paid": paid, "fronted": fronted, "outstanding": outstanding}
    return out


def archived_people(con):
    """Former flatmates (deactivated, not guests). They stay in balances while they still owe or are owed."""
    return [{**dict(r), "archived": True} for r in con.execute(
        "SELECT id, name, is_owner, COALESCE(guest,0) guest, color, pin_hash IS NOT NULL has_pin"
        " FROM people WHERE active=0 AND is_owner=0 ORDER BY id")]


def person_net(con, pid):
    """What this person owes (positive) or is owed (negative) across the household, in paise, from pairwise debts.
    Equal to balances()' outstanding for a flatmate; for the owner it is what they owe or are owed directly."""
    return net_positions(pairwise_debts(con)).get(pid, 0)


def record_payment(con, from_id, to_id, amount, paid_on, note="", client_key=None, who=None):
    """Record that `from_id` paid `to_id` (None = the owner) `amount` paise on `paid_on` (YYYY-MM-DD).
    Returns (payment id, created). A repeated client_key returns the first payment and records nothing (D10)."""
    if client_key:
        hit = con.execute("SELECT id FROM payments WHERE client_key=?", (client_key,)).fetchone()
        if hit:
            return hit[0], False
    owner = con.execute("SELECT id FROM people WHERE is_owner=1 ORDER BY id LIMIT 1").fetchone()
    owner_id = owner[0] if owner else None
    to_id = to_id or owner_id
    if from_id == to_id:
        raise ValueError("Someone can't pay themselves")
    if not isinstance(amount, int) or amount <= 0:
        raise ValueError("Amount must be positive")
    stored_to = None if to_id == owner_id else to_id
    pid = con.execute("INSERT INTO payments(person_id, to_person, amount, paid_on, note, client_key, created_at)"
                      " VALUES(?,?,?,?,?,?,?)", (from_id, stored_to, amount, paid_on, note, client_key, now())).lastrowid
    log_change(con, who, "payment", pid, "create", None,
               {"from": from_id, "to": to_id, "amount": amount, "paid_on": paid_on, "note": note})
    return pid, True


def log_change(con, who, entity, entity_id, action, before, after):
    """Append one row to the change history (D9). before/after are dicts (or None) stored as JSON."""
    con.execute("INSERT INTO changes(at, person_id, entity, entity_id, action, before, after) VALUES(?,?,?,?,?,?,?)",
                (now(), who, entity, entity_id, action,
                 None if before is None else json.dumps(before, default=str, sort_keys=True),
                 None if after is None else json.dumps(after, default=str, sort_keys=True)))


def expense_snapshot(con, eid):
    """The money-relevant state of an expense: total, date, status, payer and every cart's amount, payer and split."""
    e = con.execute("SELECT id, merchant, category, occurred_at, total, status, paid_by, note FROM expenses WHERE id=?",
                    (eid,)).fetchone()
    if not e:
        return None
    snap = dict(e)
    snap["parts"] = [{**dict(p), "allocations": {str(a[0]): a[1] for a in con.execute(
        "SELECT person_id, amount FROM allocations WHERE part_id=? ORDER BY person_id", (p["id"],))}}
        for p in con.execute("SELECT id, label, amount, paid_by FROM parts WHERE expense_id=? ORDER BY position, id",
                             (eid,))]
    return snap


def history(con, entity=None, entity_id=None, limit=200):
    cond, args = [], []
    if entity:
        cond.append("entity=?"); args.append(entity)
    if entity_id is not None:
        cond.append("entity_id=?"); args.append(entity_id)
    where = (" WHERE " + " AND ".join(cond)) if cond else ""
    rows = con.execute(f"SELECT c.*, p.name person_name FROM changes c LEFT JOIN people p ON p.id=c.person_id{where}"
                       f" ORDER BY c.id DESC LIMIT ?", [*args, limit]).fetchall()
    return [{**dict(r), "before": json.loads(r["before"]) if r["before"] else None,
             "after": json.loads(r["after"]) if r["after"] else None} for r in rows]


# Each cart is dated by the payment it came from. A combined order carries carts from several payments (maybe in
# different months); dating them all by the combined order would move money between months.
CART_AT = "COALESCE(o.occurred_at, e.occurred_at)"
CART_JOIN = ("FROM parts pt JOIN expenses e ON e.id=pt.expense_id"
             " LEFT JOIN parts op ON op.id=pt.merged_from LEFT JOIN expenses o ON o.id=op.expense_id")
# Who paid a cart: the whole-bill payer when there is one, else the cart's own payer (NULL = the owner).
CART_PAYER = "CASE WHEN e.paid_by IS NOT NULL THEN e.paid_by ELSE pt.paid_by END"


def month_summary(con, month):
    """Everything is summed from carts (which always add up to their order's total), so the hero number, the
    charts and the per-person split reconcile exactly."""
    rng = (month, month + "~")
    where = f"WHERE {COUNTED} AND {CART_AT} BETWEEN ? AND ?"
    total = con.execute(f"SELECT COALESCE(SUM(pt.amount),0) {CART_JOIN} {where}", rng).fetchone()[0]
    per_person = {r[0]: r[1] for r in con.execute(
        f"SELECT a.person_id, SUM(a.amount) {CART_JOIN} JOIN allocations a ON a.part_id=pt.id {where} GROUP BY a.person_id", rng)}
    by_cat = [dict(r) for r in con.execute(
        f"SELECT e.category, SUM(pt.amount) amount, COUNT(DISTINCT e.id) n {CART_JOIN} {where}"
        f" GROUP BY e.category ORDER BY amount DESC", rng)]
    by_day = [dict(r) for r in con.execute(
        f"SELECT substr({CART_AT},1,10) day, SUM(pt.amount) amount {CART_JOIN} {where} GROUP BY day ORDER BY day", rng)]
    top = [dict(r) for r in con.execute(
        f"SELECT COALESCE(o.merchant, e.merchant) merchant, MAX(e.category) category, SUM(pt.amount) amount,"
        f" COUNT(DISTINCT COALESCE(o.id, e.id)) n {CART_JOIN} {where} GROUP BY 1 ORDER BY amount DESC LIMIT 6", rng)]
    orders = con.execute(f"SELECT COUNT(DISTINCT COALESCE(o.id, e.id)) {CART_JOIN} {where}", rng).fetchone()[0]
    # What was left out of the total this month, so the number can be checked by hand.
    # Combined orders count too (an ignored combined order is left out); their originals are 'merged', never listed here.
    excluded = {r["status"]: {"n": r["n"], "amount": r["amount"]} for r in con.execute(
        "SELECT status, COUNT(*) n, SUM(total) amount FROM expenses WHERE status IN ('ignored','linked')"
        " AND occurred_at BETWEEN ? AND ? GROUP BY status", rng)}
    # Carts charged entirely to guests (a friend's order the owner paid for) pass through the flat's money but aren't
    # flat spending: reported on their own so the hero number can be read both ways. 'total' is unchanged.
    guest_total = con.execute(
        f"SELECT COALESCE(SUM(a.amount),0) {CART_JOIN} JOIN allocations a ON a.part_id=pt.id"
        f" JOIN people gp ON gp.id=a.person_id AND COALESCE(gp.guest,0)=1 {where}", rng).fetchone()[0]
    month_todo = con.execute(
        "SELECT COUNT(*), COALESCE(SUM(total),0) FROM expenses WHERE status IN ('unassigned','review')"
        " AND occurred_at BETWEEN ? AND ?", rng).fetchone()
    todo = todo_counts(con)
    return {"month": month, "total": total, "flat_total": total - guest_total, "guest_total": guest_total, "orders": orders, "per_person": per_person, "by_category": by_cat,
            "by_day": by_day, "excluded": excluded,
            "month_unassigned_count": month_todo[0], "month_unassigned_amount": month_todo[1],
            # To assign is one list across all months (the inbox), so the badge and cards use the all-time count.
            "unassigned_count": todo["count"], "unassigned_amount": todo["amount"], "top_merchants": top}


def category_totals_to_day(con, month, upto_day):
    """Category totals for the first `upto_day` days of a month, same counting rules as month_summary. Small payload
    for the phone home's like-for-like deltas (replaces downloading the whole expense list)."""
    rng = (month, month + "~")
    where = f"WHERE {COUNTED} AND {CART_AT} BETWEEN ? AND ? AND CAST(substr({CART_AT},9,2) AS INTEGER) <= ?"
    return {r[0] or "Other": r[1] for r in con.execute(
        f"SELECT e.category, SUM(pt.amount) {CART_JOIN} {where} GROUP BY e.category", (*rng, int(upto_day)))}


def todo_counts(con):
    # total is kept equal to lifecycle.expense_net() by the linker (refunds netted once, in app/lifecycle.py)
    r = con.execute("SELECT COUNT(*), COALESCE(SUM(total),0) FROM expenses WHERE status IN ('unassigned','review')").fetchone()
    return {"count": r[0], "amount": r[1]}


def statement(con, person_id, month=None):
    """Chronological charges and payments with a running balance. Carts are dated by the payment they came from."""
    rows = []
    for r in con.execute(f"SELECT e.id eid, {CART_AT} at, e.merchant, pt.label, a.amount, e.category,"
                         f" (SELECT COUNT(*) FROM allocations a2 WHERE a2.part_id=pt.id) shared_with"
                         f" {CART_JOIN} JOIN allocations a ON a.part_id=pt.id"
                         f" WHERE a.person_id=? AND a.amount<>0 AND {COUNTED}", (person_id,)):
        rows.append({"type": "charge", "at": r["at"], "expense_id": r["eid"], "merchant": r["merchant"],
                     "label": r["label"], "amount": r["amount"], "category": r["category"],
                     "shared_with": r["shared_with"]})
    names = {r[0]: r[1] for r in con.execute("SELECT id, name FROM people")}
    owner = con.execute("SELECT id FROM people WHERE is_owner=1 ORDER BY id LIMIT 1").fetchone()
    for r in con.execute("SELECT * FROM payments WHERE person_id=? OR to_person=?", (person_id, person_id)):
        if r["person_id"] == person_id:
            to = r["to_person"] or (owner[0] if owner else None)
            rows.append({"type": "payment", "at": r["paid_on"], "id": r["id"], "amount": r["amount"], "note": r["note"],
                         "to": to, "to_name": names.get(to)})
        else:  # money a flatmate paid to this person: this person now holds it, so it raises the balance
            rows.append({"type": "received", "at": r["paid_on"], "id": r["id"], "amount": r["amount"], "note": r["note"],
                         "from": r["person_id"], "from_name": names.get(r["person_id"])})
    whole = {}
    for r in con.execute(f"SELECT e.id eid, {CART_AT} at, e.merchant, e.category, e.paid_by e_paid_by, pt.label, pt.amount"
                         f" {CART_JOIN} WHERE {CART_PAYER}=? AND pt.amount<>0 AND {COUNTED}", (person_id,)):
        if r["e_paid_by"]:  # whole bill: one row per order (per payment date for a combined order)
            w = whole.setdefault((r["eid"], r["at"]), {"type": "fronted", "at": r["at"], "expense_id": r["eid"],
                                                       "merchant": r["merchant"], "amount": 0, "category": r["category"]})
            w["amount"] += r["amount"]
        else:
            rows.append({"type": "fronted", "at": r["at"], "expense_id": r["eid"], "merchant": r["merchant"],
                         "label": r["label"], "amount": r["amount"], "category": r["category"]})
    rows += list(whole.values())
    rows.sort(key=lambda r: (r["at"], r["type"] != "charge"))
    bal = 0
    for r in rows:
        bal += r["amount"] if r["type"] in ("charge", "received") else -r["amount"]  # payments and fronted bills reduce it
        r["balance"] = bal
    if month:
        rows = [r for r in rows if r["at"].startswith(month)]
    return list(reversed(rows))


def expense_detail(con, eid):
    e = dict(con.execute("SELECT * FROM expenses WHERE id=?", (eid,)).fetchone())
    e.pop("approved_snapshot", None)  # internal: the approved version kept while a re-edit is pending
    e["parts"] = []
    for p in con.execute("SELECT * FROM parts WHERE expense_id=? ORDER BY position", (eid,)):
        d = dict(p)
        d["items"] = json.loads(d.pop("items_json") or "[]")
        d["allocations"] = {r["person_id"]: r["amount"] for r in
                            con.execute("SELECT * FROM allocations WHERE part_id=?", (p["id"],))}
        e["parts"].append(d)
    e["linked"] = [dict(r) for r in con.execute("SELECT id, merchant, total, occurred_at, payment_method FROM expenses"
                                                " WHERE linked_to=? AND status='linked'", (eid,))]
    e["merged"] = [dict(r) for r in con.execute("SELECT id, merchant, total, occurred_at, payment_method FROM expenses"
                                                " WHERE linked_to=? AND status='merged' ORDER BY occurred_at", (eid,))]
    # The total shown is the lifecycle's net (app/lifecycle.py, the one owner of refund netting): a cancelled or
    # refunded booking shows what it really cost, with the original charge and any refund still on its way.
    from . import lifecycle
    net = lifecycle.expense_net(con, eid)
    lc = con.execute("SELECT id, state, flag, charged, refunded, fees, pending, expected_by FROM lifecycles"
                     " WHERE expense_id=? AND state!='merged' ORDER BY id LIMIT 1", (eid,)).fetchone()
    e["gross_total"] = lc["charged"] if lc and lc["charged"] else e["total"]
    if net is not None:
        e["total"] = net
    e["lifecycle"] = dict(lc) if lc else None
    e["edited"] = con.execute("SELECT COUNT(*) FROM changes WHERE entity='expense' AND entity_id=? AND action NOT IN ('create','assign')",
                              (eid,)).fetchone()[0]  # D9: show "edited" on the row; the history says what changed
    return e


# ---------- pairwise debts and settle-up ----------

def pairwise_debts(con):
    """Who owes whom directly, in paise, netted per pair: [{"from": id, "to": id, "amount": paise}].
    Each cart's share is owed to whoever paid that cart (CART_PAYER; NULL = the owner); payments recorded
    in the app go to their receiver (to_person; NULL = the owner). Unlike balances(), which routes everything through the owner, a flatmate who
    fronted a bill is owed directly by the others on it. Per person the net equals balances()' outstanding."""
    owner = con.execute("SELECT id FROM people WHERE is_owner=1 ORDER BY id LIMIT 1").fetchone()
    owner_id = owner[0] if owner else None
    owed = {}  # (debtor, creditor) -> paise

    def add(debtor, creditor, amt):
        if debtor is None or creditor is None or debtor == creditor or not amt:
            return
        owed[(debtor, creditor)] = owed.get((debtor, creditor), 0) + amt

    for r in con.execute(f"SELECT a.person_id, COALESCE({CART_PAYER}, ?) payer, SUM(a.amount)"
                         f" {CART_JOIN} JOIN allocations a ON a.part_id=pt.id WHERE {COUNTED} GROUP BY 1, 2",
                         [owner_id]):
        add(r[0], r[1], r[2])
    for pid, to, amt in con.execute("SELECT person_id, COALESCE(to_person, ?), SUM(amount) FROM payments GROUP BY 1, 2",
                                    [owner_id]):
        add(pid, to, -amt)
    edges = {}
    for a, b in sorted({tuple(sorted(k)) for k in owed}):
        net = owed.get((a, b), 0) - owed.get((b, a), 0)
        if net > 0:
            edges[(a, b)] = net
        elif net < 0:
            edges[(b, a)] = -net
    _cancel_cycles(edges)
    return [{"from": a, "to": b, "amount": v} for (a, b), v in sorted(edges.items(), key=lambda kv: tuple(sorted(kv[0])))]


def _cancel_cycles(edges):
    """Remove debt cycles (A owes B, B owes C, C owes A) in place by taking the smallest edge off each cycle. Every
    person's net position is unchanged. Payments between flatmates otherwise leave a loop that nets to zero
    but still shows as debts. Deterministic: nodes and edges are visited in sorted order."""
    while True:
        adj = {}
        for (a, b) in sorted(edges):
            adj.setdefault(a, []).append(b)
        cycle, state = None, {}  # state: 1 = on the current path, 2 = done

        def dfs(u, path):
            nonlocal cycle
            state[u] = 1
            path.append(u)
            for v in adj.get(u, []):
                if cycle:
                    return
                if state.get(v) == 1:
                    cycle = path[path.index(v):] + [v]
                    return
                if not state.get(v):
                    dfs(v, path)
            path.pop()
            state[u] = 2

        for n in sorted(adj):
            if not state.get(n) and not cycle:
                dfs(n, [])
        if not cycle:
            return
        pairs = list(zip(cycle, cycle[1:]))
        m = min(edges[p] for p in pairs)
        for p in pairs:
            edges[p] -= m
            if not edges[p]:
                del edges[p]


def net_positions(debts):
    """Per person: paise owed minus paise owed to them (positive = owes). Sums to zero."""
    net = {}
    for d in debts:
        net[d["from"]] = net.get(d["from"], 0) + d["amount"]
        net[d["to"]] = net.get(d["to"], 0) - d["amount"]
    return {k: v for k, v in net.items() if v}


def minimise_transfers(net):
    """Greedy settle-up plan from net positions {person: paise, positive = owes}: repeatedly the biggest debtor
    pays the biggest creditor min(debt, credit). Integer paise; ties break by lower person id, so the plan is
    deterministic. At most n-1 transfers, and applying them zeroes every position."""
    if sum(net.values()) != 0:
        raise ValueError("net positions must sum to zero")
    debt = {p: v for p, v in net.items() if v > 0}
    cred = {p: -v for p, v in net.items() if v < 0}
    plan = []
    while debt and cred:
        d = min(debt, key=lambda p: (-debt[p], p))
        c = min(cred, key=lambda p: (-cred[p], p))
        amt = min(debt[d], cred[c])
        plan.append({"from": d, "to": c, "amount": amt})
        debt[d] -= amt
        cred[c] -= amt
        if not debt[d]:
            del debt[d]
        if not cred[c]:
            del cred[c]
    return plan


def settle_up(con):
    """Pairwise debts, net positions and a minimum-transfer plan, with names for display."""
    debts = pairwise_debts(con)
    net = net_positions(debts)
    names = {r[0]: r[1] for r in con.execute("SELECT id, name FROM people")}

    def named(rows):
        return [{**r, "from_name": names.get(r["from"], "?"), "to_name": names.get(r["to"], "?")} for r in rows]

    return {"pairwise": named(debts),
            "net": [{"id": p, "name": names.get(p, "?"), "net": v} for p, v in sorted(net.items())],
            "plan": named(minimise_transfers(net))}
