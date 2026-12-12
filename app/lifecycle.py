"""Transaction lifecycle linker (Lane K, T-lifecycle): booking → cancellation → refund, order → return → refund,
ride → cancellation fee, payment failed → auto-reversal, subscription → cancel, card spend → merchant refund.

Patterns come from an audit of real bank and merchant mail formats. All amounts in paise.

How it works
- The parser (Lane H) turns each mail or bank alert into an Event (event_type, ids, amount, ...). ingest() links it
  to a lifecycle: strong ids first (order ref, PNR, booking ref, UTR, or the same expense/txn), then a scored fuzzy
  match (merchant family, amount relation, family time window, instrument). Low scores or ties go to the review
  queue (lifecycle_reviews); nothing is merged silently, and every link writes an audit row.
- A lifecycle's numbers are replayed from its linked events (event sourced), so late or out-of-order mail is fine:
    net           = charged - refunded + fees          (cash truth: what really left and came back)
    projected_net = net - pending refunds/reversals    (what it nets to once announced refunds land)
  The expense uses projected_net by default (setting lifecycle_net_basis = projected | cash), so a cancelled booking
  stops being split at once, while the pending refund stays visible with an expected-by date. If the money is not
  back by then the lifecycle turns refund_overdue with flag refund_not_received.
- fees are charges levied separately (a ride cancellation fee). A cancellation charge withheld from a refund is not
  a fee: it is simply the part that is not refunded (fee_withheld lowers the expected refund).
- Allocations of the linked expense are rescaled proportionally to net/charged from a frozen base snapshot
  (largest-remainder rounding, so repeated refunds never drift). Setting lifecycle_adjust_allocations = 1 | 0.
- Month of an adjustment (setting lifecycle_refund_month_policy):
    refund_month (default)  a refund, reversal or fare change counts in the month it happened; closed months
                            never move.
    original_month          it is booked back into the month of the original charge (closed months restate).
  Charges and separately charged fees always count in their own month. month_totals() sums by this rule (cash basis).
- Not refunds: cashback and wallet top-ups (no event type for them; the parser must not emit them as refunded).
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

EVENT_TYPES = ("booked", "confirmed", "charged", "modified", "cancelled", "fee", "refund_initiated", "refunded",
               "failed", "reversed")
CHARGE_TYPES = {"booked", "confirmed", "charged"}
CREDIT_TYPES = {"refunded", "reversed"}

# window: days after the lifecycle opened in which a later stage may still fuzzy-link to it.
# refund_days: how long a refund normally takes to land (expected-by date when the mail gives none).
FAMILIES = {
    "ota":          {"window": 180, "refund_days": 14},   # Cleartrip, MakeMyTrip/Goibibo, Flipkart travel, Yatra
    "airline":      {"window": 365, "refund_days": 14},   # IndiGo, Air India (Express), Akasa, SpiceJet
    "rail":         {"window": 120, "refund_days": 7},    # IRCTC
    "bus":          {"window": 60,  "refund_days": 7},    # redBus, AbhiBus
    "hotel":        {"window": 180, "refund_days": 14},   # direct hotel / Airbnb / Booking.com
    "ecommerce":    {"window": 45,  "refund_days": 7},    # Amazon, Flipkart, Myntra, Ajio, Shopify stores
    "food":         {"window": 7,   "refund_days": 5},    # Swiggy, Zomato, Domino's
    "quickcommerce": {"window": 7,  "refund_days": 5},    # Instamart, Zepto, Blinkit, BigBasket
    "ride":         {"window": 2,   "refund_days": 5},    # Uber, Ola, Rapido
    "subscription": {"window": 40,  "refund_days": 10},   # Furlenco, Rentickle, RentoMojo, Netflix, Spotify
    "payment":      {"window": 10,  "refund_days": 7},    # bank / UPI / card / gateway (Razorpay, PayU, Amazon Pay)
    "other":        {"window": 30,  "refund_days": 10},
}
UPI_REVERSAL_DAYS = 2   # RBI TAT: UPI auto-reversal T+1 (one day of slack)
CARD_REVERSAL_DAYS = 7  # RBI TAT: cards T+5 business days

_FAMILY_WORDS = [
    ("ota", r"cleartrip|makemytrip|goibibo|yatra|ixigo|easemytrip|flipkart travel|rmt\.flipkart"),
    ("airline", r"indigo|goindigo|air ?india|airindiaexpress|akasa|spicejet|vistara"),
    ("rail", r"irctc"),
    ("bus", r"redbus|abhibus|busgst|zingbus|intrcity"),
    ("hotel", r"airbnb|booking\.com|oyo|taj|marriott|hotel|treebo|fabhotel"),
    ("quickcommerce", r"instamart|zepto|blinkit|bigbasket|dunzo"),
    ("food", r"swiggy|zomato|eternal|domino|pizza ?hut|eatsure|magicpin"),
    ("ride", r"uber|\bola\b|olacabs|rapido|blusmart|namma yatri"),
    ("subscription", r"furlenco|rentickle|rentomojo|netflix|spotify|hotstar|prime video|youtube premium|"
                     r"apple\.com/bill|google play"),
    ("ecommerce", r"amazon(?!\s*pay)|flipkart|myntra|ajio|nykaa|meesho|tatacliq|croma|shopify"),
    ("payment", r"razorpay|payu|cashfree|paytm|phonepe|amazon ?pay|gpay|bank|upi|card"),
]

AUTO_LINK = 0.80   # fuzzy score at or above: link automatically (audited)
REVIEW = 0.50      # at or above (but below AUTO_LINK, or ambiguous): review queue
TIE_GAP = 0.10     # top two candidates closer than this: ambiguous, review
AMOUNT_TOL = 100   # paise: card alert vs voucher rounding (₹1,530.84 vs ₹1,531)
PAIR_DAYS = 7      # a merchant refund notice and a bank credit of the same amount within this are one refund

DEFAULTS = {"lifecycle_refund_month_policy": "refund_month", "lifecycle_net_basis": "projected",
            "lifecycle_adjust_allocations": "1"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS lifecycles(
    id INTEGER PRIMARY KEY, merchant_family TEXT, merchant TEXT, expense_id INT, instrument TEXT,
    state TEXT, flag TEXT, charged INT DEFAULT 0, refunded INT DEFAULT 0, fees INT DEFAULT 0,
    pending INT DEFAULT 0, net INT DEFAULT 0, projected_net INT DEFAULT 0, expected_by TEXT,
    opened_at TEXT, last_event_at TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS lifecycle_refs(
    lifecycle_id INT, kind TEXT, value TEXT, UNIQUE(lifecycle_id, kind, value));
CREATE TABLE IF NOT EXISTS lifecycle_events(
    id INTEGER PRIMARY KEY, lifecycle_id INT, event_type TEXT, merchant_family TEXT, merchant TEXT,
    occurred_at TEXT, amount INT, original_amount INT, fee_withheld INT, order_ref TEXT, pnr TEXT,
    booking_ref TEXT, utr TEXT, instrument TEXT, source_kind TEXT, refund_expected INT, debited INT,
    expected_by TEXT, msg_id TEXT, txn_id INT, expense_id INT,
    status TEXT,          -- linked | review | duplicate
    link_method TEXT, score REAL, created_at TEXT);
CREATE TABLE IF NOT EXISTS lifecycle_reviews(
    id INTEGER PRIMARY KEY, event_id INT, candidate_id INT, score REAL, reasons TEXT,
    status TEXT,          -- open | accepted | rejected
    created_at TEXT, resolved_at TEXT, resolved_by TEXT);
CREATE TABLE IF NOT EXISTS lifecycle_adjustments(
    id INTEGER PRIMARY KEY, lifecycle_id INT, event_id INT, kind TEXT, amount INT, occurred_on TEXT,
    effective_month TEXT, policy TEXT);
CREATE TABLE IF NOT EXISTS lifecycle_audit(
    id INTEGER PRIMARY KEY, lifecycle_id INT, event_id INT, at TEXT, actor TEXT, action TEXT,
    before TEXT, after TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS lifecycle_alloc_base(
    lifecycle_id INT, part_id INT, person_id INT, amount INT, PRIMARY KEY(lifecycle_id, part_id, person_id));
CREATE TABLE IF NOT EXISTS lifecycle_expense_base(
    lifecycle_id INT PRIMARY KEY, expense_id INT, total INT);
CREATE TABLE IF NOT EXISTS lifecycle_part_base(
    lifecycle_id INT, part_id INT, amount INT, PRIMARY KEY(lifecycle_id, part_id));
CREATE INDEX IF NOT EXISTS ix_lc_refs_value ON lifecycle_refs(value);
CREATE INDEX IF NOT EXISTS ix_lc_events_lc ON lifecycle_events(lifecycle_id);
CREATE INDEX IF NOT EXISTS ix_lc_events_msg ON lifecycle_events(msg_id);
CREATE INDEX IF NOT EXISTS ix_lc_family ON lifecycles(merchant_family, opened_at);
CREATE INDEX IF NOT EXISTS ix_lc_adj_month ON lifecycle_adjustments(effective_month);
"""


