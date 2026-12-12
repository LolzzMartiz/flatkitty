"""Nebula: the owner's personal money map, built from the same mail FlatSplit reads. All amounts in paise.

Every email is read once. A spend becomes a flat expense (for splitting) *and* a personal transaction that mirrors
it. Money in, self-transfers, card-bill payments, ATM cash and investments are personal only, so they never land
in the flat's To assign list.

Two numbers per spend, so a flat order isn't counted as all yours:
  cost  = what it really cost you: the order total minus what flatmates were assigned (your share)
  cash  = what left your account: the order total minus what a flatmate paid directly
"""
import re
from datetime import datetime, timedelta

from . import brain, config, extract

DUP_WINDOW = timedelta(days=2)
DUP_TOLERANCE = 200  # paise: CRED's receipt and the bank's debit for the same card bill differ by a rupee


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _dt(s):
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=datetime.now().astimezone().tzinfo)


def _insert(con, t):
    cols = ["msg_id", "account", "expense_id", "direction", "merchant", "merchant_key", "category", "category_source",
            "occurred_at", "amount", "method", "instrument", "summary", "note", "status", "person_id", "payment_id", "source", "linked_to", "payee", "mandate_ref"]
    t.setdefault("status", "ok")
    if t.get("occurred_at"):
        from .ledger import local_at  # late import: ledger is plain functions, but keep money's import list unchanged
        t["occurred_at"] = local_at(t["occurred_at"])  # month totals bucket by the date's text: keep it local time
    vals = [t.get(c) for c in cols]
    return con.execute(f"INSERT INTO txns({','.join(cols)}, created_at, updated_at) VALUES({','.join('?' * len(cols))},?,?)",
                       (*vals, now(), now())).lastrowid


# ---------- routing: what is a flat expense and what is personal only ----------

TOPUP_LEG = re.compile(r"paytm[\s-]*add[\s-]*money|addmoney@", re.I)
def personal_only(con, rec):
    """Before a parsed spend becomes a flat expense: money you only moved (your own card bill, a transfer to yourself,
    an investment) or took out as cash is never a shared flat spend. Returns a skip record carrying the personal
    transaction, or None to carry on as a flat expense."""
    m = rec.get("money") if "skip" in rec else None
    if m:  # money in from your own name (a transfer between your accounts) is not income
        if m.get("direction") == "in" and not m.get("effect") and brain.is_self(con, m["merchant"], exact=True):
            m.update(effect="transfer", summary="Transfer from your own account")
            return rec
        return None
    if rec.get("kind") != "payment_alert":
        return None
    text = f"{rec['merchant']} {rec.get('hint', '')}"
    rule = config.rule_category(text)
    key = brain.payee_key("out", rec["merchant"], rec.get("payee"))
    mem = None if brain.is_generic_key(key) else brain.remembered(con, key)
    taught_spend = bool(mem and mem["source"] == "you" and mem["category"] not in config.NOT_SPENDING)
    # A bare "Dreamplug" payee is CRED: a small amount is usually a CRED purchase or fee, not the card bill.
    says_bill = re.search(r"credit card bill|card bill|cc bill|cred\.?club|cred club", text.lower())
    why = None
    if brain.is_self(con, rec["merchant"]):
        why = "transfer to your own account"
    elif taught_spend:  # you said this payee is a real spend: it stays a flat expense
        why = None
    elif TOPUP_LEG.search(text):  # the bank leg of a wallet top-up: the wallet's own mail adds no second record
        why = "wallet top-up (moving your own money)"
        rec["hint"] = "self wallet " + rec.get("hint", "")
    elif rule == "Self Transfer" and (says_bill or rec["total"] >= 100000):
        why = "credit card bill payment"
        rec["hint"] = "card bill " + rec.get("hint", "")
    elif rule == "Investments":
        why = "investment"
    elif rec["merchant"] == "ATM cash":
        why = "ATM cash withdrawal"
    if not why:
        return None
    m = {"direction": "out", "merchant": rec["merchant"], "total": rec["total"], "occurred_at": rec["occurred_at"],
         "payment_method": rec.get("payment_method", ""), "instrument": rec.get("instrument", ""),
         "summary": why[0].upper() + why[1:], "hint": rec.get("hint", ""), "parser": rec.get("parser", ""),
         "payee": rec.get("payee"), "mandate_ref": rec.get("mandate_ref")}
    return {"skip": f"{why} (personal tracker)", "money": m}


# ---------- recording ----------

def prepare_spend(con, rec, reader=None):
    """Decide the personal category of a spend before anything is written. The local AI can take minutes; sync
    calls this first so the database isn't held locked (the owner's own edits would fail meanwhile)."""
    t = {"direction": "out", "merchant": rec["merchant"], "amount": rec["total"], "method": rec.get("payment_method") or "",
         "summary": rec.get("summary", "") or rec.get("note", "") or "", "payee": rec.get("payee")}
    brain.decide(con, t, reader, ai_category=rec.get("ai_category"),
                 flat_category=rec.get("category") or config.category_for(rec["merchant"]), hint=rec.get("hint", ""),
                 mirror=True)
    return {k: t.get(k) for k in ("category", "category_source", "merchant_key", "person_id")}


