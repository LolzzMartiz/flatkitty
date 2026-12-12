"""Questions queue (2026-12-06): when the importer is not sure, it asks the owner instead of guessing, and learns.

Kinds
  possible_duplicate  several near-identical card charges (same merchant and amount within a few days, no reference
                      number): duplicates, card verification holds, or real separate charges?
  foreign_amount      a card alert in a foreign currency whose rupee amount the mail does not state: "SGD 1.38 = Rs X?"
  unclear_category    a payee whose category is unknown

Each answer is applied (marks duplicates / sets the rupee amount / sets the category) and stored as a learned rule in
the payee memory (`merchants`: key "dup:<payee>", "fx:<CUR>", or the usual "out:<payee>" through brain.teach), so the
same pattern resolves itself next time. Amounts are paise. Identical in the personal app and in the SaaS build; in the
SaaS build every household has its own database, so a household only ever sees its own questions.
"""
import json
import re
from datetime import timedelta

from . import brain, ledger

DUP_WINDOW = timedelta(days=4)
QUICK_REPEAT = timedelta(minutes=15)
TINY_INR = 1000          # Rs 10: card verification holds are usually a rupee or a few
TINY_FX_MINOR = 500      # 5.00 in the foreign currency
# Rough rupees per unit, used only to show an approximate amount until the owner confirms one.
FX_DEFAULT = {"USD": 85.0, "EUR": 92.0, "GBP": 108.0, "AED": 23.0, "SGD": 64.0, "AUD": 55.0, "CAD": 62.0,
              "CHF": 95.0, "JPY": 0.57}

DUP_OPTIONS = [{"id": "dup", "label": "Duplicates: keep the first, drop the rest"},
               {"id": "hold", "label": "Card verification holds: none is a real spend"},
               {"id": "separate", "label": "All separate real charges"}]
FX_OPTIONS = [{"id": "accept", "label": "Yes, about this rupee amount"},
              {"id": "custom", "label": "Enter the rupee amount", "needs_value": True}]


def _now():
    return ledger.now()


def _rupees(paise):
    return f"{paise / 100:,.2f}"


# ---------- storage ----------

def open_question(con, kind, dedupe_key, title, detail, items, options, suggested):
    """One open question per dedupe_key: a second alert of the same pattern joins it instead of asking again.
    Returns (id, created)."""
    row = con.execute("SELECT * FROM questions WHERE dedupe_key=? AND status='open'", (dedupe_key,)).fetchone()
    if row:
        have = json.loads(row["items"] or "[]")
        merged = have + [i for i in items if i not in have]
        n = len(merged)
        new_title = re.sub(r"^\d+ ", f"{n} ", title) if kind == "possible_duplicate" else row["title"]
        con.execute("UPDATE questions SET items=?, title=?, suggested=COALESCE(?, suggested), updated_at=? WHERE id=?",
                    (json.dumps(merged), new_title, suggested, _now(), row["id"]))
        return row["id"], False
    cur = con.execute("INSERT INTO questions(kind, dedupe_key, status, title, detail, items, options, suggested, created_at,"
                      " updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (kind, dedupe_key, "open", title, detail, json.dumps(items), json.dumps(options), suggested,
                       _now(), _now()))
    return cur.lastrowid, True


def _item(con, ref):
    """Describe one involved item ({"type": "expense", "id": n} or "txn") for display."""
    if ref.get("type") == "txn":
        r = con.execute("SELECT id, merchant, amount total, occurred_at, status, category FROM txns WHERE id=?", (ref["id"],)).fetchone()
    else:
        r = con.execute("SELECT id, merchant, total, occurred_at, status, currency, fx_minor, approx FROM expenses WHERE id=?",
                        (ref["id"],)).fetchone()
    return dict(ref, **(dict(r) if r else {"missing": True}))