@dataclass
class Event:
    """One parsed stage. Interface for the parser (Lane H): fill what the mail states, leave the rest None."""
    event_type: str                    # one of EVENT_TYPES
    occurred_at: str                   # ISO 8601; naive = IST
    merchant_family: str = ""          # FAMILIES key; family_of(merchant) when empty
    merchant: str = ""
    amount: int | None = None          # paise: charge, refund, reversal, fee, or the new total for 'modified'
    original_amount: int | None = None  # 'modified': total before the change; refunds: the order total if stated
    fee_withheld: int | None = None    # cancellation charge kept back from the refund
    order_ref: str | None = None
    pnr: str | None = None
    booking_ref: str | None = None     # Trip ID / Booking Id
    utr: str | None = None             # UTR / RRN
    instrument: str | None = None      # "card:0134", "upi:hdfc", "wallet:amazonpay", "creditshell:indigo"
    source_kind: str = "merchant"      # merchant (shop/OTA mail) | bank (bank/wallet/gateway alert)
    refund_expected: bool = True       # 'cancelled': False for a subscription cancel with no refund
    debited: bool = False              # 'failed': True when money did leave the account
    expected_by: str | None = None     # YYYY-MM-DD when the mail states a refund date
    msg_id: str | None = None
    txn_id: int | None = None
    expense_id: int | None = None      # the flat expense this charge became (charge events)

    def __post_init__(self):
        if self.event_type not in EVENT_TYPES:
            raise ValueError(f"unknown event_type {self.event_type!r}")
        if not self.merchant_family:
            self.merchant_family = family_of(self.merchant)
        if self.merchant_family not in FAMILIES:
            raise ValueError(f"unknown merchant_family {self.merchant_family!r}")


@dataclass
class Result:
    action: str                        # created | linked | review | duplicate
    lifecycle_id: int | None
    event_id: int | None
    score: float = 0.0
    method: str = ""
    candidates: list = field(default_factory=list)


# ---------- helpers ----------