def record_spend(con, eid, rec=None, reader=None, decided=None):
    """Mirror a flat expense (email or manual) as a personal spend. Combined orders are a flat-only view: the
    original orders inside them are the real payments, so they keep their own transactions."""
    e = con.execute("SELECT * FROM expenses WHERE id=?", (eid,)).fetchone()
    if not e or e["source"] == "combined" or con.execute("SELECT 1 FROM txns WHERE expense_id=?", (eid,)).fetchone():
        return None
    rec = rec or {}
    t = {"msg_id": e["msg_id"], "account": e["account"], "expense_id": eid, "direction": "out", "merchant": e["merchant"],
         "occurred_at": e["occurred_at"], "amount": e["total"], "method": e["payment_method"] or "",
         "instrument": rec.get("instrument", ""), "summary": rec.get("summary", "") or (e["note"] or ""),
         "source": e["source"], "payee": rec.get("payee"), "mandate_ref": rec.get("mandate_ref")}
    if decided:
        t.update(decided)
    else:
        brain.decide(con, t, reader, ai_category=rec.get("ai_category"), flat_category=e["category"],
                     hint=rec.get("hint", ""), mirror=True)
    return _insert(con, t)


def record_money(con, m, msg_id=None, account=None, reader=None, source="email", lc=None):
    """A personal-only transaction (money in, self-transfer, card bill, ATM, investment).
    A reversal or failed debit first cancels the expense it undoes. A refund goes to the lifecycle linker
    (app/lifecycle.py, the one owner of refund netting), which nets it into its flat expense once, even when the
    merchant's mail and the bank's credit both arrive. When it was netted, the money-back row is kept but excluded,
    so it isn't counted twice. lc: the extractor's lifecycle fields (rec["lifecycle"])."""
    if msg_id and con.execute("SELECT 1 FROM txns WHERE msg_id=? AND expense_id IS NULL", (msg_id,)).fetchone():
        return None
    from . import ledger, lifecycle_wire  # late import: ledger is imported by modules money imports
    applied = t_dup = None
    if m.get("effect") in ("reversal", "failed"):
        applied = ledger.cancel_reversed(con, m)
        if not applied and m.get("effect") == "reversal" and m.get("direction") == "in":
            applied = lifecycle_wire.on_money(con, m, lc, msg_id)
    elif m.get("effect") == "refund" and m.get("direction") == "in":
        # The merchant's refund mail and the bank's refund credit are one refund: the linker pairs them (counted
        # once); the second money-back row is shown as a duplicate of the first.
        twin = con.execute("SELECT id FROM txns WHERE direction='in' AND amount=? AND note LIKE 'Refund applied to flat expense%'"
                           " AND occurred_at>=?", (m["total"], (_dt(m["occurred_at"]) - timedelta(days=7)).isoformat())).fetchone()
        if twin:
            t_dup = {"status": "duplicate", "linked_to": twin["id"]}
        applied = lifecycle_wire.on_money(con, m, lc, msg_id)
    if not applied and not t_dup and m["direction"] == "in" and m.get("effect") in ("refund", "income", None):
        twin = notice_twin(con, m, msg_id)
        if twin:
            t_dup = {"status": "duplicate", "linked_to": twin["id"]}
    if m.get("cancel_only"):
        return None
    t = {"msg_id": msg_id, "account": account, "direction": m["direction"], "merchant": m["merchant"][:60],
         "occurred_at": m["occurred_at"], "amount": m["total"], "method": m.get("payment_method", ""),
         "instrument": m.get("instrument", ""), "summary": m.get("summary", ""), "source": source,
         "note": m.get("note", ""), "payee": m.get("payee"), "mandate_ref": m.get("mandate_ref")}
    if t_dup:
        t.update(t_dup, note=NOTE_SAME_REFUND)
    if applied and not t_dup:
        t.update(status="excluded", note=f"{'Refund applied to' if m.get('effect') == 'refund' else 'Cancels'} flat expense #{applied}")  # SYSTEM_NOTE_RE
    if m.get("category"):
        t.update(category=m["category"], category_source="manual", person_id=m.get("person_id"),
                 merchant_key=brain.payee_key(t["direction"], t["merchant"], t.get("payee")))
    else:
        brain.decide(con, t, reader, hint=m.get("hint", ""))
    tid = _insert(con, t)
    if not applied and not t_dup:
        link_duplicate(con, tid)
    return tid


def _sender(con, msg_id):
    r = con.execute("SELECT sender FROM emails WHERE msg_id=?", (msg_id,)).fetchone() if msg_id else None
    return (r and r[0]) or None