def _public(con, row):
    return {"id": row["id"], "kind": row["kind"], "status": row["status"], "title": row["title"], "detail": row["detail"],
            "items": [_item(con, i) for i in json.loads(row["items"] or "[]")], "options": json.loads(row["options"] or "[]"),
            "suggested": row["suggested"], "answer": row["answer"], "created_at": row["created_at"],
            "answered_at": row["answered_at"]}


def list_questions(con, status="open", limit=100):
    rows = con.execute("SELECT * FROM questions WHERE status=? ORDER BY id LIMIT ?", (status, limit)).fetchall()
    return [_public(con, r) for r in rows]


def counts(con):
    return {"open": con.execute("SELECT COUNT(*) FROM questions WHERE status='open'").fetchone()[0]}


# ---------- foreign currency ----------

def _learned_rate(con, cur):
    m = brain.remembered(con, f"fx:{cur}")
    if m and m["source"] == "you":
        try:
            return float(m["category"])
        except (TypeError, ValueError):
            return None
    return None


def normalise_foreign(con, rec):
    """A card alert in another currency carries the foreign number in `total`. Turn it into rupees before anything
    is matched or booked: the rupee amount the mail states, else the owner's learned rate, else a rough rate marked
    approximate (the question asks the owner to confirm)."""
    cur = (rec.get("currency") or "INR").upper()
    if rec.get("kind") != "payment_alert" or cur == "INR" or rec.get("fx_minor"):
        return rec
    rec = dict(rec)
    fx = rec["total"]
    rec["fx_minor"] = fx
    label = f"{cur} {fx / 100:,.2f}"
    if rec.get("inr_total"):
        rec.update(total=rec["inr_total"], approx=0, review=False,
                   note=f"Charged {label} (Rs {_rupees(rec['inr_total'])} per the alert)")
        return rec
    rate = _learned_rate(con, cur)
    rec["fx_learned"] = rate is not None
    rate = rate or FX_DEFAULT.get(cur)
    if not rate:
        return rec  # unknown currency: stays as before (review, amount to be fixed by hand)
    rec.update(total=max(int(round(fx * rate)), 1), approx=1, review=True,
               note=f"Charged {label}; about Rs {_rupees(int(round(fx * rate)))} (approximate)")
    return rec


def _ask_fx(con, eid, rec):
    cur, fx, mk = rec["currency"].upper(), rec["fx_minor"], brain.key_for(rec["merchant"])
    approx = rec["total"]
    open_question(con, "foreign_amount", f"fx:{mk}:{cur}:{fx}",
                  f"{cur} {fx / 100:,.2f} at {rec['merchant']}: is it about Rs {_rupees(approx)}?",
                  "The card alert gives the foreign amount only. Confirm or correct the rupee amount; the rate is "
                  "remembered for the next foreign charge.",
                  [{"type": "expense", "id": eid}], FX_OPTIONS, "accept")


# ---------- repeated charges ----------

def _is_tiny(rec):
    return (rec["fx_minor"] <= TINY_FX_MINOR) if rec.get("fx_minor") else (rec["total"] <= TINY_INR)


def _held(e):
    return e["status"] in ("linked", "ignored") and e["question_id"] is not None


def _hold(con, eid, status, keep=None, qid=None):
    con.execute("UPDATE expenses SET status=?, linked_to=?, question_id=?, updated_at=? WHERE id=?",
                (status, keep, qid, _now(), eid))
    con.execute("DELETE FROM txns WHERE expense_id=?", (eid,))


def _similar(con, eid, rec, at):
    fx = bool(rec.get("fx_minor"))
    cur, want = (rec["currency"].upper(), rec["fx_minor"]) if fx else ("INR", rec["total"])
    rows = con.execute("SELECT * FROM expenses WHERE id<>? AND kind='payment_alert' AND source IN ('email','sms')"
                       " AND COALESCE(ref,'')='' AND COALESCE(currency,'INR')=? AND " + ("fx_minor" if fx else "total") + "=?"
                       " AND (status IN ('unassigned','review') OR (status IN ('linked','ignored') AND question_id IS NOT NULL))",
                       (eid, cur, want)).fetchall()
    out = [r for r in rows if brain.key_for(r["merchant"]) == brain.key_for(rec["merchant"])
           and abs(ledger._dt(r["occurred_at"]) - at) <= DUP_WINDOW]
    return sorted(out, key=lambda r: (r["occurred_at"], r["id"]))