def family_of(text: str | None) -> str:
    t = (text or "").lower()
    for fam, rx in _FAMILY_WORDS:
        if re.search(rx, t):
            return fam
    return "other"


_REF_LABEL = re.compile(r"^\s*(?:(?:TRIP|BOOKING|ORDER|PNR|REF(?:ERENCE)?|TXN|UTR|RRN)\b\s*(?:ID|NO\.?|NUMBER)?"
                        r"\s*[:#.-]?\s*)")


def norm_ref(s) -> str:
    """'Trip ID 261003710416' -> '261003710416'; '#2511-3004' -> '25113004'; '407-7002251-6832334' -> digits."""
    return re.sub(r"[^A-Z0-9]", "", _REF_LABEL.sub("", str(s or "").upper()))


def _dt(s: str) -> datetime:
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=IST)


def _day(s: str) -> date:
    return _dt(s).astimezone(IST).date()


def _now() -> str:
    return datetime.now(IST).isoformat(timespec="seconds")


def ensure_schema(con) -> None:
    """Create the tables when missing. db.apply_schema creates them on start; executescript() would COMMIT the
    caller's open transaction, so it only runs on a database that lacks them (a bare test DB)."""
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'lifecycle%'")}
    if not {"lifecycles", "lifecycle_events", "lifecycle_reviews", "lifecycle_expense_base",
            "lifecycle_part_base"} <= have:
        con.executescript(SCHEMA)


def setting(con, key: str) -> str:
    try:
        row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    except Exception:  # noqa: BLE001 - settings table absent in a bare test DB
        row = None
    return row[0] if row and row[0] not in (None, "") else DEFAULTS[key]


def _refs(ev) -> list[tuple[str, str]]:
    out = []
    for kind in ("order_ref", "pnr", "booking_ref", "utr"):
        v = norm_ref(getattr(ev, kind) if not isinstance(ev, dict) else ev.get(kind))
        if len(v) >= 4:
            out.append((kind, v))
    return out


def _compatible(f1: str, f2: str) -> bool:
    # MakeMyTrip credit notes refund Goibibo bookings (one group, one family); a bank/gateway event can belong to any
    return f1 == f2 or "payment" in (f1, f2) or "other" in (f1, f2)


# ---------- linking ----------

def _strong(con, ev: Event) -> tuple[list[int], str]:
    hits: dict[int, str] = {}
    if ev.expense_id:
        for (lid,) in con.execute("SELECT DISTINCT lifecycle_id FROM lifecycle_events WHERE expense_id=? AND "
                                  "lifecycle_id IS NOT NULL UNION SELECT id FROM lifecycles WHERE expense_id=? AND state!='merged'",
                                  (ev.expense_id, ev.expense_id)):
            hits[lid] = "strong:expense"
    if ev.txn_id:
        for (lid,) in con.execute("SELECT DISTINCT lifecycle_id FROM lifecycle_events WHERE txn_id=? AND "
                                  "lifecycle_id IS NOT NULL", (ev.txn_id,)):
            hits.setdefault(lid, "strong:txn")
    for kind, v in _refs(ev):
        rows = con.execute("SELECT r.lifecycle_id, r.value, l.merchant_family FROM lifecycle_refs r "
                           "JOIN lifecycles l ON l.id=r.lifecycle_id WHERE l.state!='merged' AND (r.value=? OR "
                           "(length(r.value)>=12 AND length(?)>=12 AND (r.value LIKE ?||'%' OR ? LIKE r.value||'%')))",
                           (v, v, v, v)).fetchall()
        for lid, val, fam in rows:
            if _compatible(fam, ev.merchant_family):
                hits.setdefault(lid, f"strong:{kind}" + ("" if val == v else ":prefix"))
    ids = sorted(hits)
    return ids, (hits[ids[0]] if len(ids) == 1 else "strong:ambiguous")


def _part_amounts(con, expense_id) -> set[int]:
    if not expense_id:
        return set()
    try:
        return {r[0] for r in con.execute("SELECT amount FROM parts WHERE expense_id=?", (expense_id,)) if r[0]}
    except Exception:  # noqa: BLE001
        return set()


def _score(con, lc, ev: Event) -> tuple[float, list[str]]:
    """0..1. Family 0.35 (required) + amount relation ≤0.35 + time ≤0.15 + instrument ≤0.15."""
    fam = FAMILIES[lc["merchant_family"]]
    days = (_dt(ev.occurred_at) - _dt(lc["opened_at"])).total_seconds() / 86400
    if days < -1 or days > fam["window"]:
        return 0.0, ["outside window"]
    s, why = 0.35, ["family"]
    remaining = lc["charged"] - lc["refunded"]
    a = ev.amount
    if ev.event_type in CREDIT_TYPES | {"refund_initiated"} and a:
        if a > remaining + AMOUNT_TOL:
            return 0.0, ["refund larger than what is left"]
        if abs(a - remaining) <= AMOUNT_TOL or (lc["pending"] and abs(a - lc["pending"]) <= AMOUNT_TOL):
            s += 0.35; why.append("amount = remaining")
        elif any(abs(a - p) <= AMOUNT_TOL for p in _part_amounts(con, lc["expense_id"])):
            s += 0.30; why.append("amount = one item")
        else:
            s += 0.10; why.append("partial amount")  # never enough on its own to auto-link
    elif ev.event_type == "reversed" and not a:
        s += 0.10
    else:
        s += 0.10; why.append("no amount relation")
    s += 0.15 * max(0.0, 1 - max(days, 0) / fam["window"]); why.append(f"{days:.1f} days")
    if ev.instrument and lc["instrument"]:
        if ev.instrument == lc["instrument"]:
            s += 0.15; why.append("same instrument")
        else:
            why.append("different instrument")
    else:
        s += 0.05
    return round(min(s, 1.0), 3), why