def link_duplicate(con, tid):
    """Two emails about the same movement (CRED's receipt and the bank's debit for one card bill; two credit alerts
    from different senders) are shown once. Only personal-only transactions from email: flat spends are
    de-duplicated by the flat ledger already, and a cash entry you typed is never a duplicate.
    Two mails from the same sender are two movements (two ₹100 cashbacks six minutes apart), not one."""
    t = con.execute("SELECT * FROM txns WHERE id=?", (tid,)).fetchone()
    if t["source"] != "email":
        return None
    at = _dt(t["occurred_at"])
    lo, hi = (at - DUP_WINDOW).isoformat(), (at + DUP_WINDOW).isoformat()
    for c in con.execute("SELECT * FROM txns WHERE id<>? AND expense_id IS NULL AND direction=? AND status='ok'"
                         " AND source='email' AND ABS(amount-?)<=? AND occurred_at BETWEEN ? AND ?"
                         " AND COALESCE(msg_id,'')<>COALESCE(?,'-') ORDER BY occurred_at",
                         (tid, t["direction"], t["amount"], DUP_TOLERANCE, lo, hi, t["msg_id"])):
        c_at = _dt(c["occurred_at"])
        self_move = c["category"] == t["category"] == "Self Transfer"
        same_payee = (c["merchant_key"] == t["merchant_key"] and c["amount"] == t["amount"]
                      and abs(c_at - at) <= timedelta(minutes=30))
        if same_payee and not self_move:
            s1, s2 = _sender(con, c["msg_id"]), _sender(con, t["msg_id"])
            if s1 and s1 == s2:
                continue
        if self_move or same_payee:
            dup, keep = (t, c) if at >= c_at else (c, t)  # the later one is the copy
            con.execute("UPDATE txns SET status='duplicate', linked_to=?, updated_at=? WHERE id=?", (keep["id"], now(), dup["id"]))
            return keep["id"]
    return None


# ---------- the same payment seen twice (rescan / second mailbox / order mail vs bank alert) ----------

SAME_ALERT_WINDOW = timedelta(minutes=2)  # one bank alert delivered to two mailboxes carries the same minute


NOTICE_SUMMARY = ("Refund from ", "Cashback credited")
NOTICE_PARSERS = ("rule:merchant_refund", "rule:cashback")
NOTICE_WINDOW = timedelta(days=7)


# Notes the code writes itself (not owner decisions). A reprocess drops rows carrying only these.
NOTE_SAME_REFUND = "Same refund as an earlier notice"
# Exact shapes only: a loose prefix ("In ", "Charged in ") would class owner notes like "In lieu of rent" as ours
# and a reprocess would delete them (R2 audit 2026-12-06).
SYSTEM_NOTE_RE = re.compile(
    r"^(?:(?:Refund applied to|Cancels) flat expense #\d+"
    r"|" + re.escape(NOTE_SAME_REFUND) +
    r"|Charged in [A-Z]{3} [\d,]+\.\d{2}; check the rupee amount"
    r"|In [A-Z]{3} [\d,]+\.\d{2}, not rupees)$")


def is_system_note(note):
    return bool(note) and bool(SYSTEM_NOTE_RE.match(note))


def backfill_note_user(con):
    """Rows saved before txns.note_user existed: a note that isn't exactly one of ours was typed by the owner."""
    for tid, note in con.execute("SELECT id, note FROM txns WHERE COALESCE(note,'')<>''").fetchall():
        if not is_system_note(note):
            con.execute("UPDATE txns SET note_user=1 WHERE id=?", (tid,))


def notice_twin(con, m, msg_id=None):
    """Money in that is one more copy of an earlier money-in row: a merchant's refund mail (or a CRED cashback mail)
    and the bank's credit alert for the same payment (a refund mail already netted into its order still counts). Same amount, compatible payer, within a week, and exactly one
    of the two is the merchant-side notice (two bank credits of one amount stay two incomes). Returns the txn or None."""
    new_notice = m.get("parser") in NOTICE_PARSERS
    at = _dt(m["occurred_at"])
    mine = brain.key_for(m["merchant"])
    for c in con.execute("SELECT id, merchant, summary, occurred_at, status FROM txns WHERE direction='in' AND amount=? AND source<>'manual'"
                         " AND (status NOT IN ('excluded','duplicate') OR note LIKE 'Refund applied to flat expense%')"
                         " AND occurred_at BETWEEN ? AND ?"
                         " AND COALESCE(msg_id,'')<>COALESCE(?,'-') ORDER BY occurred_at",
                         (m["total"], (at - NOTICE_WINDOW).isoformat(), (at + NOTICE_WINDOW).isoformat(), msg_id)):
        if new_notice == (c["summary"] or "").startswith(NOTICE_SUMMARY):
            continue
        # a notice absorbs at most ONE bank credit (and a credit joins at most one notice): the next one is a new payment
        if con.execute("SELECT 1 FROM txns WHERE status='duplicate' AND linked_to=? AND COALESCE(msg_id,'')<>COALESCE(?,'-')",
                       (c["id"], msg_id)).fetchone():
            continue
        ka, kb = _brand(m["merchant"]), _brand(c["merchant"])
        if (ka or kb) and ka != kb:
            continue
        if not ka and mine != brain.key_for(c["merchant"]):
            continue
        return c
    return None


def _brand(name):
    """Canonical brand of a merchant string through the alert parser's alias table; None when unrecognised."""
    low = (name or "").lower()
    for frag, canon in extract.MERCHANT_WORDS:
        if frag in low:
            return "swiggy" if canon.lower() == "swiggy instamart" else canon.lower()
    return None