def _screen_repeat(con, eid, rec):
    """Same merchant + amount within DUP_WINDOW, card, no reference number: ask once. Tiny amounts (verification
    holds) are held back from To assign until answered; larger ones stay booked and the question lists them. A
    learned rule for the payee decides without asking. Returns True when the new expense was held."""
    if "card" not in (rec.get("payment_method") or "").lower() or rec.get("ref"):
        return False
    at = ledger._dt(rec["occurred_at"])
    mk = brain.key_for(rec["merchant"])
    rule = brain.remembered(con, f"dup:{mk}")
    rule = rule["category"] if rule and rule["source"] == "you" else None
    tiny = _is_tiny(rec)
    twins = _similar(con, eid, rec, at)
    if rule == "separate":
        return False
    if rule == "hold" and tiny:
        _hold(con, eid, "ignored", None, None)
        con.execute("UPDATE expenses SET question_id=0 WHERE id=?", (eid,))  # 0: held by a learned rule, no question
        return True
    if rule == "dup" and twins:
        _hold(con, eid, "linked", twins[0]["id"], None)
        con.execute("UPDATE expenses SET question_id=0 WHERE id=?", (eid,))
        return True
    quick = any(abs(ledger._dt(t["occurred_at"]) - at) <= QUICK_REPEAT for t in twins)
    if not twins or not (tiny or len(twins) >= 2 or quick):
        return False
    cur = rec["currency"].upper() if rec.get("fx_minor") else "INR"
    amt = f"{cur} {rec['fx_minor'] / 100:,.2f}" if rec.get("fx_minor") else f"Rs {_rupees(rec['total'])}"
    items = [{"type": "expense", "id": t["id"]} for t in twins] + [{"type": "expense", "id": eid}]
    qid, _ = open_question(
        con, "possible_duplicate", f"dup:{mk}:{cur}:{rec.get('fx_minor') or rec['total']}",
        f"{len(items)} near-identical charges at {rec['merchant']}: {amt} each",
        "Same merchant and amount within a few days and no reference number. Tiny amounts like this are often card "
        "verification holds. Held charges stay out of To assign until you answer.",
        items, DUP_OPTIONS, "hold" if tiny else "dup")
    if tiny:
        _hold(con, eid, "linked", twins[0]["id"], qid)
    return tiny


def after_create(con, eid, rec):
    """Called right after ledger.create_expense for a new alert: store the foreign-amount facts, group repeated
    charges, raise the questions. Returns True when the expense is held (do not mirror it as a personal spend)."""
    e = con.execute("SELECT * FROM expenses WHERE id=?", (eid,)).fetchone()
    if not e or e["kind"] != "payment_alert" or e["status"] == "linked":
        return bool(e and e["status"] == "linked")
    if rec.get("fx_minor"):
        con.execute("UPDATE expenses SET currency=?, fx_minor=?, approx=? WHERE id=?",
                    (rec["currency"].upper(), rec["fx_minor"], int(rec.get("approx") or 0), eid))
    if _screen_repeat(con, eid, rec):
        return True
    if rec.get("approx") and not rec.get("fx_learned"):
        _ask_fx(con, eid, rec)
    return False


def is_held(con, eid):
    e = con.execute("SELECT status, question_id FROM expenses WHERE id=?", (eid,)).fetchone()
    return bool(e and e["status"] in ("linked", "ignored") and e["question_id"] is not None)


# ---------- answers ----------

class AnswerError(ValueError):
    pass


