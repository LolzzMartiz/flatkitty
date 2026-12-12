"""Recurring payments and subscriptions engine: signal ingestion, pattern detection, cycles, and summaries."""

from __future__ import annotations

import calendar
import datetime
import json
import re
import sqlite3
import subprocess
import sys
from typing import Any, Callable

from . import db, extract, recurring_rules as rules

KIND_CATEGORY: dict[str, str] = {
    "rent": "Rent & Home",
    "subscription": "Rent & Home",
    "utility": "Bills & Utilities",
    "card_bill": "Self Transfer",
    "other": "Other",
}

EARLY_DAYS = 20
LATE_DAYS = 10
CARD_TOLERANCE = 200
AUTO_DEBIT_GRACE = 2
MIN_CYCLE_GAP = 20
BUSY_LIMIT = 6
MARK_EARLY_DAYS = 3      # a manual "mark paid" more than this many days before due needs force (R2)
CANDIDATE_DAYS = 20      # "Did you pay?" looks for payments within ± this many days of the due date

_RENT_WORD_RE = re.compile(r"\brent\b", re.IGNORECASE)
_EXCLUDED_CATEGORIES = frozenset({"Self Transfer", "Investments", "Refunds & Cashback"})
_STATE_ORDER: dict[str, int] = {
    "overdue": 0,
    "due_soon": 1,
    "partial": 2,
    "upcoming": 3,
    "paid": 4,
    "skipped": 5,
    "suggested": 6,
    "paused": 7,
    "ended": 8,
    "dismissed": 9,
}

_KIND_AMOUNT_RANK: dict[str, int] = {
    "order": 4,
    "started": 4,
    "renewed": 4,
    "mandate": 3,
    "reminder": 2,
    "plan_change": 4,
}


def _effective_amount_rank(
    kind: str | None, amount_rank: int | None
) -> int | None:
    """Return effective amount rank: explicit amount_rank if not None, else kind default."""
    if amount_rank is not None:
        return int(amount_rank)
    return _KIND_AMOUNT_RANK.get(kind or "")


def default_tolerance(amount: int | None) -> int | None:
    """Return default paise tolerance max(₹50, 10%) or None when amount is None."""
    if amount is None:
        return None
    return max(5000, amount // 10)


def _default_remind_days(kind: str | None) -> int:
    """Return default reminder lead days (5 for rent/card_bill, else 3)."""
    return 5 if kind in {"rent", "card_bill"} else 3


def _today(today: datetime.date | None = None) -> datetime.date:
    """Resolve explicit test date or current local date."""
    return today if today is not None else datetime.date.today()


def _now_iso() -> str:
    """Return current local ISO timestamp to seconds."""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _parse_iso_date(value: str | None) -> datetime.date | None:
    """Parse YYYY-MM-DD (or ISO prefix) into a date object."""
    if not value or len(value) < 10:
        return None
    try:
        return datetime.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _parse_iso_dt(value: str | None) -> datetime.datetime | None:
    """Parse an ISO timestamp string into a datetime object."""
    if not value:
        return None
    try:
        return datetime.datetime.fromisoformat(value)
    except ValueError:
        d = _parse_iso_date(value)
        if d is not None:
            return datetime.datetime(d.year, d.month, d.day)
        return None


def _format_rupees(paise: int) -> str:
    """Format paise as ₹X or ₹X,XXX.YY without trailing .00."""
    rupees = paise / 100.0
    if abs(rupees - round(rupees)) < 1e-6:
        return f"₹{int(round(rupees)):,}"
    return f"₹{rupees:,.2f}"


# ---------------------------------------------------------------------------
# Date helpers
# ---------------------------------------------------------------------------


def clamp_day(year: int, month: int, day: int) -> datetime.date:
    """Return date(year, month, day) with day clamped to the month's valid range."""
    last = calendar.monthrange(year, month)[1]
    clamped = max(1, min(day, last))
    return datetime.date(year, month, clamped)


def add_months(d: datetime.date, n: int, day: int | None = None) -> datetime.date:
    """Shift date d by n calendar months, keeping day (or d.day) clamped."""
    total_months = (d.year * 12 + (d.month - 1)) + n
    year, zero_month = divmod(total_months, 12)
    target_day = d.day if day is None else day
    return clamp_day(year, zero_month + 1, target_day)


def next_monthly(due_day: int, on_or_after: datetime.date) -> datetime.date:
    """Return the first date >= on_or_after with day == due_day (clamped)."""
    candidate = clamp_day(on_or_after.year, on_or_after.month, due_day)
    if candidate >= on_or_after:
        return candidate
    return add_months(on_or_after, 1, day=due_day)


def day_distance(d1: int, d2: int) -> int:
    """Circular day-of-month distance in a 30-day month with days clamped to 1..30."""
    a = max(1, min(30, int(d1)))
    b = max(1, min(30, int(d2)))
    diff = abs(a - b)
    return min(diff, 30 - diff)


def _window_end_date(due_on: datetime.date, due_window_end: int | None) -> datetime.date:
    """Compute the end date of a due window starting on due_on."""
    if due_window_end is None:
        return due_on
    if due_window_end >= due_on.day:
        return clamp_day(due_on.year, due_on.month, due_window_end)
    return add_months(due_on, 1, day=due_window_end)


# ---------------------------------------------------------------------------
# Key matching & brand helpers
# ---------------------------------------------------------------------------


def _key_matches(key_a: str | None, key_b: str | None) -> bool:
    """Return True if normalized keys are equal or one is a token-boundary prefix of the other."""
    a = rules._norm_key(key_a or "")
    b = rules._norm_key(key_b or "")
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_s = (a, b) if len(a) < len(b) else (b, a)
    return long_s.startswith(short) and not long_s[len(short)].isalnum()


def _amount_within(a: int | None, b: int | None, tol: int | None) -> bool:
    """Return True when |a - b| <= tol (or when any value is None)."""
    if a is None or b is None or tol is None:
        return True
    return abs(a - b) <= tol


def _pattern_amount_similar(a1: int, a2: int) -> bool:
    """Return True if two cycle amounts pass the pattern detector similarity check."""
    diff = abs(a1 - a2)
    if a1 < 500000 and a2 < 500000:
        return diff <= 50000
    larger = max(abs(a1), abs(a2))
    return diff * 10 <= larger


def _median_int(values: list[int]) -> int | None:
    """Return integer median of non-empty list of ints."""
    if not values:
        return None
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return (s[mid - 1] + s[mid]) // 2


def _item_brand(con: sqlite3.Connection, item: sqlite3.Row) -> str | None:
    """Resolve canonical brand from item name or any of its payee keys."""
    b = rules.brand_of(item["name"] or "")
    if b:
        return b
    payees = con.execute(
        "SELECT merchant_key, label FROM recurring_payees WHERE recurring_id=?",
        (item["id"],),
    ).fetchall()
    for p in payees:
        b = rules.brand_of(p["merchant_key"] or "") or rules.brand_of(p["label"] or "")
        if b:
            return b
    return None


def _item_card_ident(item: sqlite3.Row) -> tuple[str | None, str | None]:
    """Return (bank, last4) for a card_bill recurring item."""
    bank, last4 = rules.card_ident(f"{item['instrument'] or ''} {item['name'] or ''}")
    if item["ref"]:
        last4 = str(item["ref"]).strip()
    return bank, last4


def _card_item_bank(con: sqlite3.Connection, item: sqlite3.Row) -> str | None:
    """Return bank for a card_bill item from its ident or stored statement signals."""
    bank, _ = _item_card_ident(item)
    if bank:
        return bank.upper()
    sig_rows = con.execute(
        "SELECT detail FROM recurring_signals WHERE recurring_id=? AND kind='statement'",
        (item["id"],),
    ).fetchall()
    for sr in sig_rows:
        s_bank, _ = rules.card_ident(sr["detail"] or "")
        if s_bank:
            return s_bank.upper()
    return None


# ---------------------------------------------------------------------------
# A. Signals -> items
# ---------------------------------------------------------------------------


def _find_cardless_card_item(
    con: sqlite3.Connection, rows: list[sqlite3.Row], sig: dict[str, Any]
) -> sqlite3.Row | None:
    """Find a card_bill item matching a card-less signal (no card_last4)."""
    card_items = [r for r in rows if r["kind"] == "card_bill"]
    bank = (sig.get("card_bank") or "").upper() or None
    if bank:
        candidates = [r for r in card_items if _card_item_bank(con, r) == bank]
    else:
        candidates = card_items

    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]

    sig_due_on = sig.get("due_on")
    if sig_due_on:
        due_matches = [
            r
            for r in candidates
            if con.execute(
                "SELECT 1 FROM recurring_cycles WHERE recurring_id=? AND due_on=?",
                (r["id"], sig_due_on),
            ).fetchone()
            is not None
        ]
        if len(due_matches) == 1:
            return due_matches[0]

    sig_amount = sig.get("amount")
    if sig_amount is not None:
        amt_matches: list[sqlite3.Row] = []
        for r in candidates:
            latest_cyc = con.execute(
                """SELECT amount FROM recurring_cycles
                   WHERE recurring_id=? AND amount IS NOT NULL
                   ORDER BY due_on DESC LIMIT 1""",
                (r["id"],),
            ).fetchone()
            if latest_cyc is not None and abs(int(latest_cyc["amount"]) - int(sig_amount)) <= CARD_TOLERANCE:
                amt_matches.append(r)
        if len(amt_matches) == 1:
            return amt_matches[0]

    return None


def _find_mandate_brand_item(
    con: sqlite3.Connection, rows: list[sqlite3.Row], sig: dict[str, Any]
) -> sqlite3.Row | None:
    """Find a non-dismissed brand item for a mandate/mandate_rejected signal not matched by ref."""
    sig_brand = sig.get("brand")
    if not sig_brand:
        return None
    candidates = [r for r in rows if _item_brand(con, r) == sig_brand]
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]

    sig_amount = sig.get("amount")
    if sig_amount is not None:
        eligible_amt: list[tuple[int, int, sqlite3.Row]] = []
        for r in candidates:
            if r["amount"] is None:
                continue
            item_amt = int(r["amount"])
            tol = (
                int(r["amount_tolerance"])
                if r["amount_tolerance"] is not None
                else (default_tolerance(item_amt) or 0)
            )
            max_diff = max(tol, int(round(item_amt * 0.02)), 1000)
            diff = abs(int(sig_amount) - item_amt)
            if diff <= max_diff:
                eligible_amt.append((diff, int(r["id"]), r))
        if eligible_amt:
            eligible_amt.sort(key=lambda tup: (tup[0], tup[1]))
            return eligible_amt[0][2]

    unlinked_mandates = [
        r
        for r in candidates
        if con.execute(
            """SELECT 1 FROM recurring_signals
               WHERE recurring_id=? AND kind IN ('mandate', 'mandate_rejected')
               LIMIT 1""",
            (r["id"],),
        ).fetchone()
        is None
    ]
    if len(unlinked_mandates) == 1:
        return unlinked_mandates[0]

    return None


def _find_item(con: sqlite3.Connection, sig: dict[str, Any]) -> sqlite3.Row | None:
    """Find an existing non-dismissed recurring item matching sig."""
    item_kind = sig.get("item_kind")
    sig_ref = sig.get("ref")
    sig_brand = sig.get("brand")
    sig_kind = sig.get("kind")
    sig_amount = sig.get("amount")
    sig_due_on = sig.get("due_on")

    rows = con.execute(
        "SELECT * FROM recurring WHERE COALESCE(status, '') != 'dismissed' ORDER BY id ASC"
    ).fetchall()

    # 1. Card bill items
    if item_kind == "card_bill":
        last4 = sig.get("card_last4") or sig_ref
        if last4:
            card_items = [r for r in rows if r["kind"] == "card_bill"]
            for r in card_items:
                if (r["ref"] or "") == str(last4):
                    return r
            return None
        return _find_cardless_card_item(con, rows, sig)

    # 2. Match by ref on item or previous signals (UMRN lives on signals)
    if sig_ref:
        ref_str = str(sig_ref)
        for r in rows:
            if (r["ref"] or "") == ref_str:
                return r
        sig_row = con.execute(
            """SELECT s.recurring_id FROM recurring_signals s
               JOIN recurring r ON r.id = s.recurring_id
               WHERE s.ref = ? AND s.recurring_id IS NOT NULL
                 AND COALESCE(r.status, '') != 'dismissed'
               ORDER BY r.id ASC LIMIT 1""",
            (ref_str,),
        ).fetchone()
        if sig_row:
            for r in rows:
                if r["id"] == sig_row["recurring_id"]:
                    return r

    # 2b. Mandate / mandate_rejected with brand when ref is not an existing item/signal ref
    if sig_kind in {"mandate", "mandate_rejected"} and sig_brand:
        return _find_mandate_brand_item(con, rows, sig)

    # 3. Match by brand
    if sig_brand:
        brand_items = [r for r in rows if _item_brand(con, r) == sig_brand]
        if sig_ref and sig_kind not in {"mandate", "mandate_rejected"}:
            ref_str = str(sig_ref)
            brand_items = [
                r
                for r in brand_items
                if not r["ref"] or str(r["ref"]) == ref_str
            ]
        if len(brand_items) == 1:
            return brand_items[0]
        if len(brand_items) > 1:
            if sig_amount is not None:
                amt_matches = [
                    r
                    for r in brand_items
                    if r["amount"] is not None
                    and abs(r["amount"] - sig_amount)
                    <= (r["amount_tolerance"] or default_tolerance(r["amount"]) or 0)
                ]
                if amt_matches:
                    return amt_matches[0]
            if sig_kind in {"mandate", "mandate_rejected"}:
                return None
            due_dt = _parse_iso_date(sig_due_on)
            if due_dt is not None:
                with_day = [r for r in brand_items if r["due_day"] is not None]
                if with_day:
                    best = min(
                        with_day,
                        key=lambda r: day_distance(int(r["due_day"]), due_dt.day),
                    )
                    if day_distance(int(best["due_day"]), due_dt.day) <= 5:
                        return best
            return None

    return None