def _fuzzy(con, ev: Event):
    rows = con.execute("SELECT * FROM lifecycles WHERE state NOT IN ('failed','orphan_credit','merged')").fetchall()
    scored = []
    for lc in rows:
        if not _compatible(lc["merchant_family"], ev.merchant_family):
            continue
        if lc["charged"] <= 0 and ev.event_type not in ("fee", "cancelled"):
            continue
        sc, why = _score(con, lc, ev)
        if sc > 0:
            scored.append((sc, lc["id"], why))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return scored


def _insert_event(con, ev: Event, lid, status, method, score) -> int:
    d = asdict(ev)
    cols = list(d)
    vals = [int(v) if isinstance(v, bool) else v for v in d.values()]
    return con.execute(f"INSERT INTO lifecycle_events({','.join(cols)}, lifecycle_id, status, link_method, score, "
                       f"created_at) VALUES({','.join('?' * len(cols))},?,?,?,?,?)",
                       (*vals, lid, status, method, score, _now())).lastrowid


def _new_lifecycle(con, ev: Event) -> int:
    lid = con.execute("INSERT INTO lifecycles(merchant_family, merchant, expense_id, instrument, state, opened_at, "
                      "last_event_at, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                      (ev.merchant_family, ev.merchant, ev.expense_id, ev.instrument, "open", ev.occurred_at,
                       ev.occurred_at, _now(), _now())).lastrowid
    return lid


def _attach(con, lid, ev: Event, event_id):
    for kind, v in _refs(ev):
        con.execute("INSERT OR IGNORE INTO lifecycle_refs VALUES(?,?,?)", (lid, kind, v))
    lc = con.execute("SELECT expense_id, instrument FROM lifecycles WHERE id=?", (lid,)).fetchone()
    if ev.expense_id and not lc["expense_id"]:
        con.execute("UPDATE lifecycles SET expense_id=? WHERE id=?", (ev.expense_id, lid))
    if ev.instrument and not lc["instrument"] and ev.event_type in CHARGE_TYPES:
        con.execute("UPDATE lifecycles SET instrument=? WHERE id=?", (ev.instrument, lid))


def ingest(con, ev: Event, *, today: date | None = None, actor: str = "linker") -> Result:
    """Link one event. Idempotent on (msg_id or txn_id, event_type)."""
    ensure_schema(con)
    for key, val in (("msg_id", ev.msg_id), ("txn_id", ev.txn_id)):
        if val is not None:
            row = con.execute(f"SELECT id, lifecycle_id FROM lifecycle_events WHERE {key}=? AND event_type=? "
                              "AND status!='duplicate'", (val, ev.event_type)).fetchone()
            if row:
                return Result("duplicate", row["lifecycle_id"], row["id"], method=f"same {key}")

    ids, method = _strong(con, ev)
    if len(ids) == 1:
        eid = _insert_event(con, ev, ids[0], "linked", method, 1.0)
        _attach(con, ids[0], ev, eid)
        recompute(con, ids[0], today=today, actor=actor, action=f"link:{method}", event_id=eid)
        return Result("linked", ids[0], eid, 1.0, method)
    if len(ids) > 1:
        eid = _insert_event(con, ev, None, "review", method, 1.0)
        for lid in ids:
            _review(con, eid, lid, 1.0, ["same id on several lifecycles"])
        return Result("review", None, eid, 1.0, method, ids)

    if ev.event_type in CHARGE_TYPES or ev.event_type == "failed":
        # a new booking/order/charge, or a payment failure (failures are followed by a retry with a new order id:
        # never fuzzy-attach them to the next successful charge)
        lid = _new_lifecycle(con, ev)
        eid = _insert_event(con, ev, lid, "linked", "new", 1.0)
        _attach(con, lid, ev, eid)
        recompute(con, lid, today=today, actor=actor, action="create", event_id=eid)
        return Result("created", lid, eid, 1.0, "new")

    twin = find_twin(con, ev)
    if twin:
        eid = _insert_event(con, ev, twin, "linked", "strong:twin", 1.0)
        _attach(con, twin, ev, eid)
        recompute(con, twin, today=today, actor=actor, action="link:strong:twin", event_id=eid)
        return Result("linked", twin, eid, 1.0, "strong:twin")

    scored = _fuzzy(con, ev)
    top = scored[0] if scored else None
    tie = len(scored) > 1 and scored[0][0] - scored[1][0] < TIE_GAP
    if top and top[0] >= AUTO_LINK and not tie:
        eid = _insert_event(con, ev, top[1], "linked", "fuzzy", top[0])
        _attach(con, top[1], ev, eid)
        recompute(con, top[1], today=today, actor=actor, action="link:fuzzy", event_id=eid,
                  detail={"score": top[0], "reasons": top[2]})
        return Result("linked", top[1], eid, top[0], "fuzzy")
    good = [s for s in scored if s[0] >= REVIEW][:3]
    if good:
        eid = _insert_event(con, ev, None, "review", "fuzzy", good[0][0])
        for sc, lid, why in good:
            _review(con, eid, lid, sc, why + (["ambiguous"] if tie else []))
        return Result("review", None, eid, good[0][0], "fuzzy", [g[1] for g in good])
    if ev.event_type == "fee":  # a standalone fee (ride cancelled before any charge) is a spend of its own
        lid = _new_lifecycle(con, ev)
        eid = _insert_event(con, ev, lid, "linked", "new", 1.0)
        _attach(con, lid, ev, eid)
        recompute(con, lid, today=today, actor=actor, action="create", event_id=eid)
        return Result("created", lid, eid, 1.0, "new")
    # nothing to hang it on: an orphan credit/cancel waits for a human (and for a charge mail that may come later)
    lid = _new_lifecycle(con, ev)
    eid = _insert_event(con, ev, lid, "review", "orphan", 0.0)
    _attach(con, lid, ev, eid)
    _review(con, eid, None, 0.0, ["no matching charge"])
    recompute(con, lid, today=today, actor=actor, action="orphan", event_id=eid)
    return Result("review", lid, eid, 0.0, "orphan")