def _claimed(con, key, msg_id=None):
    """Alerts already folded into this counterpart (txn id) by this rule: a second alert of the same amount is
    a second payment unless the counterpart is itself an alert (then it is one more copy of that alert)."""
    return con.execute("SELECT COUNT(*) FROM emails WHERE detail LIKE ? AND msg_id<>?",
                       (f"same payment as txn #{key} %", msg_id or "-")).fetchone()[0]


def find_existing_payment(con, rec, msg_id=None):
    """A bank/card alert about a spend that is already in the ledger. Returns the matching txn (a Row) or None.
    Same direction and amount (paise tolerance), a recognised-compatible merchant, a different message, and
      - against an order mail / invoice (or anything that is not an alert): within ledger.MATCH_WINDOW (8 h), once
        per counterpart (one invoice absorbs one alert, two same-priced orders stay two);
      - against another alert: the same minute (+-2 min, the alert copied into two mailboxes) or the same
        reference number. Two alerts minutes apart with no shared reference are two charges (Oracle S$1.38 twice)."""
    from . import ledger
    if rec.get("kind") != "payment_alert" or rec.get("total", 0) <= 0:
        return None
    at = _dt(rec["occurred_at"])
    lo, hi = (at - ledger.MATCH_WINDOW).isoformat(), (at + ledger.MATCH_WINDOW).isoformat()
    mine = brain.key_for(rec["merchant"])
    best = None
    for c in con.execute(
            "SELECT t.id, t.merchant, t.occurred_at, t.amount, t.expense_id, e.kind e_kind, e.ref e_ref FROM txns t"
            " LEFT JOIN expenses e ON e.id=t.expense_id WHERE t.direction='out' AND t.source<>'manual'"
            " AND t.status<>'excluded' AND ABS(t.amount-?)<=? AND t.occurred_at BETWEEN ? AND ?"
            " AND COALESCE(t.msg_id,'')<>COALESCE(?,'-')", (rec["total"], ledger.MATCH_TOLERANCE, lo, hi, msg_id)):
        ka, kb = _brand(rec["merchant"]), _brand(c["merchant"])
        if (ka or kb) and ka != kb:
            continue  # a known brand against another name or brand (Swiggy vs Zomato): two spends
        if not ka and mine != brain.key_for(c["merchant"]):
            continue  # unrecognised names must still read as the same payee
        gap = abs(_dt(c["occurred_at"]) - at)
        if c["e_kind"] == "payment_alert" or c["expense_id"] is None:
            same_ref = bool(rec.get("ref") and c["e_ref"] and rec["ref"] == c["e_ref"])
            if gap > SAME_ALERT_WINDOW and not same_ref:
                continue
        elif _claimed(con, c["id"], msg_id) or (c["expense_id"] and ledger._has_alert(con, c["expense_id"])):
            continue
        if best is None or gap < best[0]:
            best = (gap, c)
    return best[1] if best else None


def ledger_will_link(con, twin):
    """True when the flat ledger itself links an alert to this counterpart (an unsplit/assigned/merged invoice that has
    no alert yet): that path keeps a 'linked' expense that is not counted, so the alert is left to it."""
    from . import ledger
    if not twin["expense_id"]:
        return False
    e = con.execute("SELECT kind, status FROM expenses WHERE id=?", (twin["expense_id"],)).fetchone()
    return bool(e and e["kind"] == "invoice" and e["status"] in ("unassigned", "review", "assigned", "merged")
                and not ledger._has_alert(con, twin["expense_id"]))


def absorb_alert(con, txn, rec):
    """The alert adds nothing new to the counterpart except how it was paid (and a card round-up on an unsplit invoice)."""
    from . import ledger
    if not txn["expense_id"]:
        return
    e = con.execute("SELECT * FROM expenses WHERE id=?", (txn["expense_id"],)).fetchone()
    if not e or e["kind"] != "invoice":
        return
    pm = rec.get("payment_method") or ""
    if pm and not (e["payment_method"] or ""):
        con.execute("UPDATE expenses SET payment_method=?, updated_at=? WHERE id=?", (pm, now(), e["id"]))
    ledger._take_paid_amount(con, e, {"total": rec["total"]})


def fix_same_sender_duplicates(con):
    """Undo duplicates the old rule made between two mails from the same sender (two separate cashbacks). Idempotent:
    the rule no longer makes such pairs, and a duplicate can't be set by hand."""
    for t in con.execute("SELECT t.id, t.linked_to, m1.sender s1, m2.sender s2 FROM txns t JOIN txns c ON c.id=t.linked_to"
                         " JOIN emails m1 ON m1.msg_id=t.msg_id JOIN emails m2 ON m2.msg_id=c.msg_id"
                         " WHERE t.status='duplicate' AND t.expense_id IS NULL AND t.category<>'Self Transfer'").fetchall():
        if t["s1"] and t["s1"] == t["s2"]:
            con.execute("UPDATE txns SET status='ok', linked_to=NULL, updated_at=? WHERE id=?", (now(), t["id"]))