def _unhold(con, e):
    from . import money
    st = "review" if e["approx"] else "unassigned"
    con.execute("UPDATE expenses SET status=?, linked_to=NULL, question_id=NULL, updated_at=? WHERE id=?", (st, _now(), e["id"]))
    money.record_spend(con, e["id"])


def _drop(con, e, status, keep=None):
    """Mark a charge as a duplicate / hold. Only charges nobody has assigned yet; returns False when skipped."""
    if e["status"] in ("assigned", "merged") or con.execute(
            "SELECT 1 FROM allocations a JOIN parts p ON p.id=a.part_id WHERE p.expense_id=?", (e["id"],)).fetchone():
        return False
    con.execute("UPDATE expenses SET status=?, linked_to=?, updated_at=? WHERE id=?", (status, keep, _now(), e["id"]))
    con.execute("DELETE FROM txns WHERE expense_id=?", (e["id"],))
    return True


def _apply_dup(con, q, items, option):
    rows = [r for r in (con.execute("SELECT * FROM expenses WHERE id=?", (i["id"],)).fetchone() for i in items) if r]
    rows.sort(key=lambda r: (r["occurred_at"], r["id"]))
    done = skipped = 0
    if option == "separate":
        for r in rows:
            if _held(r):
                _unhold(con, r)
                done += 1
        return {"changed": done}
    keep = rows[0]
    if option == "dup":
        if _held(keep):
            _unhold(con, keep)
        for r in rows[1:]:
            ok = _drop(con, r, "linked", keep["id"])
            done += ok
            skipped += not ok
    else:  # hold: none of them is a spend
        for r in rows:
            ok = _drop(con, r, "ignored")
            done += ok
            skipped += not ok
    for r in rows:
        con.execute("UPDATE expenses SET question_id=? WHERE id=? AND status IN ('linked','ignored')", (q["id"], r["id"]))
    return {"changed": done, "skipped": skipped}


def _set_amount(con, eid, paise):
    from . import money
    e = con.execute("SELECT * FROM expenses WHERE id=?", (eid,)).fetchone()
    if not e or e["status"] in ("linked", "merged"):
        return False
    old = e["total"]
    con.execute("UPDATE expenses SET total=?, approx=0, status=CASE WHEN status='review' THEN 'unassigned' ELSE status END,"
                " note=?, updated_at=? WHERE id=?", (paise, f"Charged {e['currency']} {e['fx_minor'] / 100:,.2f}; Rs "
                                                     f"{_rupees(paise)} confirmed", _now(), eid))
    parts = con.execute("SELECT id FROM parts WHERE expense_id=?", (eid,)).fetchall()
    if len(parts) == 1:
        con.execute("UPDATE parts SET amount=?, subtotal=? WHERE id=?", (paise, paise, parts[0]["id"]))
    elif parts:
        return old == paise  # split parts: leave to the owner's own edit
    con.execute("UPDATE txns SET amount=?, updated_at=? WHERE expense_id=?", (paise, _now(), eid))
    return True


