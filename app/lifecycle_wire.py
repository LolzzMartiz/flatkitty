"""Glue between extraction (Lane H) and the lifecycle linker (Lane K, app/lifecycle.py).

lifecycle.py is the ONE owner of refund netting: a refund reaches an expense only through lifecycle.ingest() and
its replay (which also pairs a merchant refund mail with the bank's credit of the same money). This module only
turns parsed records into lifecycle.Event objects and picks a source expense for a refund that carries no id the
linker can use (the merchant/amount search, ported from ledger.apply_refund).

- on_expense: a new flat expense becomes a charge event (expense_id set), so later refunds can find it.
- on_money:   a refund / refund-initiated / reversal record becomes a credit event; returns the expense id it was
              netted into, or None (the money stays a credit in the personal tracker).
- on_skip:    a cancellation or change mail that carries no money of its own, when it quotes a booking id.
All amounts in paise.
"""
import logging
import re
from datetime import timedelta

from . import lifecycle as L

log = logging.getLogger("flatsplit.lifecycle")
REFUND_LOOKBACK = timedelta(days=60)
_NOT_AN_ID = re.compile(r"^\d{1,3}$")


def _family(lc, merchant, sender=""):
    for text in ((lc or {}).get("merchant_family"), merchant, sender):
        fam = L.family_of(text) if text else "other"
        if fam != "other":
            return fam
    return "other"


def _instrument(text):
    from .ledger import _last4
    l4 = _last4(text or "")
    if l4:
        return f"card:{l4}"
    return "upi" if "upi" in (text or "").lower() else None


def _ids(lc, src):
    lc = lc or {}
    ref = lc.get("order_ref") or src.get("order_ref") or src.get("ref")
    return {"order_ref": ref if ref and not _NOT_AN_ID.match(str(ref)) else None,
            "pnr": lc.get("pnr"), "utr": lc.get("utr")}


def _source_kind(src):
    return "bank" if str(src.get("parser", "")).startswith("rule:bank_alert") or src.get("kind") == "payment_alert" \
        else "merchant"


def _savepoint(con, fn, *a):
    """Run fn inside a savepoint: a linker error never breaks or half-writes the email's ingest."""
    con.execute("SAVEPOINT lifecycle_wire")
    try:
        out = fn(con, *a)
    except Exception:  # noqa: BLE001 - logged; the email itself is still recorded
        con.execute("ROLLBACK TO lifecycle_wire")
        con.execute("RELEASE lifecycle_wire")
        log.exception("lifecycle wiring failed")
        return None
    con.execute("RELEASE lifecycle_wire")
    return out


# ---------- charges ----------

def _charge(con, eid, rec, msg_id):
    e = con.execute("SELECT * FROM expenses WHERE id=?", (eid,)).fetchone()
    if not e:
        return None
    lc = (rec or {}).get("lifecycle") or {}
    owner_eid = e["linked_to"] if e["status"] == "linked" and e["linked_to"] else eid
    # an alert hidden behind this invoice (or the invoice this alert hides behind) already opened a lifecycle:
    # the newcomer is a copy of the same charge, never a second one
    related = [owner_eid] + [r[0] for r in con.execute("SELECT id FROM expenses WHERE linked_to=? AND status='linked'",
                                                       (owner_eid,))]
    found = con.execute(f"SELECT id, expense_id FROM lifecycles WHERE state!='merged' AND expense_id IN "
                        f"({','.join('?' * len(related))}) ORDER BY id LIMIT 1", related).fetchone()
    t = lc.get("event_type")
    ev = L.Event(event_type=t if t in L.CHARGE_TYPES else "charged", occurred_at=e["occurred_at"],
                 merchant_family=_family(lc, e["merchant"], (rec or {}).get("sender", "")), merchant=e["merchant"],
                 amount=e["total"], instrument=_instrument((rec or {}).get("instrument") or e["payment_method"]),
                 source_kind=_source_kind({**dict(e), **(rec or {})}), msg_id=msg_id or e["msg_id"],
                 expense_id=found["expense_id"] if found else owner_eid, **_ids(lc, {"ref": e["ref"]}))
    res = L.ingest(con, ev)
    if found and found["expense_id"] != owner_eid:
        con.execute("UPDATE lifecycles SET expense_id=? WHERE id=?", (owner_eid, found["id"]))
        L.recompute(con, found["id"], action="expense:repoint")
    return res


def on_expense(con, eid, rec=None, msg_id=None):
    return _savepoint(con, _charge, eid, rec, msg_id)


def ensure_charge(con, eid):
    """A counted expense from before the wiring (or typed by hand) gets its charge event on first need."""
    if con.execute("SELECT 1 FROM lifecycles WHERE expense_id=? AND state!='merged'", (eid,)).fetchone():
        return
    _charge(con, eid, None, None)


# ---------- refunds ----------