def find_twin(con, ev: Event) -> int | None:
    """Ported from the ledger refund path: a merchant "refund processed" mail and the bank's refund credit
    are one refund. A credit with no id of its own (bank alerts rarely quote the order) links to the one lifecycle
    holding an unpaired credit of the same amount from the other source within PAIR_DAYS; _replay then counts the
    pair once. Several such lifecycles: None (fuzzy/review decides)."""
    if ev.event_type not in CREDIT_TYPES or not ev.amount:
        return None
    d = _day(ev.occurred_at)
    per: dict[int, list[int]] = {}
    for r in con.execute("SELECT e.lifecycle_id, e.source_kind, e.occurred_at, l.merchant_family FROM lifecycle_events e "
                         "JOIN lifecycles l ON l.id=e.lifecycle_id WHERE e.event_type IN ('refunded','reversed') AND "
                         "e.status='linked' AND l.state!='merged' AND ABS(e.amount-?)<=?", (ev.amount, AMOUNT_TOL)):
        if abs((_day(r["occurred_at"]) - d).days) > PAIR_DAYS or not _compatible(r["merchant_family"], ev.merchant_family):
            continue
        c = per.setdefault(r["lifecycle_id"], [0, 0])   # [other source, same source]
        c[0 if (r["source_kind"] or "merchant") != ev.source_kind else 1] += 1
    hits = [lid for lid, (other, same) in per.items() if other > same]
    return hits[0] if len(hits) == 1 else None


def _review(con, event_id, candidate_id, score, reasons):
    con.execute("INSERT INTO lifecycle_reviews(event_id, candidate_id, score, reasons, status, created_at) "
                "VALUES(?,?,?,?, 'open', ?)", (event_id, candidate_id, score, json.dumps(reasons), _now()))


def resolve_review(con, review_id: int, accept: bool, *, actor: str = "owner", today: date | None = None):
    """Accept: link the event to the candidate. Reject: drop the candidate; when none is left the event becomes
    (or stays) its own orphan lifecycle."""
    r = con.execute("SELECT * FROM lifecycle_reviews WHERE id=?", (review_id,)).fetchone()
    if not r or r["status"] != "open":
        raise ValueError("review not open")
    con.execute("UPDATE lifecycle_reviews SET status=?, resolved_at=?, resolved_by=? WHERE id=?",
                ("accepted" if accept else "rejected", _now(), actor, review_id))
    ev_row = con.execute("SELECT * FROM lifecycle_events WHERE id=?", (r["event_id"],)).fetchone()
    old = ev_row["lifecycle_id"]
    if accept and r["candidate_id"]:
        con.execute("UPDATE lifecycle_reviews SET status='rejected', resolved_at=?, resolved_by=? WHERE event_id=? "
                    "AND status='open'", (_now(), actor, r["event_id"]))
        lid = r["candidate_id"]
        con.execute("UPDATE lifecycle_events SET lifecycle_id=?, status='linked', link_method='review' WHERE id=?",
                    (lid, r["event_id"]))
        _attach(con, lid, _event_from_row(ev_row), r["event_id"])
        if old and old != lid:  # it was an orphan lifecycle of its own: retire it
            con.execute("UPDATE lifecycles SET state='merged', flag=NULL, updated_at=? WHERE id=?", (_now(), old))
            con.execute("DELETE FROM lifecycle_adjustments WHERE lifecycle_id=?", (old,))
            con.execute("DELETE FROM lifecycle_refs WHERE lifecycle_id=?", (old,))
            _audit(con, old, r["event_id"], actor, "merged_into", None, {"into": lid}, None)
        recompute(con, lid, today=today, actor=actor, action="link:review", event_id=r["event_id"])
        return lid
    if accept:  # accepting "no matching charge": the orphan stands
        con.execute("UPDATE lifecycle_events SET status='linked' WHERE id=?", (r["event_id"],))
        return old
    left = con.execute("SELECT 1 FROM lifecycle_reviews WHERE event_id=? AND status='open'", (r["event_id"],)).fetchone()
    if not left and not old:
        ev = _event_from_row(ev_row)
        lid = _new_lifecycle(con, ev)
        con.execute("UPDATE lifecycle_events SET lifecycle_id=?, status='linked', link_method='orphan' WHERE id=?",
                    (lid, r["event_id"]))
        _attach(con, lid, ev, r["event_id"])
        recompute(con, lid, today=today, actor=actor, action="orphan", event_id=r["event_id"])
        return lid
    return old


def _event_from_row(row) -> Event:
    names = Event.__dataclass_fields__.keys()
    d = {k: row[k] for k in names}
    d["refund_expected"] = bool(d["refund_expected"])
    d["debited"] = bool(d["debited"])
    return Event(**d)


# ---------- state machine (replay) ----------