def _apply_fx(con, q, items, option, value):
    first = next((r for r in (con.execute("SELECT * FROM expenses WHERE id=?", (i["id"],)).fetchone() for i in items) if r), None)
    if not first or not first["fx_minor"]:
        raise AnswerError("the charge is gone")
    if option == "accept":
        paise = first["total"]
    else:
        try:
            paise = int(round(float(value) * 100))
        except (TypeError, ValueError):
            raise AnswerError("enter the rupee amount") from None
        if paise <= 0 or paise > 10_00_00_000:
            raise AnswerError("that amount is not valid")
    rate = paise / first["fx_minor"]
    cur = first["currency"]
    brain.remember(con, f"fx:{cur}", f"{cur} rate", f"{rate:.6f}", "you")
    changed = 0
    for i in items:  # every charge in the question has the same foreign amount
        e = con.execute("SELECT fx_minor FROM expenses WHERE id=?", (i["id"],)).fetchone()
        if e and e["fx_minor"] == first["fx_minor"]:
            changed += bool(_set_amount(con, i["id"], paise))
    # the learned rate settles every other open question about the same currency
    auto = 0
    for o in con.execute("SELECT * FROM questions WHERE kind='foreign_amount' AND status='open' AND id<>?", (q["id"],)).fetchall():
        its = json.loads(o["items"] or "[]")
        es = [con.execute("SELECT * FROM expenses WHERE id=?", (i["id"],)).fetchone() for i in its]
        if es and all(e and e["currency"] == cur and e["fx_minor"] for e in es):
            for e in es:
                _set_amount(con, e["id"], int(round(e["fx_minor"] * rate)))
            con.execute("UPDATE questions SET status='answered', answer='auto', answered_at=?, updated_at=? WHERE id=?",
                        (_now(), _now(), o["id"]))
            auto += 1
    return {"changed": changed, "rate": round(rate, 4), "auto_resolved": auto}


def _prune_fx(con):
    """After a duplicate answer, foreign-amount questions whose charges are all dropped no longer need an answer."""
    for o in con.execute("SELECT * FROM questions WHERE kind='foreign_amount' AND status='open'").fetchall():
        its = json.loads(o["items"] or "[]")
        live = [i for i in its if (con.execute("SELECT status FROM expenses WHERE id=?", (i["id"],)).fetchone() or ["gone"])[0]
                in ("unassigned", "review", "assigned")]
        if not live:
            con.execute("UPDATE questions SET status='dismissed', answer='superseded', answered_at=?, updated_at=? WHERE id=?",
                        (_now(), _now(), o["id"]))


def ask_category(con, txn_id, options, suggested=None):
    """Raise an unclear_category question for a personal transaction (the payee's category is unknown)."""
    t = con.execute("SELECT * FROM txns WHERE id=?", (txn_id,)).fetchone()
    if not t or not t["merchant_key"]:
        return None
    return open_question(con, "unclear_category", f"cat:{t['merchant_key']}", f"What category is {t['merchant']}?",
                         "Your answer is remembered for every payment to this payee.", [{"type": "txn", "id": txn_id}],
                         [{"id": o, "label": o} for o in options], suggested)[0]


def _apply_category(con, q, items, option):
    t = con.execute("SELECT * FROM txns WHERE id=?", (items[0]["id"],)).fetchone() if items else None
    if not t or not t["merchant_key"]:
        raise AnswerError("the transaction is gone")
    n = brain.teach(con, t["merchant_key"], option)
    return {"changed": n}


def answer(con, qid, option, value=None):
    """Apply the owner's decision, store it as a learned rule, close the question. Returns a result dict."""
    q = con.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    if not q:
        raise LookupError("no such question")
    if q["status"] != "open":
        raise AnswerError("already answered")
    opts = {o["id"] for o in json.loads(q["options"] or "[]")}
    if option not in opts:
        raise AnswerError("unknown option")
    items = json.loads(q["items"] or "[]")
    if q["kind"] == "possible_duplicate":
        res = _apply_dup(con, q, items, option)
        first = con.execute("SELECT merchant FROM expenses WHERE id=?", (items[0]["id"],)).fetchone() if items else None
        if first:
            mk = brain.key_for(first["merchant"])
            brain.remember(con, f"dup:{mk}", first["merchant"], option, "you")  # the learned rule
        _prune_fx(con)
    elif q["kind"] == "foreign_amount":
        res = _apply_fx(con, q, items, option, value)
    elif q["kind"] == "unclear_category":
        res = _apply_category(con, q, items, option)
    else:
        raise AnswerError("unsupported question")
    con.execute("UPDATE questions SET status='answered', answer=?, answered_at=?, updated_at=? WHERE id=?",
                (option, _now(), _now(), qid))
    return dict(res, id=qid, answer=option)