def refund_source(con, m):
    """search (from ledger.apply_refund): the counted expense with the same order ref, else the most recent
    one from the same merchant (alias-aware) within 60 days whose original total is at least the refund (an
    exact-amount one wins). None when there is no clear source."""
    from .ledger import _dt, merchant_similarity
    amt = m.get("total") or 0
    if amt <= 0:
        return None
    at = _dt(m["occurred_at"])
    rows = con.execute("SELECT e.*, COALESCE(b.total, e.total) gross FROM expenses e LEFT JOIN lifecycles l ON "
                       "l.expense_id=e.id AND l.state!='merged' LEFT JOIN lifecycle_expense_base b ON b.lifecycle_id=l.id"
                       " WHERE e.source IN ('email','manual') AND e.status IN ('unassigned','review','assigned')"
                       " AND substr(e.occurred_at,1,10)>=?", ((at - REFUND_LOOKBACK).date().isoformat(),)).fetchall()
    rows = [e for e in rows if _dt(e["occurred_at"]) <= at + timedelta(hours=1) and e["gross"] > 0]
    ref = m.get("order_ref")
    by_ref = [e for e in rows if ref and e["ref"] and e["ref"].upper() == ref.upper() and e["gross"] >= amt]
    if by_ref:
        return by_ref[0]["id"]
    same = [e for e in rows if e["gross"] >= amt and merchant_similarity(m.get("merchant"), e["merchant"]) == 1.0]
    exact = [e for e in same if e["gross"] == amt]
    if len(exact) > 1:
        return None  # two equal orders: can't tell which was refunded
    pool = exact or same
    if not pool:
        return None
    return max(pool, key=lambda e: e["occurred_at"])["id"]


def _credit(con, m, lc, msg_id):
    effect = m.get("effect")
    t = (lc or {}).get("event_type")
    if effect == "reversal":
        t = "reversed"
    elif effect == "refund":
        t = t if t in ("refunded", "refund_initiated", "cancelled") else "refunded"
    else:
        return None
    ev = L.Event(event_type=t, occurred_at=m["occurred_at"], merchant_family=_family(lc, m.get("merchant")),
                 merchant=m.get("merchant") or "", amount=m.get("total"),
                 original_amount=(lc or {}).get("original_amount"), instrument=_instrument(m.get("instrument")),
                 source_kind=_source_kind(m), msg_id=msg_id, **_ids(lc, m))
    L.ensure_schema(con)
    ids, _ = L._strong(con, ev)
    if not ids and not L.find_twin(con, ev):
        src = refund_source(con, {**m, "order_ref": ev.order_ref})
        if src:
            ensure_charge(con, src)
            ev.expense_id = src
    if (lc or {}).get("cancelled") and t != "cancelled" and (ids or ev.expense_id):
        # "Booking cancelled, refund of X initiated": the cancellation is a stage of its own (state, fee kept back)
        cancel = L.Event(**{**L.asdict(ev), "event_type": "cancelled", "amount": None,
                            "fee_withheld": (lc or {}).get("fee_withheld")})
        L.ingest(con, cancel)
    res = L.ingest(con, ev)
    if res.action not in ("linked", "duplicate") or not res.lifecycle_id:
        return None
    row = con.execute("SELECT expense_id FROM lifecycles WHERE id=?", (res.lifecycle_id,)).fetchone()
    return row["expense_id"] if row else None


def on_money(con, m, lc=None, msg_id=None):
    return _savepoint(con, _credit, m, lc, msg_id)


def _skip(con, rec, msg_id, occurred_at, sender):
    lc = rec.get("lifecycle") or {}
    if "promotion" in str(rec.get("skip", "")) or lc.get("event_type") not in ("cancelled", "modified"):
        return None
    ids = _ids(lc, {})
    if not any(ids.values()):
        return None  # a cancel without an id would only add guesswork to the review queue
    ev = L.Event(event_type=lc["event_type"], occurred_at=occurred_at, merchant_family=_family(lc, "", sender),
                 merchant=sender or "", amount=lc.get("amount") if lc["event_type"] == "modified" else None,
                 original_amount=lc.get("original_amount"), msg_id=msg_id, **ids)
    if ev.event_type == "modified" and ev.amount is None:
        return None
    L.ensure_schema(con)
    if not L._strong(con, ev)[0]:
        return None  # only joins a booking we already hold; never opens a review on its own
    return L.ingest(con, ev)


def on_skip(con, rec, msg_id, occurred_at, sender=""):
    return _savepoint(con, _skip, rec, msg_id, occurred_at, sender)


def after_review(con, event_id, lifecycle_id):
    """A refund linked by the owner's review is netted into its expense now; its money-back row in the personal
    tracker is excluded, as on_money would have done, so it isn't counted as income as well."""
    row = con.execute("SELECT e.msg_id, l.expense_id FROM lifecycle_events e JOIN lifecycles l ON l.id=? "
                      "WHERE e.id=?", (lifecycle_id, event_id)).fetchone()
    if not row or not row["msg_id"] or not row["expense_id"]:
        return
    con.execute("UPDATE txns SET status='excluded', note=? WHERE msg_id=? AND expense_id IS NULL AND direction='in' "
                "AND status='ok'", (f"Refund applied to flat expense #{row['expense_id']}", row["msg_id"]))