def backfill(con):
    """Mirror every flat expense that has no personal transaction yet (first run, and anything added since)."""
    n = 0
    # Not 'linked' expenses (an alert folded into its order, a duplicate) and not charges a question holds back: the
    # dedup fix leaves them without a transaction on purpose, and the report layer would only drop the copy again.
    for (eid,) in con.execute("SELECT e.id FROM expenses e WHERE e.source<>'combined' AND e.status NOT IN ('linked','pending')"
                              " AND COALESCE(e.created_by,0) NOT IN"
                              " (SELECT id FROM people WHERE is_owner=0)"
                              " AND NOT (e.status='ignored' AND e.question_id IS NOT NULL) AND NOT EXISTS"
                              " (SELECT 1 FROM txns t WHERE t.expense_id=e.id)").fetchall():
        if record_spend(con, eid):
            n += 1
    return n


def forget_expense(con, eid):
    con.execute("DELETE FROM txns WHERE expense_id=?", (eid,))


# ---------- reporting ----------

def _owner(con):
    r = con.execute("SELECT id FROM people WHERE is_owner=1").fetchone()
    return r[0] if r else None


def ignored_duplicates(con):
    """{ignored expense id: the expense it repeats}. 'Ignored' in the flat ledger means either "personal, not a flat
    cost" (it stays your spend here) or "a second email about an order" ("payment successful" after "order
    confirmed", the gateway's receipt, a trip reminder). The second kind is recognised here so it isn't counted
    twice: same booking/order id in the subjects, or within 30 minutes for about the same amount (2%, at least ₹2)
    with the same merchant, or the other mail is a card/UPI alert or a payment gateway's receipt for it.
    In each group an order still counted in the flat ledger is kept; if all were ignored, the earliest is."""
    rows = [dict(r) for r in con.execute(
        "SELECT e.id, e.kind, e.merchant, e.total, e.occurred_at, e.status, m.subject, m.sender FROM expenses e"
        " LEFT JOIN emails m ON m.msg_id=e.msg_id WHERE e.source='email' AND e.status IN"
        " ('ignored','assigned','merged','unassigned','review') ORDER BY e.occurred_at, e.id")]
    if not any(r["status"] == "ignored" for r in rows):
        return {}
    for r in rows:
        r["at"], r["key"] = _dt(r["occurred_at"]), brain.key_for(r["merchant"])
        r["ref"] = extract.order_ref(r["subject"] or "")
        r["gw"] = any(g in (r["sender"] or "").lower() for g in ("razorpay", "payu", "cashfree", "ccavenue", "billdesk", "juspay"))
    parent = {r["id"]: r["id"] for r in rows}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def same(a, b):
        if a["ref"] and a["ref"] == b["ref"]:
            return True
        if abs(a["at"] - b["at"]) > timedelta(minutes=30):
            return False
        if abs(a["total"] - b["total"]) > max(200, 0.02 * max(a["total"], b["total"])):
            return False
        return a["key"] == b["key"] or a["gw"] or b["gw"] or a["kind"] != b["kind"]

    ign = [r for r in rows if r["status"] == "ignored"]
    for a in ign:  # every pair has at least one ignored side
        for b in rows:
            if b["id"] != a["id"] and same(a, b):
                parent[find(a["id"])] = find(b["id"])
    groups = {}
    for r in rows:
        groups.setdefault(find(r["id"]), []).append(r)
    out = {}
    for g in groups.values():
        if len(g) < 2:
            continue
        counted = [r for r in g if r["status"] != "ignored"]
        keep = counted[0] if counted else min(g, key=lambda r: (r["at"], r["kind"] != "payment_alert", r["id"]))
        for r in g:
            if r["status"] == "ignored" and r["id"] != keep["id"]:
                out[r["id"]] = keep["id"]
    return out