def _create_from_signal(
    con: sqlite3.Connection, at: str, sig: dict[str, Any], now: str
) -> int:
    """Create a new active email-sourced recurring item from a signal."""
    item_kind = sig.get("item_kind") or "subscription"
    category = KIND_CATEGORY.get(item_kind, "Other")
    cadence = sig.get("cadence") or "monthly"
    sig_kind = sig.get("kind")
    sig_ref = sig.get("ref")
    brand = sig.get("brand")
    email_date = at[:10] if at else None

    if item_kind == "card_bill":
        bank = (sig.get("card_bank") or "").upper() or None
        last4 = sig.get("card_last4") or sig_ref
        if bank and last4:
            name = f"{bank} card •{last4}"
            instrument = f"{bank} •{last4}"
        elif last4:
            name = f"Card •{last4}"
            instrument = f"•{last4}"
        else:
            name = bank or "Card"
            instrument = bank
        amount = None
        tol = CARD_TOLERANCE
        ref = str(last4) if last4 else None
        due_dt = _parse_iso_date(sig.get("due_on"))
        due_day = sig.get("due_day") or (due_dt.day if due_dt else None)
        started_on = sig.get("started_on") or sig.get("statement_on") or email_date
    else:
        title_brand = (brand or "Subscription").title()
        if sig_kind == "order" and sig_ref and item_kind == "subscription":
            name = f"{title_brand} #{sig_ref}"
        else:
            name = title_brand
        instrument = None
        amount = sig.get("amount")
        tol = default_tolerance(amount)
        ref = str(sig_ref) if (sig_ref and sig_kind not in {"mandate", "mandate_rejected"}) else None
        due_dt = _parse_iso_date(sig.get("due_on"))
        start_dt = _parse_iso_date(sig.get("started_on"))
        due_day = sig.get("due_day")
        if due_day is None and due_dt is not None:
            due_day = due_dt.day
        if due_day is None and start_dt is not None:
            due_day = start_dt.day
        started_on = sig.get("started_on")
        if not started_on and sig_kind in {"order", "started", "mandate"}:
            started_on = email_date

    ends_on: str | None = None
    tenure = sig.get("tenure_months")
    if tenure and started_on:
        st_dt = _parse_iso_date(started_on)
        if st_dt is not None:
            ends_on = add_months(st_dt, int(tenure)).isoformat()

    pay_method = sig.get("pay_method")
    warning = sig.get("warning")
    remind_days = _default_remind_days(item_kind)

    cur = con.execute(
        """INSERT INTO recurring(
               name, kind, category, status, source, confidence, cadence, every_days,
               due_day, due_window_end, next_due, amount, amount_tolerance, pay_method,
               instrument, ref, started_on, ends_on, note, warning, remind_days,
               created_at, updated_at, seen
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
        (
            name,
            item_kind,
            category,
            "active",
            "email",
            "high",
            cadence,
            None,
            due_day,
            None,
            sig.get("due_on"),
            amount,
            tol,
            pay_method,
            instrument,
            ref,
            started_on,
            ends_on,
            None,
            warning,
            remind_days,
            now,
            now,
        ),
    )
    item_id = int(cur.lastrowid)

    if item_kind != "card_bill" and brand:
        for alias, mapped in rules.MERCHANT_ALIASES.items():
            if mapped == brand:
                mkey = f"out:{alias}"
                con.execute(
                    """INSERT OR IGNORE INTO recurring_payees(
                           recurring_id, merchant_key, label, active, since, until
                       ) VALUES(?,?,?,1,?,NULL)""",
                    (item_id, mkey, alias, started_on),
                )

    return item_id


def _upsert_cycle(
    con: sqlite3.Connection,
    item_id: int,
    due_on: str,
    amount: int | None,
    min_due: int | None,
    msg_id: str,
    opened_on: str | None = None,
) -> None:
    """Insert or update an email-anchored cycle, overriding computed cycles within ±10 days."""
    due_dt = _parse_iso_date(due_on)
    if due_dt is not None:
        lo = (due_dt - datetime.timedelta(days=10)).isoformat()
        hi = (due_dt + datetime.timedelta(days=10)).isoformat()
        con.execute(
            """DELETE FROM recurring_cycles
               WHERE recurring_id = ?
                 AND due_on != ?
                 AND due_on BETWEEN ? AND ?
                 AND COALESCE(status, '') NOT IN ('paid', 'partial', 'skipped')
                 AND (source_msg IS NULL OR COALESCE(estimated, 0) = 1)""",
            (item_id, due_on, lo, hi),
        )

    con.execute(
        """INSERT OR IGNORE INTO recurring_cycles(
               recurring_id, due_on, amount, min_due, status, source_msg, opened_on, estimated
           ) VALUES(?,?,?,?,'upcoming',?,?,0)""",
        (item_id, due_on, amount, min_due, msg_id, opened_on),
    )

    existing = con.execute(
        "SELECT * FROM recurring_cycles WHERE recurring_id=? AND due_on=?",
        (item_id, due_on),
    ).fetchone()
    if existing:
        new_amt = amount if amount is not None else existing["amount"]
        new_min = min_due if min_due is not None else existing["min_due"]
        new_opened = opened_on if opened_on is not None else existing["opened_on"]
        new_msg = msg_id or existing["source_msg"]
        con.execute(
            """UPDATE recurring_cycles
               SET amount=?, min_due=?, source_msg=?, opened_on=?, estimated=0
               WHERE id=?""",
            (new_amt, new_min, new_msg, new_opened, existing["id"]),
        )


def _rounding_tolerance(amount: int) -> int:
    """Paise difference treated as rounding, not a price change: max(₹1, 1%)."""
    return max(100, abs(int(amount)) // 100)


def _amount_confirmed(
    con: sqlite3.Connection, item_id: int, msg_id: str, at: str | None, amount: int
) -> bool:
    """True when another email for this item, from a different month, states the same new amount (R4)."""
    month = (at or "")[:7]
    tol = _rounding_tolerance(amount)
    rows = con.execute(
        """SELECT amount, at FROM recurring_signals
           WHERE recurring_id=? AND msg_id!=? AND amount IS NOT NULL
             AND kind IN ('order','started','reminder','renewed','mandate','plan_change')""",
        (item_id, msg_id),
    ).fetchall()
    return any(
        abs(int(r["amount"]) - amount) <= tol and str(r["at"] or "")[:7] != month for r in rows
    )


def _apply_effects(
    con: sqlite3.Connection,
    item_id: int,
    msg_id: str,
    at: str,
    sig: dict[str, Any],
    now: str,
) -> None:
    """Apply signal side-effects to its resolved recurring item and cycles."""
    item = con.execute("SELECT * FROM recurring WHERE id=?", (item_id,)).fetchone()
    if not item:
        return

    sig_kind = sig.get("kind")
    sig_amount = sig.get("amount")
    sig_due_on = sig.get("due_on")
    email_date = at[:10] if at else None

    updates: dict[str, Any] = {"updated_at": now}

    # Amount update from non-card email signals using effective rank priority
    if (
        sig_kind in {"order", "started", "reminder", "renewed", "mandate", "plan_change"}
        and item["kind"] != "card_bill"
        and item["source"] == "email"
        and sig_amount is not None
    ):
        sig_eff_rank = _effective_amount_rank(sig_kind, sig.get("amount_rank"))
        other_rows = con.execute(
            """SELECT kind, amount_rank, at FROM recurring_signals
               WHERE recurring_id=? AND msg_id!=? AND amount IS NOT NULL
                 AND kind IN ('order','started','reminder','renewed','mandate','plan_change')""",
            (item_id, msg_id),
        ).fetchall()

        best_other_rank: int | None = None
        latest_best_at: str | None = None
        for o_row in other_rows:
            o_rank = _effective_amount_rank(o_row["kind"], o_row["amount_rank"])
            if o_rank is None:
                continue
            o_at = str(o_row["at"] or "")
            if best_other_rank is None or o_rank > best_other_rank:
                best_other_rank = o_rank
                latest_best_at = o_at
            elif o_rank == best_other_rank and (
                latest_best_at is None or o_at > latest_best_at
            ):
                latest_best_at = o_at

        should_take = False
        if sig_eff_rank is not None:
            if best_other_rank is None or sig_eff_rank > best_other_rank:
                should_take = True
            elif sig_eff_rank == best_other_rank:
                should_take = latest_best_at is None or (at or "") >= latest_best_at
        else:
            should_take = best_other_rank is None and (
                latest_best_at is None or (at or "") >= latest_best_at
            )

        old_amt = item["amount"]
        if old_amt is None:
            if should_take:
                updates["amount"] = sig_amount
                updates["amount_tolerance"] = default_tolerance(sig_amount)
        elif old_amt != sig_amount:
            # R4: plan amount vs ad-hoc charges. Rounding never counts as a change; a much smaller
            # amount is an add-on (top-up, partial invoice) and never replaces the plan; "Price
            # changed" needs an explicit plan-change email or the same new amount in 2 cycles.
            yearly = (item["cadence"] or "") == "yearly"
            confirmed = bool(sig.get("plan_change")) or (
                not yearly and _amount_confirmed(con, item_id, msg_id, at, sig_amount)
            )
            if abs(old_amt - sig_amount) <= _rounding_tolerance(old_amt):
                if should_take:
                    updates["amount"] = sig_amount
            elif confirmed:
                updates["amount"] = sig_amount
                updates["amount_tolerance"] = default_tolerance(sig_amount)
                updates["note"] = f"Price changed from {_format_rupees(old_amt)}"
            elif sig_amount * 2 < old_amt:
                con.execute(
                    "UPDATE recurring_signals SET kind='addon' WHERE msg_id=? AND kind=?",
                    (msg_id, sig_kind),
                )
            elif should_take and sig_eff_rank is not None and (
                best_other_rank is None or sig_eff_rank > best_other_rank
            ):
                # A more trustworthy stated figure (e.g. order total over a mandate cap): adopt it quietly.
                updates["amount"] = sig_amount
                updates["amount_tolerance"] = default_tolerance(sig_amount)

    # Mandate / autopay updates
    if sig_kind == "mandate":
        updates["pay_method"] = "auto-debit"
        cur_warn = item["warning"] or ""
        if cur_warn.startswith("Auto-debit failed"):
            updates["warning"] = None
    elif sig_kind in {"mandate_rejected", "autopay_off"}:
        override_by_later_mandate = False
        if sig_kind == "mandate_rejected":
            mandate_rows = con.execute(
                """SELECT kind, at FROM recurring_signals
                   WHERE recurring_id=? AND kind IN ('mandate', 'mandate_rejected')""",
                (item_id,),
            ).fetchall()
            if mandate_rows:
                latest_m = max(mandate_rows, key=lambda r: str(r["at"] or ""))
                if latest_m["kind"] == "mandate" and str(latest_m["at"] or "") > str(at or ""):
                    override_by_later_mandate = True
        if not override_by_later_mandate:
            updates["pay_method"] = "link"
            if sig.get("warning"):
                updates["warning"] = sig["warning"]
    elif sig.get("pay_method") and not item["pay_method"]:
        updates["pay_method"] = sig["pay_method"]

    # Due day updates (monthly items): explicit due_day wins, then email due_on
    effective_cadence = sig.get("cadence") or item["cadence"] or "monthly"
    if sig.get("cadence") == "yearly":
        updates["cadence"] = "yearly"
    if effective_cadence == "monthly":
        if sig.get("due_day") is not None:
            updates["due_day"] = int(sig["due_day"])
        elif sig_due_on and sig_kind in {"reminder", "statement", "renewed", "order"}:
            d_dt = _parse_iso_date(sig_due_on)
            if d_dt is not None:
                updates["due_day"] = d_dt.day

    # Started on
    if item["started_on"] is None and sig.get("started_on"):
        updates["started_on"] = sig["started_on"]

    # Tenure ends_on
    if item["ends_on"] is None and sig.get("tenure_months"):
        st = updates.get("started_on") or item["started_on"] or email_date
        st_dt = _parse_iso_date(st)
        if st_dt is not None:
            updates["ends_on"] = add_months(st_dt, int(sig["tenure_months"])).isoformat()

    # Cancellation
    if sig_kind == "cancelled":
        updates["status"] = "ended"
        if email_date:
            updates["ends_on"] = email_date

    # Apply item column updates
    set_clause = ", ".join(f"{k}=?" for k in updates)
    con.execute(
        f"UPDATE recurring SET {set_clause} WHERE id=?",
        [*updates.values(), item_id],
    )

    # Refresh item snapshot after updates
    item = con.execute("SELECT * FROM recurring WHERE id=?", (item_id,)).fetchone()

    # Upsert cycle when due_on is present
    if sig_due_on and sig_kind in {"reminder", "statement", "renewed", "order", "validity", "invoice"}:
        cycle_amount = sig_amount if sig_amount is not None else item["amount"]
        min_due = sig.get("min_due") if item["kind"] == "card_bill" else None
        opened_on = sig.get("statement_on") if item["kind"] == "card_bill" else None
        _upsert_cycle(
            con,
            item_id=item_id,
            due_on=sig_due_on,
            amount=cycle_amount,
            min_due=min_due,
            msg_id=msg_id,
            opened_on=opened_on,
        )

    # R3: a card statement's "payments received" closes the previous open cycle (paid off the email rails)
    if sig_kind == "statement" and item["kind"] == "card_bill" and sig.get("payment_received"):
        _close_prev_card_cycle(con, item_id, sig, email_date)

    # Renewed email (or an invoice-only subscription's invoice, R7) marks that cycle paid unless a txn did
    if sig_kind in {"renewed", "invoice"} and sig_due_on:
        cyc = con.execute(
            "SELECT * FROM recurring_cycles WHERE recurring_id=? AND due_on=?",
            (item_id, sig_due_on),
        ).fetchone()
        if cyc and cyc["paid_txn"] is None:
            paid_amt = sig_amount if sig_amount is not None else cyc["amount"]
            con.execute(
                """UPDATE recurring_cycles
                   SET status='paid', paid_on=?, paid_amount=?
                   WHERE id=?""",
                (email_date, paid_amt, cyc["id"]),
            )


def _close_prev_card_cycle(
    con: sqlite3.Connection, item_id: int, sig: dict[str, Any], email_date: str | None
) -> None:
    """Mark the cycle before this statement paid (or partial) from the statement's payments received."""
    received = int(sig["payment_received"])
    cutoff = sig.get("due_on") or sig.get("statement_on") or email_date
    if not cutoff:
        return
    prev = con.execute(
        """SELECT * FROM recurring_cycles
           WHERE recurring_id=? AND due_on < ?
           ORDER BY due_on DESC LIMIT 1""",
        (item_id, cutoff),
    ).fetchone()
    if prev is None or prev["status"] in {"paid", "skipped"} or prev["amount"] is None:
        return
    bill = int(prev["amount"])
    if received >= bill - CARD_TOLERANCE:
        new_status = "paid"
    elif prev["min_due"] is not None and received >= int(prev["min_due"]):
        new_status = "partial"
    else:
        return
    paid_on = sig.get("statement_on") or email_date
    note = f"Closed by next statement: payment received {_format_rupees(received)}"
    con.execute(
        """UPDATE recurring_cycles
           SET status=?, paid_on=COALESCE(paid_on, ?), paid_amount=?, note=?
           WHERE id=?""",
        (new_status, paid_on, received, note, prev["id"]),
    )


def _adopt_cardless_card_signals(
    con: sqlite3.Connection, item_id: int, now: str
) -> None:
    """Adopt earlier unlinked card-less card signals matching a newly created card_bill item."""
    item = con.execute("SELECT * FROM recurring WHERE id=?", (item_id,)).fetchone()
    if not item or item["kind"] != "card_bill":
        return
    item_bank = _card_item_bank(con, item)
    if not item_bank:
        return

    stmt_dt = _parse_iso_date(item["started_on"])
    cyc_due_dates = {
        str(r["due_on"])
        for r in con.execute(
            "SELECT due_on FROM recurring_cycles WHERE recurring_id=? AND due_on IS NOT NULL",
            (item_id,),
        ).fetchall()
    }

    unlinked = con.execute(
        """SELECT msg_id, kind, ref, amount, amount_rank, due_on, detail, at
           FROM recurring_signals
           WHERE recurring_id IS NULL
             AND kind IN ('statement', 'reminder')
           ORDER BY at ASC, msg_id ASC"""
    ).fetchall()

    for s_row in unlinked:
        s_bank, s_last4 = rules.card_ident(s_row["detail"] or "")
        # Only card reminders of the same bank (a bank-less unlinked reminder may be a subscription's).
        if s_last4 or not s_bank or s_bank.upper() != item_bank:
            continue

        s_due_str = s_row["due_on"]
        s_due_dt = _parse_iso_date(s_due_str)
        matched = False
        if s_due_str and s_due_str in cyc_due_dates:
            matched = True
        elif stmt_dt is not None and s_due_dt is not None:
            delta_days = (s_due_dt - stmt_dt).days
            if 0 <= delta_days <= 45:
                matched = True

        if not matched:
            continue

        min_due: int | None = None
        m_min = re.search(
            r"\bmin(?:imum)?\s+due\s+(?:₹|rs\.?)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
            s_row["detail"] or "",
            re.IGNORECASE,
        )
        if m_min:
            try:
                min_due = int(round(float(m_min.group(1).replace(",", "")) * 100.0))
            except ValueError:
                min_due = None

        con.execute(
            "UPDATE recurring_signals SET recurring_id=? WHERE msg_id=? AND kind=?",
            (item_id, s_row["msg_id"], s_row["kind"]),
        )
        minimal_sig: dict[str, Any] = {
            "kind": s_row["kind"],
            "item_kind": "card_bill",
            "brand": None,
            "ref": item["ref"],
            "amount": s_row["amount"],
            "amount_rank": s_row["amount_rank"],
            "min_due": min_due,
            "due_on": s_row["due_on"],
            "statement_on": None,
            "started_on": None,
            "due_day": None,
            "tenure_months": None,
            "cadence": "monthly",
            "pay_method": None,
            "warning": None,
            "card_bank": item_bank,
            "card_last4": item["ref"],
            "detail": s_row["detail"] or "",
        }
        _apply_effects(con, item_id, s_row["msg_id"], s_row["at"] or now, minimal_sig, now)


def apply_signal(
    con: sqlite3.Connection,
    msg_id: str,
    at: str,
    sig: dict[str, Any],
    today: datetime.date | None = None,
) -> int | None:
    """Persist a single parsed signal and update or create its recurring item idempotently."""
    kind = str(sig.get("kind") or "")
    amount_rank = sig.get("amount_rank")
    cur = con.execute(
        """INSERT OR IGNORE INTO recurring_signals(
               msg_id, recurring_id, kind, ref, amount, amount_rank, due_on, detail, at
           ) VALUES(?,NULL,?,?,?,?,?,?,?)""",
        (
            msg_id,
            kind,
            sig.get("ref"),
            sig.get("amount"),
            amount_rank,
            sig.get("due_on"),
            sig.get("detail") or "",
            at,
        ),
    )
    if cur.rowcount == 0:
        row = con.execute(
            "SELECT recurring_id FROM recurring_signals WHERE msg_id=? AND kind=?",
            (msg_id, kind),
        ).fetchone()
        return row["recurring_id"] if row else None

    now = _now_iso()
    item = _find_item(con, sig)
    item_id: int | None = int(item["id"]) if item else None
    created_new = False

    if item_id is None:
        if kind == "mandate_rejected":
            return None
        creatable = {
            "order",
            "started",
            "mandate",
            "reminder",
            "statement",
            "renewed",
            "validity",
            "invoice",
        }
        if kind == "invoice" and not _invoice_months_ok(con, sig):
            return None
        if kind in creatable and (sig.get("brand") or sig.get("card_last4")):
            item_id = _create_from_signal(con, at, sig, now)
            created_new = True
            if kind in {"validity", "invoice"}:
                _mark_detected_suggestion(con, item_id, sig)
        else:
            return None

    con.execute(
        "UPDATE recurring_signals SET recurring_id=? WHERE msg_id=? AND kind=?",
        (item_id, msg_id, kind),
    )
    _apply_effects(con, item_id, msg_id, at, sig, now)
    if created_new and (sig.get("item_kind") == "card_bill" or sig.get("card_last4")):
        _adopt_cardless_card_signals(con, item_id, now)
    if created_new and kind == "invoice":
        # Earlier invoices that waited for the 2nd month become this item's history.
        for old in con.execute(
            """SELECT * FROM recurring_signals
               WHERE kind='invoice' AND ref=? AND recurring_id IS NULL AND msg_id!=?""",
            (sig.get("ref"), msg_id),
        ).fetchall():
            con.execute(
                "UPDATE recurring_signals SET recurring_id=? WHERE msg_id=? AND kind='invoice'",
                (item_id, old["msg_id"]),
            )
            old_sig = dict(sig, amount=old["amount"], due_on=old["due_on"])
            _apply_effects(con, item_id, old["msg_id"], old["at"], old_sig, now)
    return item_id


def _invoice_months_ok(con: sqlite3.Connection, sig: dict[str, Any]) -> bool:
    """An invoice-only subscription is created only after invoices from the same sender in 2+ months (R7)."""
    row = con.execute(
        """SELECT COUNT(DISTINCT substr(COALESCE(due_on, at), 1, 7)) AS n FROM recurring_signals
           WHERE kind='invoice' AND ref=?""",
        (sig.get("ref"),),
    ).fetchone()
    return bool(row and int(row["n"] or 0) >= 2)


def _mark_detected_suggestion(con: sqlite3.Connection, item_id: int, sig: dict[str, Any]) -> None:
    """Prepaid plans and invoice-only subscriptions found in email start as suggestions (R7)."""
    brand = sig.get("brand") or ""
    if sig.get("kind") == "validity":
        days = rules.PREPAID_PLANS.get(brand, {}).get(int(sig["amount"])) if sig.get("amount") else None
        name = f"{brand.title()} prepaid" if brand != "vi" else "Vi prepaid"
        note = "Prepaid plan: renews when the validity ends"
        con.execute(
            """UPDATE recurring SET status='suggested', confidence='medium', name=?, cadence='days',
                      every_days=?, note=? WHERE id=?""",
            (name, days, note, item_id),
        )
    else:
        con.execute(
            """UPDATE recurring SET status='suggested', confidence='medium', name=?, note=?
               WHERE id=?""",
            (brand.title(), "Invoice-only: billed by a monthly invoice email, no debit expected", item_id),
        )


def observe(
    con: sqlite3.Connection,
    msg: dict[str, Any],
    rec: Any = None,
    files: Callable[[], tuple[str, Any]] | None = None,
    today: datetime.date | None = None,
) -> list[dict[str, Any]]:
    """Inspect a Gmail message dictionary, apply any extracted recurring signals, and return them."""
    msg_id = str(msg["id"])
    sender = str(msg.get("sender") or "")
    subject = str(msg.get("subject") or "")
    attachment_text = ""
    if files is not None and rules.needs_attachments(sender, subject):
        attachment_text, _ = files()

    at = extract._iso(msg["internal_ms"])
    parsed_msg = {
        "id": msg_id,
        "sender": sender,
        "subject": subject,
        "text": extract.email_text(msg),
        "date": at,
    }
    signals = rules.parse(parsed_msg, attachment_text=attachment_text)
    for sig in signals:
        apply_signal(con, msg_id, at=at, sig=sig, today=today)
    return signals


def safe_observe(
    con: sqlite3.Connection,
    msg: dict[str, Any],
    rec: Any = None,
    files: Callable[[], tuple[str, Any]] | None = None,
    log: Callable[[str], Any] = print,
    today: datetime.date | None = None,
) -> list[dict[str, Any]]:
    """Run observe inside a SQLite SAVEPOINT, rolling back and logging on any error."""
    sp_opened = False
    try:
        con.execute("SAVEPOINT recurring_obs")
        sp_opened = True
        res = observe(con, msg, rec=rec, files=files, today=today)
        con.execute("RELEASE recurring_obs")
        return res
    except Exception as exc:
        if sp_opened:
            try:
                con.execute("ROLLBACK TO recurring_obs")
                con.execute("RELEASE recurring_obs")
            except Exception:
                pass
        msg_id = msg.get("id") if isinstance(msg, dict) else None
        log(f"recurring.observe skipped {msg_id}: {type(exc).__name__}: {exc}")
        return []


# ---------------------------------------------------------------------------
# B. Pattern detector & rent hint
# ---------------------------------------------------------------------------


def _self_names(con: sqlite3.Connection) -> list[str]:
    """Read lowercased self_names from settings."""
    row = con.execute("SELECT value FROM settings WHERE key='self_names'").fetchone()
    if not row or not row["value"]:
        return []
    return [part.strip().lower() for part in str(row["value"]).split(",") if part.strip()]


def _existing_payee_keys(con: sqlite3.Connection) -> list[str]:
    """Return all merchant_keys registered across all recurring items (any status)."""
    rows = con.execute("SELECT merchant_key FROM recurring_payees").fetchall()
    return [r["merchant_key"] for r in rows if r["merchant_key"]]


def _existing_brands(con: sqlite3.Connection) -> set[str]:
    """Return all canonical brands associated with any existing recurring item."""
    brands: set[str] = set()
    for r in con.execute("SELECT name FROM recurring").fetchall():
        b = rules.brand_of(r["name"] or "")
        if b:
            brands.add(b)
    for r in con.execute("SELECT merchant_key, label FROM recurring_payees").fetchall():
        for val in (r["merchant_key"], r["label"]):
            b = rules.brand_of(val or "")
            if b:
                brands.add(b)
    return brands


def _is_wallet_topup(merchant_key: str) -> bool:
    """Return True if merchant_key looks like a wallet top-up."""
    low = (merchant_key or "").lower()
    return any(tok in low for tok in ("wallet", "amazon pay", "top up", "topup"))


def _eligible_pattern_rows(
    con: sqlite3.Connection, ref_today: datetime.date
) -> list[sqlite3.Row]:
    """Fetch candidate outflow txns in the last 400 days after exclusions."""
    cutoff = (ref_today - datetime.timedelta(days=400)).isoformat()
    raw = con.execute(
        """SELECT * FROM txns
           WHERE direction = 'out'
             AND status = 'ok'
             AND recurring_id IS NULL
             AND substr(occurred_at, 1, 10) >= ?
           ORDER BY occurred_at ASC, id ASC""",
        (cutoff,),
    ).fetchall()

    self_list = _self_names(con)
    known_keys = _existing_payee_keys(con)
    known_brands = _existing_brands(con)

    kept: list[sqlite3.Row] = []
    for r in raw:
        cat = r["category"] or ""
        if cat in _EXCLUDED_CATEGORIES:
            continue
        mkey = r["merchant_key"] or ""
        merch = r["merchant"] or ""
        if rules.is_card_payment_key(mkey) or (r["method"] or "") == "Card bill":
            continue
        if _is_wallet_topup(mkey):
            continue
        low_m = f"{mkey} {merch}".lower()
        if any(sn in low_m for sn in self_list):
            continue
        if any(_key_matches(mkey, pk) for pk in known_keys):
            continue
        b = rules.brand_of(mkey) or rules.brand_of(merch)
        if b and b in known_brands:
            continue
        kept.append(r)
    return kept


def collapse(rows: list[sqlite3.Row | dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse duplicate rows within ±₹2 and 15 minutes (or matching msg_id) into payments."""
    if not rows:
        return []
    ordered = sorted(
        rows,
        key=lambda r: (str(r["occurred_at"] or ""), int(r["id"] or 0)),
    )
    payments: list[dict[str, Any]] = []
    cur_rows: list[Any] = []
    first_dt: datetime.datetime | None = None
    first_amt: int = 0
    cur_msg_ids: set[str] = set()

    def _flush(group: list[Any]) -> dict[str, Any]:
        head = group[0]
        keys: set[str] = set()
        cats: set[str] = set()
        txn_ids: list[int] = []
        label_parts: list[str] = []
        sources: set[str] = set()
        merchants: list[str] = []
        for g in group:
            if g["merchant_key"]:
                keys.add(str(g["merchant_key"]))
            if g["category"]:
                cats.add(str(g["category"]))
            if g["id"] is not None:
                txn_ids.append(int(g["id"]))
            if g["source"]:
                sources.add(str(g["source"]))
            if g["merchant"]:
                merchants.append(str(g["merchant"]))
            for fld in ("merchant", "summary", "note"):
                val = g[fld] if fld in g.keys() else None
                if val:
                    label_parts.append(str(val))
        return {
            "date": str(head["occurred_at"])[:10],
            "amount": int(head["amount"] or 0),
            "keys": keys,
            "categories": cats,
            "txn_ids": txn_ids,
            "labels": " ".join(label_parts),
            "sources": sources,
            "merchants": merchants,
        }

    for r in ordered:
        r_dt = _parse_iso_dt(r["occurred_at"])
        r_amt = int(r["amount"] or 0)
        r_msg = str(r["msg_id"]) if r["msg_id"] else ""

        if not cur_rows:
            cur_rows = [r]
            first_dt = r_dt
            first_amt = r_amt
            cur_msg_ids = {r_msg} if r_msg else set()
            continue

        same_msg = bool(r_msg and r_msg in cur_msg_ids)
        close_time = False
        if first_dt is not None and r_dt is not None:
            delta_sec = abs((r_dt - first_dt).total_seconds())
            close_time = delta_sec <= 15 * 60
        close_amt = abs(r_amt - first_amt) <= CARD_TOLERANCE

        if same_msg or (close_time and close_amt):
            cur_rows.append(r)
            if r_msg:
                cur_msg_ids.add(r_msg)
        else:
            payments.append(_flush(cur_rows))
            cur_rows = [r]
            first_dt = r_dt
            first_amt = r_amt
            cur_msg_ids = {r_msg} if r_msg else set()

    if cur_rows:
        payments.append(_flush(cur_rows))
    return payments


def _is_busy_merchant(payments: list[dict[str, Any]]) -> bool:
    """Return True if a merchant has more than BUSY_LIMIT payments in any 30-day span."""
    if len(payments) <= BUSY_LIMIT:
        return False
    dates = sorted(datetime.date.fromisoformat(p["date"]) for p in payments)
    left = 0
    for right, d_right in enumerate(dates):
        while (d_right - dates[left]).days > 30:
            left += 1
        if (right - left + 1) > BUSY_LIMIT:
            return True
    return False


def cycles(payments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group payments into cycles, merging payments < MIN_CYCLE_GAP days after cycle start."""
    if not payments:
        return []
    ordered = sorted(payments, key=lambda p: p["date"])
    out: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    start_dt: datetime.date | None = None

    def _build(grp: list[dict[str, Any]]) -> dict[str, Any]:
        d0 = grp[0]["date"]
        days = [int(p["date"][8:10]) for p in grp]
        return {
            "date": d0,
            "amount": sum(int(p["amount"]) for p in grp),
            "days": days,
            "payments": grp,
        }

    for p in ordered:
        p_dt = datetime.date.fromisoformat(p["date"])
        if not cur or start_dt is None:
            cur = [p]
            start_dt = p_dt
            continue
        if (p_dt - start_dt).days < MIN_CYCLE_GAP:
            cur.append(p)
        else:
            out.append(_build(cur))
            cur = [p]
            start_dt = p_dt

    if cur:
        out.append(_build(cur))
    return out


def _format_evidence(cyc_list: list[dict[str, Any]], category: str | None) -> str:
    """Format human-readable evidence string across cycles and category."""
    parts: list[str] = []
    for c in cyc_list[-3:]:
        amts = " + ".join(_format_rupees(int(p["amount"])) for p in c["payments"])
        d0 = datetime.date.fromisoformat(c["date"])
        mon = d0.strftime("%b")
        days = c["days"]
        d_min, d_max = min(days), max(days)
        day_str = f"{d_min}" if d_min == d_max else f"{d_min}–{d_max}"
        parts.append(f"{amts} on {day_str} {mon}")
    if category:
        parts.append(category)
    return " · ".join(parts)


def detect_patterns(
    con: sqlite3.Connection, today: datetime.date | None = None
) -> list[int]:
    """Detect recurring spending patterns and insert suggested items."""
    ref_today = _today(today)
    rows = _eligible_pattern_rows(con, ref_today)
    all_payments = collapse(rows)

    by_key: dict[str, list[dict[str, Any]]] = {}
    for p in all_payments:
        for k in p["keys"]:
            by_key.setdefault(k, []).append(p)

    busy_keys = {k for k, plist in by_key.items() if _is_busy_merchant(plist)}

    def _is_bucket_payment(p: dict[str, Any]) -> bool:
        return bool(p["categories"] & {"Rent & Home", "Money to People"}) and int(p["amount"]) >= 500000

    bucket_payments = [p for p in all_payments if _is_bucket_payment(p)]

    candidates: list[tuple[str, str, list[dict[str, Any]], bool]] = []
    if bucket_payments:
        candidates.append(("pattern:bucket:rent", "Rent", bucket_payments, True))
    for k, plist in sorted(by_key.items()):
        if k in busy_keys:
            continue
        candidates.append((f"pattern:{k}", k, plist, False))

    bucket_exists = (
        con.execute(
            "SELECT 1 FROM recurring WHERE ref='pattern:bucket:rent'"
        ).fetchone()
        is not None
    )

    created_ids: list[int] = []
    now = _now_iso()

    for dedupe_ref, label_key, plist, is_bucket in candidates:
        if not is_bucket and bucket_exists and all(_is_bucket_payment(p) for p in plist):
            continue

        exists = con.execute(
            "SELECT 1 FROM recurring WHERE ref=?",
            (dedupe_ref,),
        ).fetchone()
        if exists:
            continue

        cyc_list = cycles(plist)
        if len(cyc_list) < 2:
            continue

        c1, c2 = cyc_list[-2], cyc_list[-1]
        if c1["date"][:7] == c2["date"][:7]:
            continue

        if not _pattern_amount_similar(int(c1["amount"]), int(c2["amount"])):
            continue

        score = 2  # amount similarity
        score += 1 if is_bucket else 2

        d1_day = int(c1["date"][8:10])
        d2_day = int(c2["date"][8:10])
        if day_distance(d1_day, d2_day) <= 3:
            score += 2

        gap = (
            datetime.date.fromisoformat(c2["date"])
            - datetime.date.fromisoformat(c1["date"])
        ).days
        if 25 <= gap <= 35:
            score += 2

        has_rent_label = any(
            ("Rent & Home" in p["categories"]) or bool(_RENT_WORD_RE.search(p["labels"]))
            for p in plist
        )
        if has_rent_label:
            score += 1

        if score < 6:
            continue

        all_pairs_similar = len(cyc_list) >= 3 and all(
            _pattern_amount_similar(int(cyc_list[i]["amount"]), int(cyc_list[i + 1]["amount"]))
            for i in range(len(cyc_list) - 1)
        )
        confidence = "high" if (score >= 8 and all_pairs_similar) else "medium"

        cat_counts: dict[str, int] = {}
        for p in plist:
            for c in p["categories"]:
                cat_counts[c] = cat_counts.get(c, 0) + 1
        most_common_cat = (
            max(cat_counts.items(), key=lambda kv: (kv[1], kv[0]))[0]
            if cat_counts
            else "Other"
        )

        if has_rent_label:
            item_kind = "rent"
        elif most_common_cat == "Bills & Utilities":
            item_kind = "utility"
        elif most_common_cat == "Rent & Home":
            item_kind = "subscription"
        else:
            item_kind = "other"

        if is_bucket:
            name = "Rent"
        else:
            latest_p = max(plist, key=lambda p: p["date"])
            name = latest_p["merchants"][-1] if latest_p["merchants"] else label_key

        recent_amts = [int(c["amount"]) for c in cyc_list[-3:]]
        amount = _median_int(recent_amts)
        tol = default_tolerance(amount)

        last_cyc = cyc_list[-1]
        if is_bucket:
            due_day = min(last_cyc["days"])
            max_day = max(last_cyc["days"])
            due_window_end = max_day if max_day != due_day else None
        else:
            due_day = int(last_cyc["date"][8:10])
            due_window_end = None

        next_due_str = next_monthly(due_day, ref_today).isoformat()
        note = _format_evidence(cyc_list, most_common_cat)
        remind_days = _default_remind_days(item_kind)

        cur = con.execute(
            """INSERT INTO recurring(
                   name, kind, category, status, source, confidence, cadence, every_days,
                   due_day, due_window_end, next_due, amount, amount_tolerance, pay_method,
                   instrument, ref, started_on, ends_on, note, warning, remind_days,
                   created_at, updated_at, seen
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
            (
                name,
                item_kind,
                most_common_cat,
                "suggested",
                "pattern",
                confidence,
                "monthly",
                None,
                due_day,
                due_window_end,
                next_due_str,
                amount,
                tol,
                None,
                None,
                dedupe_ref,
                cyc_list[0]["date"],
                None,
                note,
                None,
                remind_days,
                now,
                now,
            ),
        )
        new_id = int(cur.lastrowid)

        if is_bucket:
            bucket_exists = True
            payee_keys: set[str] = set()
            for p in last_cyc["payments"]:
                if "manual" not in p["sources"]:
                    payee_keys.update(p["keys"])
        else:
            payee_keys = {label_key}

        for pk in sorted(payee_keys):
            con.execute(
                """INSERT OR IGNORE INTO recurring_payees(
                       recurring_id, merchant_key, label, active, since, until
                   ) VALUES(?,?,?,1,?,NULL)""",
                (new_id, pk, pk, cyc_list[0]["date"]),
            )

        created_ids.append(new_id)

    return created_ids


def rent_hint(
    con: sqlite3.Connection, today: datetime.date | None = None
) -> int | None:
    """Create a low-confidence Rent suggestion from a single rent-labelled payment or part."""
    ref_today = _today(today)
    # R6: an earlier payee-less rent suggestion gets its payees filled in once 2 months of evidence exist.
    for sugg in con.execute(
        """SELECT id FROM recurring r
           WHERE kind='rent' AND status='suggested'
             AND NOT EXISTS(SELECT 1 FROM recurring_payees p WHERE p.recurring_id=r.id AND p.active=1)"""
    ).fetchall():
        _attach_rent_payees(con, int(sugg["id"]), ref_today)
    existing_rent = con.execute(
        """SELECT 1 FROM recurring
           WHERE kind = 'rent'
              OR (ref LIKE 'pattern:%' AND kind = 'rent')"""
    ).fetchone()
    if existing_rent:
        return None

    dedupe_ref = "pattern:rent-hint"
    if con.execute("SELECT 1 FROM recurring WHERE ref=?", (dedupe_ref,)).fetchone():
        return None

    cutoff = (ref_today - datetime.timedelta(days=120)).isoformat()
    txn_rows = con.execute(
        """SELECT * FROM txns
           WHERE direction = 'out'
             AND status = 'ok'
             AND amount >= 500000
             AND substr(occurred_at, 1, 10) >= ?
           ORDER BY occurred_at DESC, id DESC""",
        (cutoff,),
    ).fetchall()

    seed_payment: dict[str, Any] | None = None
    for r in txn_rows:
        blob = " ".join(
            str(r[col]) for col in ("merchant", "summary", "note") if r[col]
        )
        if _RENT_WORD_RE.search(blob):
            seed_payment = {
                "date": str(r["occurred_at"])[:10],
                "amount": int(r["amount"]),
                "days": [int(str(r["occurred_at"])[8:10])],
                "payments": [{"amount": int(r["amount"]), "date": str(r["occurred_at"])[:10]}],
            }
            break

    if seed_payment is None:
        part_rows = con.execute(
            """SELECT p.amount, p.label, e.occurred_at
               FROM parts p
               JOIN expenses e ON e.id = p.expense_id
               WHERE p.amount >= 500000
                 AND substr(e.occurred_at, 1, 10) >= ?
               ORDER BY e.occurred_at DESC, p.id DESC""",
            (cutoff,),
        ).fetchall()
        for pr in part_rows:
            if _RENT_WORD_RE.search(str(pr["label"] or "")):
                occ = str(pr["occurred_at"])[:10]
                seed_payment = {
                    "date": occ,
                    "amount": int(pr["amount"]),
                    "days": [int(occ[8:10])],
                    "payments": [{"amount": int(pr["amount"]), "date": occ}],
                }
                break

    if seed_payment is None:
        return None

    # Gather supporting bucket payments on days 1..5 in the last 2 calendar months
    two_months_ago = add_months(ref_today.replace(day=1), -1).isoformat()
    supp_rows = con.execute(
        """SELECT * FROM txns
           WHERE direction = 'out'
             AND status = 'ok'
             AND amount >= 500000
             AND category IN ('Rent & Home', 'Money to People')
             AND substr(occurred_at, 1, 10) >= ?
           ORDER BY occurred_at ASC, id ASC""",
        (two_months_ago,),
    ).fetchall()
    supp_payments = [
        p
        for p in collapse(supp_rows)
        if 1 <= int(p["date"][8:10]) <= 5
        and p["date"] != seed_payment["date"]
    ]
    all_ev_payments = supp_payments + [
        {"date": seed_payment["date"], "amount": seed_payment["amount"]}
    ]
    ev_cycles = cycles(all_ev_payments)
    note = _format_evidence(ev_cycles, "Rent & Home")

    now = _now_iso()
    amount = int(seed_payment["amount"])
    next_due_str = next_monthly(1, ref_today).isoformat()

    cur = con.execute(
        """INSERT INTO recurring(
               name, kind, category, status, source, confidence, cadence, every_days,
               due_day, due_window_end, next_due, amount, amount_tolerance, pay_method,
               instrument, ref, started_on, ends_on, note, warning, remind_days,
               created_at, updated_at, seen
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
        (
            "Rent",
            "rent",
            "Rent & Home",
            "suggested",
            "pattern",
            "low",
            "monthly",
            None,
            1,
            5,
            next_due_str,
            amount,
            default_tolerance(amount),
            None,
            None,
            dedupe_ref,
            seed_payment["date"],
            None,
            note,
            None,
            5,
            now,
            now,
        ),
    )
    item_id = int(cur.lastrowid)
    _attach_rent_payees(con, item_id, ref_today)
    return item_id


_TELECOM_RE = re.compile(r"\b(reliance jio|jio|bharti airtel|airtel|vodafone idea|vi prepaid)\b", re.IGNORECASE)


def detect_prepaid(con: sqlite3.Connection, today: datetime.date | None = None) -> list[int]:
    """Suggest prepaid phone plans from one UPI recharge at a known plan price (R7).

    The pattern detector needs 2+ cycles, but an 84-day plan shows up only every ~3 months.
    One outflow to Jio/Airtel/Vi in the last 400 days at a price in rules.PREPAID_PLANS is
    enough: the item uses cadence 'days' with the plan's validity. Data add-ons are ignored.
    """
    ref_today = _today(today)
    cutoff = (ref_today - datetime.timedelta(days=400)).isoformat()
    rows = con.execute(
        """SELECT * FROM txns
           WHERE direction='out' AND status='ok' AND substr(occurred_at, 1, 10) >= ?
           ORDER BY occurred_at DESC, id DESC""",
        (cutoff,),
    ).fetchall()
    created: list[int] = []
    seen_brands: set[str] = set()
    now = _now_iso()
    for r in rows:
        m = _TELECOM_RE.search(f"{r['merchant_key'] or ''} {r['merchant'] or ''}".replace("out:", " "))
        if not m:
            continue
        brand = rules.brand_of(m.group(1)) or ("vi" if "vi" in m.group(1).lower() else None)
        if not brand or brand in seen_brands:
            continue
        days = rules.PREPAID_PLANS.get(brand, {}).get(int(r["amount"] or 0))
        if not days:
            continue
        seen_brands.add(brand)
        ref = f"prepaid:{brand}"
        if con.execute("SELECT 1 FROM recurring WHERE ref=?", (ref,)).fetchone():
            continue
        if any(_item_brand(con, it) == brand for it in con.execute(
            "SELECT * FROM recurring WHERE COALESCE(status,'') != 'dismissed'"
        ).fetchall()):
            continue
        paid_on = str(r["occurred_at"])[:10]
        paid_dt = _parse_iso_date(paid_on) or ref_today
        nxt = paid_dt + datetime.timedelta(days=days)
        amount = int(r["amount"])
        name = "Vi prepaid" if brand == "vi" else f"{brand.title()} prepaid"
        cur = con.execute(
            """INSERT INTO recurring(
                   name, kind, category, status, source, confidence, cadence, every_days,
                   due_day, due_window_end, next_due, amount, amount_tolerance, pay_method,
                   instrument, ref, started_on, ends_on, note, warning, remind_days,
                   created_at, updated_at, seen
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
            (
                name, "utility", KIND_CATEGORY["utility"], "suggested", "pattern", "medium", "days", days,
                None, None, nxt.isoformat(), amount, default_tolerance(amount), "upi", None, ref, paid_on,
                None, f"{_format_rupees(amount)} plan on {paid_on}, valid {days} days", None, 3, now, now,
            ),
        )
        item_id = int(cur.lastrowid)
        con.execute(
            """INSERT OR IGNORE INTO recurring_payees(recurring_id, merchant_key, label, active, since, until)
               VALUES(?,?,?,1,NULL,NULL)""",
            (item_id, r["merchant_key"], r["merchant"]),
        )
        created.append(item_id)
    return created


def _attach_rent_payees(con: sqlite3.Connection, item_id: int, ref_today: datetime.date) -> list[str]:
    """Attach people paid ≥ ₹5,000 in the 1st–5th window in 2+ different months as rent payees (R6)."""
    cutoff = (ref_today - datetime.timedelta(days=120)).isoformat()
    rows = con.execute(
        """SELECT merchant_key, merchant, occurred_at FROM txns
           WHERE direction='out' AND status='ok' AND amount >= 500000
             AND category IN ('Rent & Home', 'Money to People')
             AND merchant_key IS NOT NULL AND merchant_key != ''
             AND substr(occurred_at, 1, 10) >= ?""",
        (cutoff,),
    ).fetchall()
    months: dict[str, set[str]] = {}
    labels: dict[str, str] = {}
    self_list = _self_names(con)
    for r in rows:
        day = int(str(r["occurred_at"])[8:10])
        if not 1 <= day <= 5:
            continue
        mkey = str(r["merchant_key"])
        if any(sn in f"{mkey} {r['merchant'] or ''}".lower() for sn in self_list):
            continue
        months.setdefault(mkey, set()).add(str(r["occurred_at"])[:7])
        labels.setdefault(mkey, str(r["merchant"] or mkey))
    attached = sorted(k for k, m in months.items() if len(m) >= 2)
    for mkey in attached:
        con.execute(
            """INSERT OR IGNORE INTO recurring_payees(
                   recurring_id, merchant_key, label, active, since, until
               ) VALUES(?,?,?,1,NULL,NULL)""",
            (item_id, mkey, labels[mkey]),
        )
    return attached


# ---------------------------------------------------------------------------
# C. Cycle engine
# ---------------------------------------------------------------------------


def _has_email_cycle_near(
    con: sqlite3.Connection, item_id: int, target: datetime.date
) -> bool:
    """Return True if an email-anchored cycle exists within ±10 days of target."""
    lo = (target - datetime.timedelta(days=10)).isoformat()
    hi = (target + datetime.timedelta(days=10)).isoformat()
    row = con.execute(
        """SELECT 1 FROM recurring_cycles
           WHERE recurring_id = ?
             AND source_msg IS NOT NULL
             AND due_on BETWEEN ? AND ?""",
        (item_id, lo, hi),
    ).fetchone()
    return row is not None


YEARLY_REMIND_DAYS = 15  # renewal reminder lead for yearly plans (R5)


def _yearly_anchor(con: sqlite3.Connection, item_id: int) -> datetime.date | None:
    """Latest renewal date stated by an email (non-estimated email-anchored cycle) for a yearly item."""
    row = con.execute(
        """SELECT due_on FROM recurring_cycles
           WHERE recurring_id=? AND source_msg IS NOT NULL AND COALESCE(estimated, 0)=0
           ORDER BY due_on DESC LIMIT 1""",
        (item_id,),
    ).fetchone()
    return _parse_iso_date(row["due_on"]) if row else None


def _sync_yearly_fields(
    con: sqlite3.Connection, item: sqlite3.Row, next_due: str | None
) -> None:
    """Keep due_day / ends_on in step with the one renewal date (R5) so the three fields can't disagree."""
    nd = _parse_iso_date(next_due)
    if nd is None:
        return
    updates: dict[str, Any] = {}
    if item["due_day"] != nd.day:
        updates["due_day"] = nd.day
    if item["ends_on"] is not None and item["ends_on"] != nd.isoformat():
        updates["ends_on"] = nd.isoformat()
    if updates:
        set_clause = ", ".join(f"{k}=?" for k in updates)
        con.execute(f"UPDATE recurring SET {set_clause} WHERE id=?", [*updates.values(), item["id"]])


def _ensure_computed_cycles(
    con: sqlite3.Connection, item: sqlite3.Row, ref_today: datetime.date
) -> None:
    """Materialize computed cycles up through the current/upcoming cycle for an active item."""
    item_id = int(item["id"])
    kind = item["kind"] or "subscription"
    cadence = item["cadence"] or "monthly"

    if kind == "card_bill":
        latest = con.execute(
            "SELECT * FROM recurring_cycles WHERE recurring_id=? ORDER BY due_on DESC LIMIT 1",
            (item_id,),
        ).fetchone()
        if (
            latest
            and latest["status"] in {"paid", "partial"}
            and latest["due_on"] < ref_today.isoformat()
        ):
            due_dt = datetime.date.fromisoformat(latest["due_on"])
            est_due = add_months(due_dt, 1, day=item["due_day"] or due_dt.day).isoformat()
            con.execute(
                """INSERT OR IGNORE INTO recurring_cycles(
                       recurring_id, due_on, amount, min_due, status, estimated
                   ) VALUES(?,?,NULL,NULL,'upcoming',1)""",
                (item_id, est_due),
            )
        return

    if cadence == "monthly":
        due_day = item["due_day"]
        if due_day is None:
            return
        due_day = int(due_day)
        win_end = int(item["due_window_end"]) if item["due_window_end"] is not None else None

        if item["source"] == "email" and item["started_on"]:
            st_dt = _parse_iso_date(item["started_on"])
            anchor = min(st_dt + datetime.timedelta(days=20), ref_today) if st_dt else ref_today
        else:
            cr_dt = _parse_iso_date(item["created_at"]) or ref_today
            anchor = cr_dt - datetime.timedelta(days=10)

        cur_due = next_monthly(due_day, anchor)
        if not (item["source"] == "email" and item["started_on"]):
            # A cycle whose pay window had already closed before the item existed can't be "overdue" on it.
            cr_dt = _parse_iso_date(item["created_at"]) or ref_today
            while _window_end_date(cur_due, win_end) < cr_dt:
                cur_due = add_months(cur_due, 1, day=due_day)
        while True:
            if not _has_email_cycle_near(con, item_id, cur_due):
                con.execute(
                    """INSERT OR IGNORE INTO recurring_cycles(
                           recurring_id, due_on, amount, status, estimated
                       ) VALUES(?,?,?,'upcoming',0)""",
                    (item_id, cur_due.isoformat(), item["amount"]),
                )
            end_dt = _window_end_date(cur_due, win_end)
            if end_dt >= ref_today:
                break
            cur_due = add_months(cur_due, 1, day=due_day)
        return

    if cadence == "yearly":
        # R5: one source of truth. An email-stated renewal date (annexure, plan validity) anchors the
        # schedule; the started_on anniversary is only the fallback when no email states a date.
        anchor = _yearly_anchor(con, item_id)
        if anchor is not None:
            k = 1
            yr_due = anchor
            while yr_due < ref_today:
                yr_due = clamp_day(anchor.year + k, anchor.month, anchor.day)
                con.execute(
                    """INSERT OR IGNORE INTO recurring_cycles(
                           recurring_id, due_on, amount, status, estimated
                       ) VALUES(?,?,?,'upcoming',0)""",
                    (item_id, yr_due.isoformat(), item["amount"]),
                )
                k += 1
            return
        st_dt = _parse_iso_date(item["started_on"])
        if st_dt is None:
            return
        k = 1
        while True:
            yr_due = clamp_day(st_dt.year + k, st_dt.month, st_dt.day)
            if not _has_email_cycle_near(con, item_id, yr_due):
                con.execute(
                    """INSERT OR IGNORE INTO recurring_cycles(
                           recurring_id, due_on, amount, status, estimated
                       ) VALUES(?,?,?,'upcoming',0)""",
                    (item_id, yr_due.isoformat(), item["amount"]),
                )
            if yr_due >= ref_today:
                break
            k += 1
        return

    if cadence == "days" and item["every_days"]:
        step = int(item["every_days"])
        if step <= 0:
            return
        last_paid = con.execute(
            """SELECT paid_on FROM recurring_cycles
               WHERE recurring_id=? AND status='paid' AND paid_on IS NOT NULL
               ORDER BY paid_on DESC LIMIT 1""",
            (item_id,),
        ).fetchone()
        base_str = (last_paid["paid_on"] if last_paid else None) or item["started_on"]
        base_dt = _parse_iso_date(base_str)
        if base_dt is None:
            return
        nxt = base_dt + datetime.timedelta(days=step)
        if not _has_email_cycle_near(con, item_id, nxt):
            con.execute(
                """INSERT OR IGNORE INTO recurring_cycles(
                       recurring_id, due_on, amount, status, estimated
                   ) VALUES(?,?,?,'upcoming',0)""",
                (item_id, nxt.isoformat(), item["amount"]),
            )


def _resolve_kept_txn(
    con: sqlite3.Connection, row: sqlite3.Row, used_txn_ids: set[int]
) -> sqlite3.Row | None:
    """Resolve an 'ok' row directly or follow 'duplicate' -> linked_to -> 'ok'."""
    status = row["status"] or ""
    if status == "ok":
        kept = row
    elif status == "duplicate" and row["linked_to"] is not None:
        kept = con.execute(
            "SELECT * FROM txns WHERE id=? AND status='ok'",
            (row["linked_to"],),
        ).fetchone()
    else:
        return None
    if kept is None or int(kept["id"]) in used_txn_ids:
        return None
    return kept


def _match_cycle(
    con: sqlite3.Connection,
    item: sqlite3.Row,
    cyc: sqlite3.Row,
    used_txn_ids: set[int],
) -> None:
    """Match an open cycle against eligible outflow transactions."""
    if cyc["status"] in {"paid", "partial", "skipped"}:
        return

    item_id = int(item["id"])
    kind = item["kind"] or "subscription"
    due_dt = datetime.date.fromisoformat(cyc["due_on"])
    win_end_prop = int(item["due_window_end"]) if item["due_window_end"] is not None else None
    end_dt = _window_end_date(due_dt, win_end_prop)

    if kind == "card_bill":
        opened_dt = _parse_iso_date(cyc["opened_on"]) or (due_dt - datetime.timedelta(days=25))
        lo = opened_dt.isoformat()
        hi = (due_dt + datetime.timedelta(days=LATE_DAYS)).isoformat()
    else:
        lo = (due_dt - datetime.timedelta(days=EARLY_DAYS)).isoformat()
        hi = (end_dt + datetime.timedelta(days=LATE_DAYS)).isoformat()

    raw_txns = con.execute(
        """SELECT * FROM txns
           WHERE direction = 'out'
             AND status IN ('ok', 'duplicate')
             AND (recurring_id IS NULL OR recurring_id = ?)
             AND substr(occurred_at, 1, 10) BETWEEN ? AND ?
           ORDER BY occurred_at ASC, id ASC""",
        (item_id, lo, hi),
    ).fetchall()

    if kind == "card_bill":
        bill_amt = cyc["amount"]
        if bill_amt is None:
            return
        bill_amt = int(bill_amt)
        min_due = int(cyc["min_due"]) if cyc["min_due"] is not None else None
        item_bank, item_last4 = _item_card_ident(item)
        same_bank_cards = 0
        if item_bank:
            for cr in con.execute(
                "SELECT instrument, name FROM recurring WHERE kind='card_bill' AND status='active'"
            ).fetchall():
                b_other, _ = rules.card_ident(f"{cr['instrument'] or ''} {cr['name'] or ''}")
                if b_other == item_bank:
                    same_bank_cards += 1

        chosen_kept: sqlite3.Row | None = None
        chosen_status: str | None = None
        for r in raw_txns:
            mkey = r["merchant_key"] or ""
            method = r["method"] or ""
            if not (rules.is_card_payment_key(mkey) or method == "Card bill"):
                continue
            t_bank, t_last4 = rules.card_ident(
                f"{r['instrument'] or ''} {r['merchant'] or ''}"
            )
            ident_ok = False
            if t_last4 and item_last4:
                ident_ok = t_last4 == item_last4
            elif t_last4 is None and t_bank and item_bank:
                ident_ok = (t_bank == item_bank) and (same_bank_cards == 1)
            elif t_last4 is None and t_bank is None:
                ident_ok = True
            if not ident_ok:
                continue

            kept = _resolve_kept_txn(con, r, used_txn_ids)
            if kept is None:
                continue
            amt = int(kept["amount"] or 0)
            if abs(amt - bill_amt) <= CARD_TOLERANCE:
                chosen_kept = kept
                chosen_status = "paid"
                break
            if min_due is not None and min_due <= amt < bill_amt and chosen_kept is None:
                chosen_kept = kept
                chosen_status = "partial"

        if chosen_kept is not None and chosen_status is not None:
            kept_id = int(chosen_kept["id"])
            used_txn_ids.add(kept_id)
            con.execute(
                """UPDATE recurring_cycles
                   SET status=?, paid_txn=?, paid_on=?, paid_amount=?
                   WHERE id=?""",
                (
                    chosen_status,
                    kept_id,
                    str(chosen_kept["occurred_at"])[:10],
                    int(chosen_kept["amount"] or 0),
                    cyc["id"],
                ),
            )
            con.execute(
                "UPDATE txns SET recurring_id=? WHERE id=? AND recurring_id IS NULL",
                (item_id, kept_id),
            )
        return

    # Non-card matching
    payees = con.execute(
        "SELECT * FROM recurring_payees WHERE recurring_id=?",
        (item_id,),
    ).fetchall()
    if not payees:
        return

    expected = cyc["amount"] if cyc["amount"] is not None else item["amount"]
    tol = (
        int(item["amount_tolerance"])
        if item["amount_tolerance"] is not None
        else default_tolerance(int(expected) if expected is not None else None)
    )

    matched_kept: list[sqlite3.Row] = []
    seen_kept_ids: set[int] = set()
    for r in raw_txns:
        t_date = str(r["occurred_at"])[:10]
        mkey = r["merchant_key"] or ""
        payee_ok = False
        for p in payees:
            if not _key_matches(mkey, p["merchant_key"]):
                continue
            since = p["since"]
            until = p["until"]
            if since and t_date < since:
                continue
            if until and t_date > until:
                continue
            if not until and not p["active"]:
                continue
            payee_ok = True
            break
        if not payee_ok:
            continue

        kept = _resolve_kept_txn(con, r, used_txn_ids)
        if kept is None or int(kept["id"]) in seen_kept_ids:
            continue
        seen_kept_ids.add(int(kept["id"]))
        matched_kept.append(kept)

    if not matched_kept:
        return

    chosen_kept = None
    for kept in matched_kept:
        if _amount_within(int(kept["amount"] or 0), expected, tol):
            chosen_kept = kept
            break

    if chosen_kept is None and (kind == "rent" or win_end_prop is not None) and expected is not None:
        collapsed_pays = collapse(matched_kept)
        total_amt = sum(int(p["amount"]) for p in collapsed_pays)
        if _amount_within(total_amt, expected, tol):
            chosen_kept = matched_kept[0]

    if chosen_kept is not None:
        kept_id = int(chosen_kept["id"])
        used_txn_ids.add(kept_id)
        con.execute(
            """UPDATE recurring_cycles
               SET status='paid', paid_txn=?, paid_on=?, paid_amount=?
               WHERE id=?""",
            (
                kept_id,
                str(chosen_kept["occurred_at"])[:10],
                int(chosen_kept["amount"] or 0),
                cyc["id"],
            ),
        )
        con.execute(
            "UPDATE txns SET recurring_id=? WHERE id=? AND recurring_id IS NULL",
            (item_id, kept_id),
        )


_LIMIT_IN_DETAIL_RE = re.compile(r"\blimit ₹([0-9][0-9,]*(?:\.[0-9]{1,2})?)")


def _card_limit(con: sqlite3.Connection, item_id: int) -> int | None:
    """Latest credit limit a statement for this card stated (kept in the signal detail)."""
    for r in con.execute(
        """SELECT detail FROM recurring_signals
           WHERE recurring_id=? AND kind='statement' ORDER BY at DESC""",
        (item_id,),
    ).fetchall():
        m = _LIMIT_IN_DETAIL_RE.search(r["detail"] or "")
        if m:
            return int(round(float(m.group(1).replace(",", "")) * 100))
    return None


def reissue_suggestions(con: sqlite3.Connection) -> list[dict[str, Any]]:
    """Suggest linking a reissued card (R9): never merges, the owner confirms with the merge action.

    A pair qualifies when both are active card bills of the same bank, the new card's first
    statement due date comes 20-45 days after the old card's last one (the old card got no
    statement since), and the credit limits match when both statements state one.
    """
    cards = con.execute(
        "SELECT * FROM recurring WHERE kind='card_bill' AND status='active' ORDER BY id"
    ).fetchall()
    spans: dict[int, tuple[datetime.date, datetime.date]] = {}
    for c in cards:
        r = con.execute(
            """SELECT MIN(due_on) AS first, MAX(due_on) AS last FROM recurring_cycles
               WHERE recurring_id=? AND source_msg IS NOT NULL AND COALESCE(estimated, 0)=0""",
            (c["id"],),
        ).fetchone()
        first, last = _parse_iso_date(r["first"]), _parse_iso_date(r["last"])
        if first and last:
            spans[int(c["id"])] = (first, last)
    out: list[dict[str, Any]] = []
    for old in cards:
        for new in cards:
            o_id, n_id = int(old["id"]), int(new["id"])
            if o_id == n_id or o_id not in spans or n_id not in spans:
                continue
            bank = _card_item_bank(con, old)
            if not bank or bank != _card_item_bank(con, new):
                continue
            gap = (spans[n_id][0] - spans[o_id][1]).days
            if not 20 <= gap <= 45:
                continue
            o_lim, n_lim = _card_limit(con, o_id), _card_limit(con, n_id)
            if o_lim is not None and n_lim is not None and o_lim != n_lim:
                continue
            same_limit = o_lim is not None and o_lim == n_lim
            out.append(
                {
                    "old_id": o_id,
                    "new_id": n_id,
                    "old_name": old["name"],
                    "new_name": new["name"],
                    "same_limit": same_limit,
                    "reason": (
                        f"{new['name']}'s first statement came {gap} days after {old['name']}'s last"
                        + (", same credit limit" if same_limit else "")
                    ),
                }
            )
    return out


def candidate_txns(
    con: sqlite3.Connection,
    item: sqlite3.Row,
    due_on: str,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Return up to `limit` outflows that could be this cycle's payment (R2 "Did you pay?").

    Non-card items: payee key (or brand alias) match, amount within ±10% when known, date within
    ±CANDIDATE_DAYS of the due date. Card bills: card-payment rails for the same card or bank.
    Txns already matched to another cycle or linked to another item are left out. Best first:
    closest amount, then closest date.
    """
    due_dt = _parse_iso_date(due_on)
    if due_dt is None:
        return []
    item_id = int(item["id"])
    lo = (due_dt - datetime.timedelta(days=CANDIDATE_DAYS)).isoformat()
    hi = (due_dt + datetime.timedelta(days=CANDIDATE_DAYS)).isoformat()
    cyc = con.execute(
        "SELECT amount FROM recurring_cycles WHERE recurring_id=? AND due_on=?",
        (item_id, due_on),
    ).fetchone()
    expected = cyc["amount"] if (cyc and cyc["amount"] is not None) else item["amount"]
    used = {
        int(r["paid_txn"])
        for r in con.execute(
            "SELECT paid_txn FROM recurring_cycles WHERE paid_txn IS NOT NULL"
        ).fetchall()
    }
    rows = con.execute(
        """SELECT * FROM txns
           WHERE direction='out' AND status='ok'
             AND (recurring_id IS NULL OR recurring_id = ?)
             AND substr(occurred_at, 1, 10) BETWEEN ? AND ?
           ORDER BY occurred_at ASC, id ASC""",
        (item_id, lo, hi),
    ).fetchall()
    is_card = (item["kind"] or "") == "card_bill"
    payee_keys = [
        p["merchant_key"]
        for p in con.execute(
            "SELECT merchant_key FROM recurring_payees WHERE recurring_id=?", (item_id,)
        ).fetchall()
    ]
    brand = None if is_card else _item_brand(con, item)
    item_bank, item_last4 = _item_card_ident(item) if is_card else (None, None)
    out: list[tuple[int, int, dict[str, Any]]] = []
    for r in rows:
        if int(r["id"]) in used:
            continue
        mkey = r["merchant_key"] or ""
        if is_card:
            if not (rules.is_card_payment_key(mkey) or (r["method"] or "") == "Card bill"):
                continue
            t_bank, t_last4 = rules.card_ident(f"{r['instrument'] or ''} {r['merchant'] or ''}")
            if t_last4 and item_last4 and t_last4 != item_last4:
                continue
            if t_last4 is None and t_bank and item_bank and t_bank != item_bank:
                continue
        else:
            payee_ok = any(_key_matches(mkey, pk) for pk in payee_keys)
            if not payee_ok and brand:
                payee_ok = (rules.brand_of(mkey) or rules.brand_of(r["merchant"] or "")) == brand
            if not payee_ok:
                continue
        amt = int(r["amount"] or 0)
        if expected is not None and not is_card and abs(amt - int(expected)) > max(int(expected) // 10, 100):
            continue
        t_date = str(r["occurred_at"])[:10]
        t_dt = _parse_iso_date(t_date) or due_dt
        amt_gap = abs(amt - int(expected)) if expected is not None else 0
        out.append(
            (
                amt_gap,
                abs((t_dt - due_dt).days),
                {
                    "id": int(r["id"]),
                    "date": t_date,
                    "occurred_at": r["occurred_at"],
                    "merchant": r["merchant"],
                    "amount": amt,
                },
            )
        )
    out.sort(key=lambda t: (t[0], t[1], t[2]["id"]))
    return [t[2] for t in out[:limit]]


def manual_paid_on(
    con: sqlite3.Connection, item: sqlite3.Row, cyc: sqlite3.Row
) -> tuple[str, str]:
    """Pick the paid date for a manual "mark paid" with no txn (R2): never the click date.

    Order: the cycle's already-matched txn date, else the best candidate txn's date, else the
    cycle's due date. Returns (paid_on, source) with source in {"txn", "candidate", "due"}.
    """
    if cyc["paid_txn"] is not None:
        t = con.execute("SELECT occurred_at FROM txns WHERE id=?", (cyc["paid_txn"],)).fetchone()
        if t and t["occurred_at"]:
            return str(t["occurred_at"])[:10], "txn"
    cands = candidate_txns(con, item, cyc["due_on"], limit=1)
    if cands:
        return cands[0]["date"], "candidate"
    return str(cyc["due_on"]), "due"


def mark_too_early(due_on: str, today: datetime.date) -> int | None:
    """Return days until due when a manual mark is beyond the due window (more than MARK_EARLY_DAYS ahead)."""
    due_dt = _parse_iso_date(due_on)
    if due_dt is None:
        return None
    days = (due_dt - today).days
    return days if days > MARK_EARLY_DAYS else None


def refresh_item(
    con: sqlite3.Connection, item_id: int, today: datetime.date | None = None
) -> None:
    """Recompute cycles, payment matches, statuses, and next_due for one item."""
    ref_today = _today(today)
    item = con.execute("SELECT * FROM recurring WHERE id=?", (item_id,)).fetchone()
    if not item:
        return

    status = item["status"] or "suggested"
    if status != "active":
        if status in {"suggested", "paused"} and item["due_day"] is not None:
            nxt = next_monthly(int(item["due_day"]), ref_today).isoformat()
            con.execute(
                "UPDATE recurring SET next_due=? WHERE id=?",
                (nxt, item_id),
            )
        return

    is_yearly = (item["cadence"] or "") == "yearly"
    # Yearly plans: ends_on is the renewal date (R5); a missed renewal shows overdue instead of vanishing.
    if item["ends_on"] and item["ends_on"] < ref_today.isoformat() and not is_yearly:
        con.execute(
            "UPDATE recurring SET status='ended', updated_at=? WHERE id=?",
            (_now_iso(), item_id),
        )
        return

    _ensure_computed_cycles(con, item, ref_today)

    used_rows = con.execute(
        "SELECT paid_txn FROM recurring_cycles WHERE paid_txn IS NOT NULL"
    ).fetchall()
    used_txn_ids = {int(r["paid_txn"]) for r in used_rows}

    open_cycles = con.execute(
        """SELECT * FROM recurring_cycles
           WHERE recurring_id=?
             AND COALESCE(status, '') NOT IN ('paid', 'partial', 'skipped')
           ORDER BY due_on ASC""",
        (item_id,),
    ).fetchall()
    for cyc in open_cycles:
        _match_cycle(con, item, cyc, used_txn_ids)

    win_end_prop = int(item["due_window_end"]) if item["due_window_end"] is not None else None
    remind_days = int(item["remind_days"]) if item["remind_days"] is not None else _default_remind_days(item["kind"])
    if is_yearly:
        remind_days = max(remind_days, YEARLY_REMIND_DAYS)
    grace = AUTO_DEBIT_GRACE if (item["pay_method"] or "") == "auto-debit" else 0

    all_cycles = con.execute(
        "SELECT * FROM recurring_cycles WHERE recurring_id=? ORDER BY due_on ASC",
        (item_id,),
    ).fetchall()

    for cyc in all_cycles:
        if cyc["status"] in {"paid", "partial", "skipped"}:
            continue
        due_dt = datetime.date.fromisoformat(cyc["due_on"])
        end_dt = _window_end_date(due_dt, win_end_prop)
        if ref_today > end_dt + datetime.timedelta(days=grace):
            new_st = "overdue"
        elif (due_dt - ref_today).days <= remind_days:
            new_st = "due_soon"
        else:
            new_st = "upcoming"
        if new_st != cyc["status"]:
            con.execute(
                "UPDATE recurring_cycles SET status=? WHERE id=?",
                (new_st, cyc["id"]),
            )

    all_cycles = con.execute(
        "SELECT * FROM recurring_cycles WHERE recurring_id=? ORDER BY due_on ASC",
        (item_id,),
    ).fetchall()

    overdue_cycles = [c for c in all_cycles if c["status"] == "overdue"]
    active_upcoming = [
        c
        for c in all_cycles
        if _window_end_date(datetime.date.fromisoformat(c["due_on"]), win_end_prop) >= ref_today
    ]
    if overdue_cycles:
        current = overdue_cycles[0]
    elif active_upcoming:
        current = active_upcoming[0]
    elif all_cycles:
        current = all_cycles[-1]
    else:
        current = None

    next_due_val: str | None = current["due_on"] if current else None
    if next_due_val is None:
        cadence = item["cadence"] or "monthly"
        if cadence == "monthly" and item["due_day"] is not None:
            next_due_val = next_monthly(int(item["due_day"]), ref_today).isoformat()
        elif cadence == "yearly":
            st_dt = _parse_iso_date(item["started_on"])
            if st_dt is not None:
                anniv = clamp_day(ref_today.year, st_dt.month, st_dt.day)
                if anniv < ref_today:
                    anniv = clamp_day(ref_today.year + 1, st_dt.month, st_dt.day)
                next_due_val = anniv.isoformat()

    con.execute(
        "UPDATE recurring SET next_due=? WHERE id=?",
        (next_due_val, item_id),
    )
    if is_yearly:
        _sync_yearly_fields(con, item, next_due_val)

    if (item["source"] or "") == "pattern":
        past_cycles = [
            c
            for c in all_cycles
            if _window_end_date(datetime.date.fromisoformat(c["due_on"]), win_end_prop) < ref_today
        ]
        if (
            len(past_cycles) >= 2
            and past_cycles[-1]["status"] == "overdue"
            and past_cycles[-2]["status"] == "overdue"
        ):
            con.execute(
                "UPDATE recurring SET warning=? WHERE id=?",
                ("Still paying this?", item_id),
            )


def refresh(
    con: sqlite3.Connection,
    today: datetime.date | None = None,
    notify: bool = True,
    run: Callable[..., Any] | None = None,
) -> dict[str, int]:
    """Run pattern detection, rent hint, cycle refresh for all items, and optional notifications."""
    ref_today = _today(today)
    created_patterns = detect_patterns(con, today=ref_today)
    hint_id = rent_hint(con, today=ref_today)
    prepaid_ids = detect_prepaid(con, today=ref_today)
    suggested_count = len(created_patterns) + (1 if hint_id is not None else 0) + len(prepaid_ids)

    item_rows = con.execute("SELECT id FROM recurring ORDER BY id ASC").fetchall()
    for r in item_rows:
        refresh_item(con, int(r["id"]), today=ref_today)

    notified_count = 0
    if notify:
        notified_count = _send_notifications(con, today=ref_today, run=run)

    return {
        "suggested": suggested_count,
        "items": len(item_rows),
        "notified": notified_count,
    }


def safe_refresh(
    log: Callable[[str], Any] = print,
    today: datetime.date | None = None,
    notify: bool = True,
) -> dict[str, int] | None:
    """Open a DB transaction and run refresh, catching and logging any exception."""
    try:
        with db.tx() as con:
            return refresh(con, today=today, notify=notify)
    except Exception as exc:
        log(f"recurring.refresh failed: {type(exc).__name__}: {exc}")
        return None


# ---------------------------------------------------------------------------
# Reading & Summary
# ---------------------------------------------------------------------------


CARD_HISTORY_CYCLES = 12   # how many past statements teach a card's usual statement day and statement→due gap


def card_timeline(
    con: sqlite3.Connection,
    item_id: int,
    current_cycle: dict[str, Any] | None,
    ref_today: datetime.date,
) -> dict[str, Any] | None:
    """Statement → due → paid timeline for a card bill's current cycle.

    The card's habits are learned from its past cycles that carry a statement date (opened_on): the usual
    statement day of the month and the usual gap from statement to due date. Before this cycle's statement has
    arrived (no opened_on, no amount) the phase is "statement" and statement_on is the expected date
    (due_on − usual gap). Once the statement is in, the phase is "due"; once paid (or part-paid) it is "paid".
    progress runs 0 → 0.5 across the month before the statement, 0.5 → 1 from statement to due, and is 1 when paid.
    """
    if not current_cycle or not current_cycle.get("due_on"):
        return None
    due_dt = _parse_iso_date(current_cycle["due_on"])
    if due_dt is None:
        return None
    hist = con.execute(
        """SELECT opened_on, due_on FROM recurring_cycles
           WHERE recurring_id=? AND opened_on IS NOT NULL AND due_on IS NOT NULL
           ORDER BY due_on DESC LIMIT ?""",
        (item_id, CARD_HISTORY_CYCLES),
    ).fetchall()
    gaps: list[int] = []
    stmt_days: list[int] = []
    for r in hist:
        o, d = _parse_iso_date(r["opened_on"]), _parse_iso_date(r["due_on"])
        if o is None or d is None:
            continue
        gap = (d - o).days
        if 5 <= gap <= 45:
            gaps.append(gap)
            stmt_days.append(o.day)
    gap_days = _median_int(gaps)
    due_days = [
        _parse_iso_date(r["due_on"]).day  # type: ignore[union-attr]
        for r in hist
        if _parse_iso_date(r["due_on"]) is not None
    ]

    status = current_cycle.get("status") or "upcoming"
    opened = _parse_iso_date(current_cycle.get("opened_on"))
    has_statement = opened is not None or (
        current_cycle.get("amount") is not None and not current_cycle.get("estimated")
    )
    if opened is None and has_statement and gap_days is not None:
        opened = due_dt - datetime.timedelta(days=gap_days)   # amount known, statement date not: assume the usual gap
    expected_stmt = due_dt - datetime.timedelta(days=gap_days) if gap_days is not None else None
    stmt_dt = opened if has_statement else expected_stmt

    def _clamp(x: float) -> float:
        return max(0.0, min(1.0, x))

    if status in {"paid", "partial"}:
        phase = "paid"
        progress = 1.0
    elif not has_statement:
        phase = "statement"
        if stmt_dt is None:
            progress = 0.0
        else:
            progress = 0.5 * _clamp(1 - (stmt_dt - ref_today).days / 30)
    else:
        phase = "due"
        span = (due_dt - stmt_dt).days if stmt_dt else 0
        progress = 0.5 + 0.5 * (_clamp((ref_today - stmt_dt).days / span) if span > 0 else 1.0)

    prev = con.execute(
        """SELECT due_on, paid_on, paid_amount, amount FROM recurring_cycles
           WHERE recurring_id=? AND status IN ('paid','partial') AND due_on < ?
           ORDER BY due_on DESC LIMIT 1""",
        (item_id, current_cycle["due_on"]),
    ).fetchone()

    return {
        "phase": phase,
        "statement_on": stmt_dt.isoformat() if stmt_dt else None,
        "statement_expected": not has_statement,
        "statement_late": (not has_statement) and stmt_dt is not None and stmt_dt < ref_today,
        "statement_day": _median_int(stmt_days),
        "due_on": due_dt.isoformat(),
        "due_day": _median_int(due_days),
        "gap_days": gap_days,
        "paid_on": current_cycle.get("paid_on"),
        "progress": round(progress, 3),
        "prev": (
            {"due_on": prev["due_on"], "paid_on": prev["paid_on"], "amount": prev["paid_amount"] or prev["amount"]}
            if prev
            else None
        ),
    }


def item_view(
    con: sqlite3.Connection, item: sqlite3.Row, today: datetime.date | None = None
) -> dict[str, Any]:
    """Build enriched dictionary representation of a recurring item."""
    ref_today = _today(today)
    item_id = int(item["id"])
    data = dict(item)

    payees = [
        dict(r)
        for r in con.execute(
            "SELECT * FROM recurring_payees WHERE recurring_id=? ORDER BY merchant_key ASC",
            (item_id,),
        ).fetchall()
    ]

    all_cycles = con.execute(
        "SELECT * FROM recurring_cycles WHERE recurring_id=? ORDER BY due_on ASC",
        (item_id,),
    ).fetchall()

    win_end_prop = int(item["due_window_end"]) if item["due_window_end"] is not None else None
    overdue_cycles = [c for c in all_cycles if c["status"] == "overdue"]
    active_upcoming = [
        c
        for c in all_cycles
        if _window_end_date(datetime.date.fromisoformat(c["due_on"]), win_end_prop) >= ref_today
    ]
    if overdue_cycles:
        cur_row = overdue_cycles[0]
    elif active_upcoming:
        cur_row = active_upcoming[0]
    elif all_cycles:
        cur_row = all_cycles[-1]
    else:
        cur_row = None

    current_cycle = dict(cur_row) if cur_row else None
    due_on_str = (
        current_cycle["due_on"] if current_cycle else item["next_due"]
    )
    due_dt = _parse_iso_date(due_on_str)
    due_in_days = (due_dt - ref_today).days if due_dt is not None else None
    due_end = (
        _window_end_date(due_dt, win_end_prop).isoformat()
        if due_dt is not None
        else None
    )

    if (item["status"] or "") == "active" and current_cycle is not None:
        state = current_cycle["status"] or "upcoming"
    else:
        state = item["status"] or "suggested"

    paid_row = con.execute(
        """SELECT paid_on, paid_amount, paid_txn FROM recurring_cycles
           WHERE recurring_id=? AND status='paid'
           ORDER BY COALESCE(paid_on, due_on) DESC LIMIT 1""",
        (item_id,),
    ).fetchone()
    last_paid = (
        {
            "on": paid_row["paid_on"],
            "amount": paid_row["paid_amount"],
            "txn": paid_row["paid_txn"],
        }
        if paid_row
        else None
    )

    display_amount = (
        current_cycle["amount"]
        if (current_cycle and current_cycle["amount"] is not None)
        else item["amount"]
    )

    addons = [
        {"amount": r["amount"], "on": str(r["at"] or "")[:10], "detail": r["detail"]}
        for r in con.execute(
            """SELECT amount, at, detail FROM recurring_signals
               WHERE recurring_id=? AND kind='addon' ORDER BY at DESC LIMIT 12""",
            (item_id,),
        ).fetchall()
    ]

    data.update(
        {
            "addons": addons,  # R4: ad-hoc charges (top-ups, partial invoices) kept apart from the plan amount
            "brand": _item_brand(con, item),
            "payees": payees,
            "current_cycle": current_cycle,
            "due_in_days": due_in_days,
            "due_end": due_end,
            "state": state,
            "last_paid": last_paid,
            "is_new": (int(item["seen"] or 0) == 0) and ((item["source"] or "") == "email"),
            "display_amount": display_amount,
            # R9: "Card reissued?" link suggestion (owner merges; never automatic)
            "reissue": (
                [x for x in reissue_suggestions(con) if item_id in (x["old_id"], x["new_id"])]
                if (item["kind"] or "") == "card_bill"
                else []
            ),
            "timeline": (
                card_timeline(con, item_id, current_cycle, ref_today)
                if (item["kind"] or "") == "card_bill"
                else None
            ),
        }
    )
    return data


def list_items(
    con: sqlite3.Connection,
    statuses: tuple[str, ...] | list[str] | None = None,
    kind: str | None = None,
    today: datetime.date | None = None,
) -> list[dict[str, Any]]:
    """Return enriched recurring items filtered by statuses and kind, ordered by urgency and due date."""
    ref_today = _today(today)
    target_statuses = tuple(statuses) if statuses is not None else ("active", "suggested", "paused")
    if not target_statuses:
        return []

    placeholders = ",".join("?" for _ in target_statuses)
    params: list[Any] = list(target_statuses)
    sql = f"SELECT * FROM recurring WHERE status IN ({placeholders})"
    if kind:
        sql += " AND kind = ?"
        params.append(kind)

    rows = con.execute(sql, params).fetchall()
    views = [item_view(con, r, today=ref_today) for r in rows]

    def _sort_key(v: dict[str, Any]) -> tuple[int, int, str, str]:
        st_rank = _STATE_ORDER.get(v["state"], 99)
        due_val = (
            v["current_cycle"]["due_on"]
            if v["current_cycle"]
            else v.get("next_due")
        )
        has_due = 0 if due_val else 1
        return (st_rank, has_due, due_val or "9999-12-31", (v.get("name") or "").lower())

    views.sort(key=_sort_key)
    return views


def item_detail(
    con: sqlite3.Connection, item_id: int, today: datetime.date | None = None
) -> dict[str, Any] | None:
    """Return full detail dictionary for a single item, or None if not found."""
    item = con.execute("SELECT * FROM recurring WHERE id=?", (item_id,)).fetchone()
    if not item:
        return None
    view = item_view(con, item, today=today)
    cycles_list = [
        dict(r)
        for r in con.execute(
            "SELECT * FROM recurring_cycles WHERE recurring_id=? ORDER BY due_on DESC",
            (item_id,),
        ).fetchall()
    ]
    signals_list = [
        dict(r)
        for r in con.execute(
            """SELECT s.*, e.subject
               FROM recurring_signals s
               LEFT JOIN emails e ON e.msg_id = s.msg_id
               WHERE s.recurring_id = ?
               ORDER BY s.at DESC, s.msg_id DESC""",
            (item_id,),
        ).fetchall()
    ]
    txns_list = [
        dict(r)
        for r in con.execute(
            """SELECT id, occurred_at, merchant, amount, status
               FROM txns
               WHERE recurring_id = ?
               ORDER BY occurred_at DESC, id DESC""",
            (item_id,),
        ).fetchall()
    ]
    view["cycles"] = cycles_list
    view["signals"] = signals_list
    view["txns"] = txns_list
    return view


def summary(
    con: sqlite3.Connection, today: datetime.date | None = None
) -> dict[str, Any]:
    """Compute overview counts, monthly fixed total, card dues, and every active item, most urgent first."""
    ref_today = _today(today)
    active_views = list_items(con, statuses=("active",), today=ref_today)
    due_soon_count = sum(1 for v in active_views if v["state"] == "due_soon")
    overdue_count = sum(1 for v in active_views if v["state"] == "overdue")

    sug_row = con.execute(
        "SELECT COUNT(*) AS cnt FROM recurring WHERE status='suggested'"
    ).fetchone()
    suggestions_count = int(sug_row["cnt"]) if sug_row else 0

    month_total = sum(
        int(v["amount"]) * int(v.get("share_pct") or 100) // 100  # R6: only the owner's share of shared bills
        for v in active_views
        if (v.get("cadence") or "monthly") == "monthly"
        and (v.get("kind") or "") != "card_bill"
        and v.get("amount") is not None
    )

    cards_due = sum(
        int(v["current_cycle"]["amount"])
        for v in active_views
        if (v.get("kind") or "") == "card_bill"
        and v["state"] not in {"paid", "partial", "skipped"}
        and v["current_cycle"] is not None
        and v["current_cycle"].get("amount") is not None
    )

    upcoming_rank_map: dict[str, int] = {
        "overdue": 0,
        "due_soon": 1,
        "partial": 2,
        "upcoming": 3,
        "paid": 4,
        "skipped": 5,
    }

    def _upcoming_sort_key(v: dict[str, Any]) -> tuple[int, int, str, str]:
        st = str(v.get("state") or "")
        rank = upcoming_rank_map.get(st, 99)
        cur = v.get("current_cycle")
        due_val = cur["due_on"] if (cur and cur.get("due_on")) else v.get("next_due")
        has_due = 0 if due_val else 1
        return (rank, has_due, str(due_val or "9999-12-31"), str(v.get("name") or "").lower())

    sorted_upcoming_views = sorted(active_views, key=_upcoming_sort_key)

    upcoming: list[dict[str, Any]] = []
    for v in sorted_upcoming_views:
        cur = v.get("current_cycle")
        upcoming.append(
            {
                "id": v["id"],
                "name": v["name"],
                "kind": v["kind"],
                "amount": v["display_amount"],
                "due_on": cur["due_on"] if cur else v.get("next_due"),
                "due_end": v["due_end"],
                "due_in_days": v["due_in_days"],
                "state": v["state"],
                "pay_method": v["pay_method"],
                "estimated": bool(cur["estimated"]) if cur else False,
                "warning": v["warning"],
                "timeline": v.get("timeline"),
            }
        )

    return {
        "due_soon": due_soon_count,
        "overdue": overdue_count,
        "suggestions": suggestions_count,
        "month_total": month_total,
        "cards_due": cards_due,
        "upcoming": upcoming,
    }


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------


STATEMENT_ALERT_DAYS = 3  # a card statement this recent gets a "statement arrived" alert


def reminders(con: sqlite3.Connection, today: datetime.date | None = None) -> list[dict[str, str]]:
    """Build today's reminders. Each has key/stamp (sent once per stamp) and a body.

    - Auto-debit items: "₹X will auto-debit on D, keep balance" 1 day before; no overdue nag while
      the debit may still post; a failure alert when a bounce/rejection warning is set.
    - Card bills: an alert when a new statement arrives (amount and due date), once per statement.
    - Overdue manual bills: "Did you pay?" naming the likely payment when one is found (R2).
    - Yearly plans: renewal heads-up from 15 days ahead (due_soon window, R5).
    - Everything else: the classic due-soon / overdue line.
    """
    ref_today = _today(today)
    today_str = ref_today.isoformat()
    out: list[dict[str, str]] = []
    for v in list_items(con, statuses=("active",), today=ref_today):
        key_id = str(v["id"])
        state = v["state"]
        name = v["name"]
        amt = v.get("display_amount")
        amt_str = f" {_format_rupees(int(amt))}" if amt is not None else ""
        days = v.get("due_in_days")
        cur = v.get("current_cycle") or {}
        due_on = cur.get("due_on") or v.get("next_due")
        auto = (v.get("pay_method") or "") == "auto-debit"
        warning = v.get("warning") or ""

        if auto and re.search(r"fail|bounce|reject", warning, re.IGNORECASE):
            out.append({"key": f"{key_id}:failed", "stamp": warning[:80],
                        "body": f"{name}: auto-debit failed. {warning}"})

        if (v.get("kind") or "") == "card_bill" and cur and not cur.get("estimated") and cur.get("source_msg"):
            opened = _parse_iso_date(cur.get("opened_on"))
            if opened is not None and 0 <= (ref_today - opened).days <= STATEMENT_ALERT_DAYS \
                    and state not in {"paid", "skipped"}:
                out.append({"key": f"{key_id}:stmt", "stamp": str(cur.get("due_on")),
                            "body": f"{name} statement:{amt_str} due {cur.get('due_on')}"})

        if state not in {"due_soon", "overdue"}:
            continue
        stamp = f"{today_str}:{state}"
        if auto:
            if state == "due_soon" and days is not None and days in (0, 1):
                when = "today" if days == 0 else f"on {due_on}"
                out.append({"key": key_id, "stamp": stamp,
                            "body": f"{name}:{amt_str} will auto-debit {when}, keep balance"})
            continue  # overdue auto-debits wait for the debit or a failure mail
        if state == "overdue":
            overdue_days = abs(int(days)) if days is not None else 1
            unit = "day" if overdue_days == 1 else "days"
            item = con.execute("SELECT * FROM recurring WHERE id=?", (v["id"],)).fetchone()
            cands = candidate_txns(con, item, due_on) if (item is not None and due_on) else []
            if cands:
                c = cands[0]
                body = (f"Did you pay {name}? {_format_rupees(c['amount'])} to {c['merchant'] or 'payee'} "
                        f"on {c['date']} looks like it (overdue {overdue_days} {unit})")
            else:
                body = f"{name}{amt_str} overdue {overdue_days} {unit}"
        else:
            if (v.get("cadence") or "") == "yearly":
                when_str = f"renews in {days} days" if days and days > 1 else "renews soon"
            elif days is None or days <= 0:
                when_str = "due today"
            elif days == 1:
                when_str = "due tomorrow"
            else:
                when_str = f"due in {days} days"
            body = f"{name}{amt_str} {when_str}"
        out.append({"key": key_id, "stamp": stamp, "body": body})
    return out


def notify(
    con: sqlite3.Connection,
    today: datetime.date | None = None,
    run: Callable[..., Any] | None = None,
    platform: str | None = None,
) -> int:
    """Send opt-in macOS notifications once per day per item state via AppleScript argv."""
    flag_row = con.execute(
        "SELECT value FROM settings WHERE key='recurring_notify'"
    ).fetchone()
    if not flag_row or str(flag_row["value"]) != "1":
        return 0

    plat = platform if platform is not None else sys.platform
    if plat != "darwin":
        return 0

    ref_today = _today(today)
    today_str = ref_today.isoformat()

    sent_row = con.execute(
        "SELECT value FROM settings WHERE key='recurring_notified'"
    ).fetchone()
    notified_map: dict[str, str] = {}
    if sent_row and sent_row["value"]:
        try:
            loaded = json.loads(sent_row["value"])
            if isinstance(loaded, dict):
                notified_map = {str(k): str(v) for k, v in loaded.items()}
        except ValueError:
            notified_map = {}

    runner = run if run is not None else subprocess.run
    sent_count = 0

    for rem in reminders(con, today=ref_today):
        if notified_map.get(rem["key"]) == rem["stamp"]:
            continue
        body = rem["body"]
        cmd = [
            "osascript",
            "-e",
            "on run argv",
            "-e",
            "display notification (item 2 of argv) with title (item 1 of argv)",
            "-e",
            "end run",
            "FlatSplit",
            body,
        ]
        try:
            if run is not None:  # tests inject a runner and check the osascript command
                runner(cmd, capture_output=True, timeout=5, check=False)
            else:
                from . import host
                host.notify("FlatSplit", body)
        except Exception:
            break

        notified_map[rem["key"]] = rem["stamp"]
        sent_count += 1

    if sent_count > 0:
        con.execute(
            "INSERT OR REPLACE INTO settings(key, value) VALUES('recurring_notified', ?)",
            (json.dumps(notified_map, sort_keys=True),),
        )

    return sent_count


_send_notifications = notify