def _replay(events, family: str, today: date):
    """Fold linked events (time order) into numbers, pending refunds and ledger lines."""
    charged = refunded = fees = 0
    base = None                 # the charge amount; voucher, invoice, card alert and reminders are copies of it
    cancelled = failed = modified = mismatch = False
    pending: list[dict] = []    # {amount, due, kind, src}
    credits: list[dict] = []    # counted refunds: {amount, day, src, paired, initiated}
    lines = []                  # (event_id, kind, signed amount, day)
    rd = FAMILIES[family]["refund_days"]
    for e in events:
        t, a, d = e["event_type"], e["amount"], _day(e["occurred_at"])
        if t in CHARGE_TYPES:
            if a:
                if base is None:
                    base = a; charged += a; lines.append((e["id"], "charge", a, d))
                elif abs(a - base) > max(AMOUNT_TOL, base // 100):
                    mismatch = True
                    if a > base:
                        charged += a - base; lines.append((e["id"], "charge", a - base, d)); base = a
        elif t == "modified" and a is not None:
            modified = True
            before = e["original_amount"] if e["original_amount"] is not None else (base or 0)
            delta = a - before
            if delta > 0:
                charged += delta; lines.append((e["id"], "fare_difference", delta, d))
            elif delta < 0:
                pending.append({"amount": -delta, "due": d + timedelta(days=rd), "kind": "refund", "src": "modified"})
            base = a
        elif t == "fee" and a:
            fees += a; lines.append((e["id"], "fee", a, d))
        elif t == "cancelled":
            cancelled = True
            if e["refund_expected"] and charged > 0:
                target = a if a is not None else max(0, charged - refunded - (e["fee_withheld"] or 0))
                target -= sum(p["amount"] for p in pending)
                if target > 0:
                    due = date.fromisoformat(e["expected_by"]) if e["expected_by"] else d + timedelta(days=rd)
                    pending.append({"amount": target, "due": due, "kind": "refund", "src": "cancelled"})
        elif t == "refund_initiated" and a:
            due = date.fromisoformat(e["expected_by"]) if e["expected_by"] else d + timedelta(days=rd)
            late = next((c for c in credits if abs(c["amount"] - a) <= AMOUNT_TOL and not c["initiated"]
                         and abs((c["day"] - d).days) <= PAIR_DAYS), None)
            if late:            # the notice came after the money: nothing more to wait for
                late["initiated"] = True
                continue
            same = next((p for p in pending if abs(p["amount"] - a) <= AMOUNT_TOL), None)
            if same:
                same["due"], same["src"] = due, "initiated"
            elif any(p["src"] == "cancelled" for p in pending):
                p = next(p for p in pending if p["src"] == "cancelled")
                p.update(amount=a, due=due, src="initiated")   # the merchant stated the real refund amount
            else:
                pending.append({"amount": a, "due": due, "kind": "refund", "src": "initiated"})
        elif t == "failed":
            if e["debited"] or charged > 0:
                failed = True
                if charged == 0 and a:
                    charged += a; base = a; lines.append((e["id"], "charge", a, d))
                inst = (e["instrument"] or "").lower()
                days = UPI_REVERSAL_DAYS if inst.startswith("upi") else CARD_REVERSAL_DAYS
                amt = (a or charged) - sum(p["amount"] for p in pending)
                if amt > 0:
                    pending.append({"amount": amt, "due": d + timedelta(days=days), "kind": "reversal",
                                    "src": "failed"})
            else:
                failed = True
        elif t in CREDIT_TYPES and a:
            twin = next((c for c in credits if c["src"] != e["source_kind"] and not c["paired"]
                         and abs(c["amount"] - a) <= AMOUNT_TOL and abs((c["day"] - d).days) <= PAIR_DAYS), None)
            if twin:            # merchant "refund processed" + bank credit of the same money
                twin["paired"] = True
                continue
            refunded += a
            credits.append({"amount": a, "day": d, "src": e["source_kind"], "paired": False, "initiated": False})
            lines.append((e["id"], "reversal" if t == "reversed" else "refund", -a, d))
            left = a
            exact = next((p for p in pending if abs(p["amount"] - left) <= AMOUNT_TOL), None)
            if exact:
                pending.remove(exact); left = 0
            for p in list(pending):
                if left <= 0:
                    break
                take = min(p["amount"], left); p["amount"] -= take; left -= take
                if p["amount"] <= AMOUNT_TOL:
                    pending.remove(p)
            if left > 0:        # money beyond what was announced: mark the matching notice as seen
                for c in credits:
                    c["initiated"] = True
    net = charged - refunded + fees
    pend_amt = sum(p["amount"] for p in pending)
    due = min((p["due"] for p in pending), default=None)
    flag = None
    if pending and due and today > due:
        state, flag = "refund_overdue", "refund_not_received"
    elif pending:
        state = "reversal_pending" if any(p["kind"] == "reversal" for p in pending) else "refund_pending"
    elif charged == 0 and fees == 0 and refunded > 0:
        state, flag = "orphan_credit", "needs_review"
    elif failed and charged == 0:
        state = "failed"
    elif failed and refunded >= charged:
        state = "reversed"
    elif refunded > charged + fees + AMOUNT_TOL:
        state, flag = "refunded", "over_refund"
    elif refunded > 0 and (cancelled or refunded >= charged - AMOUNT_TOL):
        state = "refunded"
    elif refunded > 0:
        state = "partially_refunded"
    elif cancelled:
        state = "cancelled"
    elif modified:
        state = "modified"
    else:
        state = "open"
    if mismatch and not flag:
        flag = "charge_amount_mismatch"
    return {"charged": charged, "refunded": refunded, "fees": fees, "pending": pend_amt, "net": net,
            "projected_net": max(0, net - pend_amt) if charged or fees else net - pend_amt,
            "state": state, "flag": flag, "expected_by": due.isoformat() if due else None}, lines


SNAP = ("state", "flag", "charged", "refunded", "fees", "pending", "net", "projected_net", "expected_by")


def recompute(con, lid: int, *, today: date | None = None, actor: str = "linker", action: str = "recompute",
              event_id=None, detail=None) -> dict:
    today = today or datetime.now(IST).date()
    lc = con.execute("SELECT * FROM lifecycles WHERE id=?", (lid,)).fetchone()
    events = con.execute("SELECT * FROM lifecycle_events WHERE lifecycle_id=? AND status IN ('linked','review') "
                         "ORDER BY occurred_at, id", (lid,)).fetchall()
    nums, lines = _replay(events, lc["merchant_family"], today)
    before = {k: lc[k] for k in SNAP}
    opened = min((e["occurred_at"] for e in events), default=lc["opened_at"])
    con.execute(f"UPDATE lifecycles SET {', '.join(k + '=?' for k in SNAP)}, opened_at=?, last_event_at=?, "
                "updated_at=? WHERE id=?",
                (*[nums[k] for k in SNAP], opened, max((e["occurred_at"] for e in events), default=opened),
                 _now(), lid))
    _rebuild_adjustments(con, lid, lines, opened, actor, event_id)
    if before != nums or action != "recompute":
        _audit(con, lid, event_id, actor, action, before, nums, detail)
    _apply_allocations(con, lid, actor, event_id)
    return nums


def _rebuild_adjustments(con, lid, lines, opened, actor, event_id):
    policy = setting(con, "lifecycle_refund_month_policy")
    orig_month = _day(opened).strftime("%Y-%m")
    old = {(r["event_id"], r["kind"]): r["amount"] for r in
           con.execute("SELECT event_id, kind, amount FROM lifecycle_adjustments WHERE lifecycle_id=?", (lid,))}
    con.execute("DELETE FROM lifecycle_adjustments WHERE lifecycle_id=?", (lid,))
    for eid, kind, amt, d in lines:
        month = d.strftime("%Y-%m")
        if policy == "original_month" and kind in ("refund", "reversal", "fare_difference"):
            month = orig_month
        con.execute("INSERT INTO lifecycle_adjustments(lifecycle_id, event_id, kind, amount, occurred_on, "
                    "effective_month, policy) VALUES(?,?,?,?,?,?,?)", (lid, eid, kind, amt, d.isoformat(), month, policy))
        if kind != "charge" and old.get((eid, kind)) != amt:
            _audit(con, lid, eid, actor, "adjustment", None,
                   {"kind": kind, "amount": amt, "effective_month": month, "policy": policy}, None)


def _audit(con, lid, event_id, actor, action, before, after, detail):
    con.execute("INSERT INTO lifecycle_audit(lifecycle_id, event_id, at, actor, action, before, after, detail) "
                "VALUES(?,?,?,?,?,?,?,?)", (lid, event_id, _now(), actor, action,
                                            json.dumps(before) if before is not None else None,
                                            json.dumps(after) if after is not None else None,
                                            json.dumps(detail) if detail is not None else None))


def _scale_to(bases: list[int], total: int) -> list[int]:
    """Split `total` over `bases` in proportion, largest remainder first, so the result sums to `total` exactly."""
    bases = [max(0, b) for b in bases]
    s = sum(bases)
    if not bases:
        return []
    if s == 0 or total <= 0:
        return [0] * len(bases)
    raw = [b * total / s for b in bases]
    out = [int(x) for x in raw]
    order = sorted(range(len(raw)), key=lambda i: -(raw[i] - out[i]))
    for i in order[: max(0, total - sum(out))]:
        out[i] += 1
    return out


def _alloc_target(base_allocs: list[int], part_base: int, part_amount: int) -> int:
    tb = sum(base_allocs)
    if tb == part_base:      # the cart was fully split: the shares follow the cart exactly
        return part_amount
    return round(tb * part_amount / part_base) if part_base else 0


def _apply_allocations(con, lid, actor, event_id):
    """Write the lifecycle's net into its flat expense: total, carts and shares, each rescaled from a frozen base
    snapshot (so repeated refunds never drift and a rejected link restores the original). This is the only code
    that nets a refund into an expense (moved here). Shares added or changed by hand after the snapshot are
    re-based to the original scale first, so they are never cut twice."""
    if setting(con, "lifecycle_adjust_allocations") != "1":
        return
    lc = con.execute("SELECT * FROM lifecycles WHERE id=?", (lid,)).fetchone()
    if not lc["expense_id"] or lc["charged"] <= 0:
        return
    eid = lc["expense_id"]
    try:
        exp = con.execute("SELECT total FROM expenses WHERE id=?", (eid,)).fetchone()
        parts = con.execute("SELECT id, amount FROM parts WHERE expense_id=? ORDER BY position, id", (eid,)).fetchall()
        cur = con.execute("SELECT a.part_id, a.person_id, a.amount FROM allocations a JOIN parts p ON p.id=a.part_id "
                          "WHERE p.expense_id=? ORDER BY a.part_id, a.person_id", (eid,)).fetchall()
    except Exception:  # noqa: BLE001 - no ledger tables in a bare DB
        return
    if not exp:
        return
    target = lc["projected_net"] if setting(con, "lifecycle_net_basis") == "projected" else lc["net"]
    ratio = max(0, target) / lc["charged"]
    ebase = con.execute("SELECT total FROM lifecycle_expense_base WHERE lifecycle_id=?", (lid,)).fetchone()
    if not ebase:
        if abs(ratio - 1) < 1e-9:
            return
        con.execute("INSERT INTO lifecycle_expense_base VALUES(?,?,?)", (lid, eid, exp["total"]))
        con.executemany("INSERT OR IGNORE INTO lifecycle_part_base VALUES(?,?,?)", [(lid, p["id"], p["amount"]) for p in parts])
        con.executemany("INSERT OR IGNORE INTO lifecycle_alloc_base VALUES(?,?,?,?)",
                        [(lid, r["part_id"], r["person_id"], r["amount"]) for r in cur])
        ebase = {"total": exp["total"]}
    base_total = ebase["total"]
    new_total = max(0, target) if base_total == lc["charged"] else round(base_total * ratio)
    pbase = {r[0]: r[1] for r in con.execute("SELECT part_id, amount FROM lifecycle_part_base WHERE lifecycle_id=?", (lid,))}
    for p in parts:   # a cart added after the snapshot counts at its current amount
        if p["id"] not in pbase:
            pbase[p["id"]] = p["amount"]
            con.execute("INSERT INTO lifecycle_part_base VALUES(?,?,?)", (lid, p["id"], p["amount"]))
    ids = [p["id"] for p in parts]
    new_parts = _scale_to([pbase[i] for i in ids], new_total) if sum(pbase[i] for i in ids) == base_total else \
        [round(pbase[i] * ratio) for i in ids]
    cur_part = {p["id"]: p["amount"] for p in parts}
    before, after = {}, {}
    for pid, new_amt in zip(ids, new_parts):
        cur_a = {r["person_id"]: r["amount"] for r in cur if r["part_id"] == pid}
        base_a = {r[0]: r[1] for r in con.execute("SELECT person_id, amount FROM lifecycle_alloc_base WHERE "
                                                  "lifecycle_id=? AND part_id=? ORDER BY person_id", (lid, pid))}
        people = sorted(base_a)
        expect = dict(zip(people, _scale_to([base_a[k] for k in people],
                                            _alloc_target([base_a[k] for k in people], pbase[pid], cur_part[pid]))))
        if cur_a != expect:   # shares set by hand since the last write: re-base them to the original scale
            f = pbase[pid] / cur_part[pid] if cur_part[pid] else 1
            base_a = {k: round(v * f) for k, v in cur_a.items()}
            con.execute("DELETE FROM lifecycle_alloc_base WHERE lifecycle_id=? AND part_id=?", (lid, pid))
            con.executemany("INSERT INTO lifecycle_alloc_base VALUES(?,?,?,?)",
                            [(lid, pid, k, v) for k, v in base_a.items()])
            people = sorted(base_a)
        new_a = _scale_to([base_a[k] for k in people], _alloc_target([base_a[k] for k in people], pbase[pid], new_amt))
        for k, n in zip(people, new_a):
            before[f"{pid}:{k}"], after[f"{pid}:{k}"] = cur_a.get(k), n
            if cur_a.get(k) != n:
                con.execute("INSERT OR REPLACE INTO allocations(part_id, person_id, amount) VALUES(?,?,?)", (pid, k, n))
        if cur_part[pid] != new_amt:
            con.execute("UPDATE parts SET amount=? WHERE id=?", (new_amt, pid))
    if exp["total"] != new_total:
        con.execute("UPDATE expenses SET total=? WHERE id=?", (new_total, eid))
        _audit(con, lid, event_id, actor, "expense_total", {"total": exp["total"]}, {"total": new_total},
               {"expense_id": eid, "ratio": round(ratio, 6)})
    if before != after:
        _audit(con, lid, event_id, actor, "allocations", before, after, {"ratio": round(ratio, 6)})


# ---------- reads and sweeps ----------

def sweep(con, today: date | None = None, actor: str = "sweep") -> list[int]:
    """Re-check every lifecycle that waits for money; returns ids that are (now) refund_overdue."""
    ensure_schema(con)
    ids = [r[0] for r in con.execute("SELECT id FROM lifecycles WHERE pending>0")]
    out = []
    for lid in ids:
        if recompute(con, lid, today=today, actor=actor)["state"] == "refund_overdue":
            out.append(lid)
    return out


def get(con, lid: int) -> dict:
    lc = dict(con.execute("SELECT * FROM lifecycles WHERE id=?", (lid,)).fetchone())
    lc["refs"] = [dict(r) for r in con.execute("SELECT kind, value FROM lifecycle_refs WHERE lifecycle_id=?", (lid,))]
    return lc


def expense_net(con, expense_id: int) -> int | None:
    """Net amount the flat should split for this expense, or None when no lifecycle covers it (use expense.total)."""
    ensure_schema(con)
    row = con.execute("SELECT net, projected_net FROM lifecycles WHERE expense_id=? AND state!='merged' "
                      "ORDER BY id LIMIT 1", (expense_id,)).fetchone()
    if not row:
        return None
    return row["projected_net"] if setting(con, "lifecycle_net_basis") == "projected" else row["net"]


def open_reviews(con) -> list[dict]:
    ensure_schema(con)
    return [dict(r) for r in con.execute("SELECT * FROM lifecycle_reviews WHERE status='open' ORDER BY id")]


def month_totals(con, month: str) -> dict:
    """Cash-basis totals for YYYY-MM by kind (charges in their own month; refunds per the month policy)."""
    ensure_schema(con)
    out = {r[0]: r[1] for r in con.execute("SELECT kind, SUM(amount) FROM lifecycle_adjustments a JOIN lifecycles l "
                                           "ON l.id=a.lifecycle_id WHERE effective_month=? AND l.state!='merged' "
                                           "GROUP BY kind", (month,))}
    out["net"] = sum(out.values())
    return out