def lines(con, lo=None, hi=None):
    """Every personal transaction in [lo, hi] with its effective amount, cost (your share) and cash (left your account)."""
    owner = _owner(con)
    others = {r[0]: r[1] for r in con.execute(
        "SELECT pt.expense_id, SUM(a.amount) FROM allocations a JOIN parts pt ON pt.id=a.part_id"
        " WHERE a.person_id<>? GROUP BY pt.expense_id", (owner,))}
    fronted = {r[0]: r[1] for r in con.execute(
        "SELECT pt.expense_id, SUM(pt.amount) FROM parts pt WHERE pt.paid_by IS NOT NULL AND pt.paid_by<>?"
        " GROUP BY pt.expense_id", (owner,))}
    # A merged original's own carts inside its combined order: its cost and cash come from those carts, not from the
    # combined order's average (a cart a flatmate paid is theirs, not spread over every original).
    per_orig = {}
    for r in con.execute(
            "SELECT op.expense_id orig, pt.amount, CASE WHEN e.paid_by IS NOT NULL THEN e.paid_by ELSE pt.paid_by END payer,"
            " (SELECT COALESCE(SUM(a.amount),0) FROM allocations a WHERE a.part_id=pt.id AND a.person_id<>?) oth"
            " FROM parts pt JOIN parts op ON op.id=pt.merged_from JOIN expenses e ON e.id=pt.expense_id", (owner,)):
        o = per_orig.setdefault(r["orig"], {"amt": 0, "others": 0, "fronted": 0})
        o["amt"] += r["amount"]
        o["others"] += r["oth"]
        if r["payer"] and r["payer"] != owner:
            o["fronted"] += r["amount"]
    dups = ignored_duplicates(con)
    sql = ("SELECT t.*, e.total e_total, e.merchant e_merchant, e.occurred_at e_at, e.status e_status, e.linked_to e_parent,"
           " e.paid_by e_paid_by, e.category flat_category, e.source e_source, p.status p_status, p.total p_total,"
           " p.paid_by p_paid_by FROM txns t LEFT JOIN expenses e ON e.id=t.expense_id"
           " LEFT JOIN expenses p ON p.id=e.linked_to AND e.status='merged'"
           " WHERE COALESCE(e.occurred_at, t.occurred_at) BETWEEN ? AND ?")
    out = []
    for r in con.execute(sql, (lo or "0000", (hi or "9999") + "~")):
        d = dict(r)
        if d["expense_id"]:
            if d["e_total"] is None:  # the expense is gone (deleted manual expense)
                continue
            if d["e_status"] == "pending":  # a member's edit is waiting for approval: not the owner's spend yet
                continue
            d["amount"], d["merchant"], d["occurred_at"] = d["e_total"], d["e_merchant"], d["e_at"]
            if d["e_status"] == "linked" and d["status"] == "ok":
                d["status"] = "duplicate"  # the flat ledger matched this alert to its invoice: counted once
            # The flat order that carries the split: a combined order for a merged original, else itself.
            merged = d["e_status"] == "merged"
            base_id = d["e_parent"] if merged else d["expense_id"]
            base_total = d["p_total"] if merged else d["e_total"]
            base_status = d["p_status"] if merged else d["e_status"]
            base_paid_by = d["p_paid_by"] if merged else d["e_paid_by"]
            shared = base_status in ("unassigned", "review", "assigned") and base_total
            own = per_orig.get(d["expense_id"]) if merged else None
            if shared and own and own["amt"] == d["amount"]:  # its carts map back exactly: use them
                d["cost"], d["cash"] = d["amount"] - own["others"], d["amount"] - own["fronted"]
                d["flat"] = bool(own["others"] or own["fronted"])
            else:  # carts re-cut on the combined order (or not combined): the order's own fractions
                frac_others = (others.get(base_id, 0) / base_total) if shared else 0
                frac_fronted = (1 if base_paid_by and base_paid_by != owner else fronted.get(base_id, 0) / base_total) if shared else 0
                d["cost"] = round(d["amount"] * (1 - frac_others))
                d["cash"] = round(d["amount"] * (1 - frac_fronted))
                d["flat"] = bool(shared and (frac_others or frac_fronted))
            d["flat_expense_id"] = base_id
            if d["e_status"] == "ignored" and d["status"] == "ok" and d["expense_id"] in dups:
                d["status"] = "duplicate"  # another email about an order that is counted already
                d["linked_to_expense"] = dups[d["expense_id"]]
        else:
            d["cost"] = d["cash"] = d["amount"]
            d["flat"] = False
        # From Flatmates must say which flatmate; older rows without one are flagged, not hidden
        d["needs_person"] = d["direction"] == "in" and d["category"] == "From Flatmates" and not d.get("person_id")
        d["counted"] = d["status"] == "ok" and (
            d["category"] not in config.NOT_SPENDING if d["direction"] == "out" else d["category"] not in config.NOT_INCOME)
        for k in ("e_total", "e_merchant", "e_at", "e_status", "e_parent", "e_paid_by", "e_source", "p_status", "p_total", "p_paid_by"):
            d.pop(k, None)
        out.append(d)
    out.sort(key=lambda d: d["occurred_at"], reverse=True)
    return out


def _range(month):
    if not month or month == "all":
        return None, None
    return month, month


def summary(con, month):
    lo, hi = _range(month)
    rows = lines(con, lo, hi)
    out_ok = [r for r in rows if r["direction"] == "out" and r["status"] == "ok"]
    in_ok = [r for r in rows if r["direction"] == "in" and r["status"] == "ok"]
    spends = [r for r in out_ok if r["category"] not in config.NOT_SPENDING]
    your_spend = sum(r["cost"] for r in spends)
    paid_out = sum(r["cash"] for r in spends)
    income = sum(r["amount"] for r in in_ok if r["category"] not in config.NOT_INCOME)
    from_flatmates = sum(r["amount"] for r in in_ok if r["category"] == "From Flatmates")

    def group(items, key, val):
        g = {}
        for r in items:
            k = key(r)
            a = g.setdefault(k, {"amount": 0, "n": 0})
            a["amount"] += val(r)
            a["n"] += 1
        return g

    cats = group(spends, lambda r: r["category"], lambda r: r["cost"])
    by_category = sorted(({"category": k, **v, **config.category_meta(k)} for k, v in cats.items() if v["amount"]),
                         key=lambda x: -x["amount"])
    inc = group([r for r in in_ok], lambda r: r["category"], lambda r: r["amount"])
    income_by_category = sorted(({"category": k, **v, **config.category_meta(k, "in")} for k, v in inc.items()),
                                key=lambda x: -x["amount"])
    days = group(spends, lambda r: r["occurred_at"][:10], lambda r: r["cost"])
    by_day = [{"day": k, "amount": v["amount"]} for k, v in sorted(days.items())]
    merch = group(spends, lambda r: r["merchant"], lambda r: r["cost"])
    top = sorted(({"merchant": k, **v, "category": next(r["category"] for r in spends if r["merchant"] == k)}
                  for k, v in merch.items()), key=lambda x: -x["amount"])[:8]

    # Last 6 months for the trend, whatever month is selected.
    end = (month if month and month != "all" else datetime.now().strftime("%Y-%m"))
    y, m = map(int, end.split("-"))
    months = []
    for _ in range(6):
        months.append(f"{y:04d}-{m:02d}")
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    months.reverse()
    trend_rows = lines(con, months[0], months[-1])
    trend = []
    for mo in months:
        rr = [r for r in trend_rows if r["occurred_at"].startswith(mo) and r["counted"]]
        trend.append({"month": mo, "income": sum(r["amount"] for r in rr if r["direction"] == "in"),
                      "spend": sum(r["cost"] for r in rr if r["direction"] == "out"),
                      "paid_out": sum(r["cash"] for r in rr if r["direction"] == "out")})

    not_counted = [r for r in rows if not r["counted"]]
    # Flat orders not split yet count in full until you assign them: shown so the number reads as provisional.
    pending = con.execute("SELECT id FROM expenses WHERE status IN ('unassigned','review')").fetchall()
    pending = {r[0] for r in pending}
    pending_split = sum(r["cost"] for r in spends if r.get("flat_expense_id") in pending)
    return {
        "pending_split": pending_split,
        "month": month or "all", "your_spend": your_spend, "paid_out": paid_out,
        "for_flatmates": sum(max(r["cash"] - r["cost"], 0) for r in spends),
        "covered_by_flatmates": sum(max(r["cost"] - r["cash"], 0) for r in spends),
        "income": income, "from_flatmates": from_flatmates, "net": income - your_spend,
        "invested": sum(r["amount"] for r in out_ok if r["category"] == "Investments"),
        "self_moves": sum(r["amount"] for r in rows if r["status"] == "ok" and r["category"] == "Self Transfer"),
        "counts": {"spends": len(spends), "income": len([r for r in in_ok if r["category"] not in config.NOT_INCOME]),
                   "not_counted": len(not_counted), "uncategorised": len([r for r in out_ok if r["category"] == "Other"])
                   + len([r for r in in_ok if r["category"] == "Other Income"])},
        "by_category": by_category, "income_by_category": income_by_category, "by_day": by_day, "top_merchants": top,
        "trend": trend, "coverage": coverage(con, lo, hi),
        "months": [r[0] for r in con.execute(
            "SELECT DISTINCT substr(COALESCE(e.occurred_at, t.occurred_at),1,7) m FROM txns t"
            " LEFT JOIN expenses e ON e.id=t.expense_id ORDER BY m DESC") if r[0]],
    }


def coverage(con, lo, hi):
    """How much of the mail in this range was understood, so nothing is silently dropped."""
    args = (lo or "0000", (hi or "9999") + "~")
    r = con.execute("SELECT COUNT(*), SUM(status IN ('parsed','review')), SUM(status='error'),"
                    " SUM(status='ignored' AND detail LIKE '%personal tracker%'),"
                    " SUM(status='ignored' AND detail LIKE 'bank email without%')"
                    " FROM emails WHERE received_at BETWEEN ? AND ?", args).fetchone()
    # An email that failed before it could be fetched has no date: count it in every range, so it's never hidden.
    undated = con.execute("SELECT COUNT(*) FROM emails WHERE status='error' AND received_at IS NULL").fetchone()[0]
    return {"emails": r[0] or 0, "spends": r[1] or 0, "errors": (r[2] or 0) + undated, "money_only": r[3] or 0,
            "unread_bank": r[4] or 0}


def template_drift(con, since, threshold=2):
    """detector: a bank whose alerts stopped matching any template (HDFC changed its card alert on 2026-11-22
    and 0 of 18 were read). Returns [{"domain", "count"}] for bank sender domains with more than `threshold`
    "bank email without a recognised debit or credit" mails received since `since` (ISO time)."""
    out = {}
    for r in con.execute("SELECT sender FROM emails WHERE status='ignored' AND detail LIKE 'bank email without%'"
                         " AND received_at>=?", (since,)):
        dom = extract.sender_domain(r["sender"] or "")
        if dom:
            out[dom] = out.get(dom, 0) + 1
    return sorted(({"domain": d, "count": n} for d, n in out.items() if n > threshold), key=lambda x: -x["count"])


def detail(con, tid):
    t = con.execute("SELECT * FROM txns WHERE id=?", (tid,)).fetchone()
    if not t:
        return None
    at = t["occurred_at"]
    if t["expense_id"]:
        e = con.execute("SELECT occurred_at FROM expenses WHERE id=?", (t["expense_id"],)).fetchone()
        at = e["occurred_at"] if e else at
    row = next((r for r in lines(con, at[:10], at[:10]) if r["id"] == tid), None)
    if row:
        mem = brain.remembered(con, row["merchant_key"] or "")
        row["merchant_count"] = con.execute("SELECT COUNT(*) FROM txns WHERE merchant_key=?", (row["merchant_key"],)).fetchone()[0]
        row["taught"] = bool(mem and mem["source"] == "you")
        if row["msg_id"]:
            em = con.execute("SELECT sender, subject FROM emails WHERE msg_id=?", (row["msg_id"],)).fetchone()
            row["email"] = dict(em) if em else None
        if row["direction"] == "in" and not row["payment_id"] and row["person_id"]:
            row["covered_by"] = covering_payment(con, row["person_id"], row["amount"])
    return row


PAYMENT_WINDOW = timedelta(days=5)  # a recorded payment and its bank credit are the same money within +-5 days


def payment_for_credit(con, person_id, amount, occurred_at):
    """a payment you recorded by hand for this flatmate, within PAYMENT_WINDOW of the credit's date, that is
    not tied to a bank credit yet and has room for this amount. Linking the credit to it stops the money counting
    twice (once as income, once as the flat payment)."""
    at = _dt(occurred_at)
    best = None
    for p in con.execute("SELECT p.id, p.amount, p.paid_on, p.amount - COALESCE((SELECT SUM(t.amount) FROM txns t"
                         " WHERE t.payment_id=p.id),0) room FROM payments p WHERE p.person_id=? AND p.to_person IS NULL"
                         " ORDER BY p.paid_on", (person_id,)):
        gap = abs(_dt(p["paid_on"]) - at)
        if gap <= PAYMENT_WINDOW and p["room"] >= amount - 100 and (best is None or gap < best[0]):
            best = (gap, dict(p))
    return best[1] if best else None


def link_payment_to_credit(con, pid):
    """a payment was just recorded: tie it to the matching bank credit already in the ledger, if any."""
    p = con.execute("SELECT * FROM payments WHERE id=?", (pid,)).fetchone()
    if not p or p["to_person"] is not None or not p["person_id"]:
        return None
    lo, hi = (_dt(p["paid_on"]) - PAYMENT_WINDOW).isoformat(), (_dt(p["paid_on"]) + PAYMENT_WINDOW + timedelta(days=1)).isoformat()
    t = con.execute("SELECT id FROM txns WHERE direction='in' AND status='ok' AND payment_id IS NULL AND person_id=?"
                    " AND ABS(amount-?)<=100 AND occurred_at BETWEEN ? AND ? ORDER BY occurred_at LIMIT 1",
                    (p["person_id"], p["amount"], lo, hi)).fetchone()
    if t:
        con.execute("UPDATE txns SET payment_id=?, category='From Flatmates', updated_at=? WHERE id=?", (pid, now(), t["id"]))
        return t["id"]
    return None


def covering_payment(con, person_id, amount):
    """A payment you recorded by hand for this person that isn't tied to bank credits yet and has room for this
    amount (e.g. one ₹1,26,510 payment covering two credits of ₹80,000 and ₹46,510). Settling such a credit again
    would count the money twice; it should be linked to that payment instead."""
    best = None
    for p in con.execute("SELECT p.id, p.amount, p.paid_on, p.amount - COALESCE((SELECT SUM(t.amount) FROM txns t"
                         " WHERE t.payment_id=p.id),0) room FROM payments p WHERE p.person_id=? ORDER BY p.paid_on",
                         (person_id,)):
        if p["room"] >= amount - 100 and (best is None or p["room"] < best["room"]):
            best = dict(p)
    return best


def find(con, month=None, view=None, q=None, category=None):
    lo, hi = _range(month)
    rows = lines(con, lo, hi)
    if view == "out":
        rows = [r for r in rows if r["direction"] == "out" and r["counted"]]
    elif view == "in":
        rows = [r for r in rows if r["direction"] == "in" and r["counted"]]
    elif view == "flatmates":
        rows = [r for r in rows if r["category"] == "From Flatmates" and r["status"] == "ok"]
    elif view == "not_counted":
        rows = [r for r in rows if not r["counted"]]
    elif view == "uncategorised":
        rows = [r for r in rows if r["status"] == "ok" and r["category"] in ("Other", "Other Income")]
    if category:
        rows = [r for r in rows if r["category"] == category]
    if q:
        ql = q.lower().strip()
        num = re.sub(r"[₹,\s]", "", ql)
        amt = round(float(num) * 100) if re.fullmatch(r"\d+(\.\d{1,2})?", num) else None
        rows = [r for r in rows if ql in " ".join(str(r.get(k) or "") for k in
                                                  ("merchant", "category", "summary", "note", "method", "instrument")).lower()
                or (amt is not None and abs(r["amount"] - amt) <= 100)]
    return rows
