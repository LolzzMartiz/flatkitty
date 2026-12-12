"""Owner-only API, manual CRUD, and read-only Gmail backfill for recurring payments."""

from __future__ import annotations

import contextvars
import datetime
import sqlite3
import threading
import time
from typing import Any, Callable, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from . import config, db, docs, gmail_client, host, ledger, recurring, recurring_rules as rules, sync

_VALID_STATUSES = frozenset({"suggested", "active", "paused", "ended", "dismissed"})
_VALID_KINDS = frozenset({"subscription", "rent", "card_bill", "utility", "other"})
_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "suggested": frozenset({"active", "dismissed"}),
    "active": frozenset({"paused", "ended"}),
    "paused": frozenset({"active", "ended"}),
    "ended": frozenset({"active"}),
}

_job_lock = threading.Lock()
_job: dict[str, Any] = {
    "running": False,
    "started": None,
    "finished": None,
    "read": 0,
    "signals": 0,
    "error": None,
}


def _rupees_to_paise(value: float | None) -> int | None:
    if value is None:
        return None
    return int(round(float(value) * 100.0))


def _payee_key(raw: str) -> str:
    cleaned = raw.strip().lower()
    if cleaned.startswith("out:"):
        return cleaned
    return f"out:{cleaned}"


def _parse_date(value: str, detail: str = "Invalid date; expected YYYY-MM-DD") -> datetime.date:
    if not isinstance(value, str) or len(value) != 10:
        raise HTTPException(400, detail)
    try:
        return datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(400, detail) from exc


def _txn_local_date(occurred_at: str | None, fallback: datetime.date) -> str:
    if not occurred_at:
        return fallback.isoformat()
    try:
        return datetime.datetime.fromisoformat(occurred_at).astimezone().date().isoformat()
    except ValueError:
        if len(occurred_at) >= 10:
            try:
                return datetime.date.fromisoformat(occurred_at[:10]).isoformat()
            except ValueError:
                pass
        return fallback.isoformat()


class RecurringIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["subscription", "rent", "card_bill", "utility", "other"] = "other"
    category: str | None = Field(default=None, max_length=40)
    amount: float | None = Field(default=None, ge=0)
    cadence: Literal["monthly", "yearly", "days"] = "monthly"
    every_days: int | None = Field(default=None, ge=1, le=400)
    due_day: int | None = Field(default=None, ge=1, le=31)
    due_window_end: int | None = Field(default=None, ge=1, le=31)
    payees: list[str] = Field(default_factory=list, max_length=10)
    pay_method: Literal["auto-debit", "link", "upi", "card", "manual"] | None = None
    instrument: str | None = Field(default=None, max_length=40)
    started_on: datetime.date | None = None
    remind_days: int | None = Field(default=None, ge=0, le=30)
    note: str | None = Field(default=None, max_length=300)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("name must not be blank")
        return s

    @field_validator("payees")
    @classmethod
    def _validate_payees(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for entry in v:
            s = entry.strip()
            if not s or len(s) > 120:
                raise ValueError("each payee must be 1..120 characters")
            out.append(s)
        return out


class RecurringPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    kind: Literal["subscription", "rent", "card_bill", "utility", "other"] | None = None
    category: str | None = Field(default=None, max_length=40)
    amount: float | None = Field(default=None, ge=0)
    amount_tolerance: float | None = Field(default=None, ge=0)
    cadence: Literal["monthly", "yearly", "days"] | None = None
    every_days: int | None = Field(default=None, ge=1, le=400)
    due_day: int | None = Field(default=None, ge=1, le=31)
    due_window_end: int | None = Field(default=None, ge=1, le=31)
    pay_method: Literal["auto-debit", "link", "upi", "card", "manual"] | None = None
    instrument: str | None = Field(default=None, max_length=40)
    started_on: datetime.date | None = None
    ends_on: datetime.date | None = None
    note: str | None = Field(default=None, max_length=300)
    warning: str | None = Field(default=None, max_length=300)
    remind_days: int | None = Field(default=None, ge=0, le=30)
    status: Literal["active", "paused", "ended", "dismissed"] | None = None
    # R6: who the bill is paid to (name or UPI id; replaces current payees) and the owner's share in %.
    payee: str | None = Field(default=None, max_length=120)
    share_pct: int | None = Field(default=None, ge=1, le=100)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError("name must not be blank")
        return s


class PayeeIn(BaseModel):
    merchant_key: str = Field(min_length=1, max_length=120)
    label: str | None = Field(default=None, max_length=120)
    replace: bool = False

    @field_validator("merchant_key")
    @classmethod
    def _strip_key(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("merchant_key must not be blank")
        return s


class MergeIn(BaseModel):
    other_id: int = Field(ge=1)


class CycleMarkIn(BaseModel):
    status: Literal["paid", "skipped", "open"]
    txn_id: int | None = Field(default=None, ge=1)
    note: str | None = Field(default=None, max_length=200)
    # R2: the real payment date. Omitted -> matched txn date, else best candidate txn, else due date.
    paid_on: datetime.date | None = None
    # R2: mark a cycle more than recurring.MARK_EARLY_DAYS before due anyway; recorded in the note.
    force: bool = False


def summary_safe(con: sqlite3.Connection) -> dict[str, Any] | None:
    """Return recurring.summary(con) or None on any failure so /api/summary never breaks."""
    try:
        return recurring.summary(con)
    except Exception:
        return None


def _get_item_or_404(con: sqlite3.Connection, item_id: int) -> sqlite3.Row:
    row = con.execute("SELECT * FROM recurring WHERE id=?", (item_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Recurring item not found")
    return row


def make_router(owner_dep: Any, lock_held: Callable[[], bool]) -> APIRouter:
    """Build the owner-only FastAPI router for recurring payments."""
    router = APIRouter()

    @router.get("/api/recurring")
    def list_recurring(
        status: str = "active,suggested,paused",
        kind: str | None = None,
        _=Depends(owner_dep),
    ) -> dict[str, Any]:
        raw_statuses = [s.strip() for s in status.split(",") if s.strip()]
        if not raw_statuses:
            raise HTTPException(400, "status must not be empty")
        for st in raw_statuses:
            if st not in _VALID_STATUSES:
                raise HTTPException(400, f"Invalid status: {st}")
        if kind is not None and kind not in _VALID_KINDS:
            raise HTTPException(400, f"Invalid kind: {kind}")

        today = datetime.date.today()
        with db.tx() as con:
            items = recurring.list_items(
                con, statuses=tuple(raw_statuses), kind=kind, today=today
            )
        return {"items": items}

    @router.get("/api/recurring/summary")
    def recurring_summary(_=Depends(owner_dep)) -> dict[str, Any]:
        today = datetime.date.today()
        with db.tx() as con:
            out = recurring.summary(con, today=today)
            out["notify"] = db.setting(con, "recurring_notify") == "1"
            return out

    @router.get("/api/recurring/job")
    def recurring_job(_=Depends(owner_dep)) -> dict[str, Any]:
        with _job_lock:
            return dict(_job)

    @router.post("/api/recurring/rescan")
    def rescan_recurring(_=Depends(owner_dep)) -> dict[str, Any]:
        with _job_lock:
            is_running = bool(_job["running"])
        if lock_held() or is_running:
            raise HTTPException(409, "Sync or backfill is already running")
        started = start_backfill(force=True, refresh_first=True)
        if not started:
            raise HTTPException(409, "Sync or backfill is already running")
        return {"started": True}

    @router.get("/api/recurring/{item_id}")
    def get_recurring(item_id: int, _=Depends(owner_dep)) -> dict[str, Any]:
        today = datetime.date.today()
        with db.tx() as con:
            _get_item_or_404(con, item_id)
            con.execute("UPDATE recurring SET seen=1 WHERE id=?", (item_id,))
            detail = recurring.item_detail(con, item_id, today=today)
        if detail is None:
            raise HTTPException(404, "Recurring item not found")
        return detail

    @router.post("/api/recurring")
    def create_recurring(body: RecurringIn, _=Depends(owner_dep)) -> dict[str, Any]:
        if body.cadence == "days" and body.every_days is None:
            raise HTTPException(400, "every_days is required when cadence is 'days'")
        if body.cadence == "monthly" and body.due_day is None:
            raise HTTPException(400, "due_day is required when cadence is 'monthly'")

        today = datetime.date.today()
        today_str = today.isoformat()
        now = ledger.now()
        amount_paise = _rupees_to_paise(body.amount)
        tol_paise = 200 if body.kind == "card_bill" else recurring.default_tolerance(amount_paise)
        category = (
            body.category.strip()
            if (body.category is not None and body.category.strip())
            else recurring.KIND_CATEGORY[body.kind]
        )
        remind_days = (
            body.remind_days
            if body.remind_days is not None
            else recurring._default_remind_days(body.kind)
        )
        started_str = body.started_on.isoformat() if body.started_on else None

        with db.tx() as con:
            cur = con.execute(
                """INSERT INTO recurring(
                       name, kind, category, status, source, confidence, cadence, every_days,
                       due_day, due_window_end, next_due, amount, amount_tolerance, pay_method,
                       instrument, ref, started_on, ends_on, note, warning, remind_days,
                       created_at, updated_at, seen
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)""",
                (
                    body.name,
                    body.kind,
                    category,
                    "active",
                    "manual",
                    "high",
                    body.cadence,
                    body.every_days,
                    body.due_day,
                    body.due_window_end,
                    None,
                    amount_paise,
                    tol_paise,
                    body.pay_method,
                    body.instrument,
                    None,
                    started_str,
                    None,
                    body.note,
                    None,
                    remind_days,
                    now,
                    now,
                ),
            )
            item_id = int(cur.lastrowid)
            for raw_payee in body.payees:
                mkey = _payee_key(raw_payee)
                con.execute(
                    """INSERT OR REPLACE INTO recurring_payees(
                           recurring_id, merchant_key, label, active, since, until
                       ) VALUES(?,?,?,1,?,NULL)""",
                    (item_id, mkey, raw_payee, today_str),
                )
            recurring.refresh_item(con, item_id, today=today)
            row = _get_item_or_404(con, item_id)
            return recurring.item_view(con, row, today=today)

    @router.patch("/api/recurring/{item_id}")
    def patch_recurring(
        item_id: int, body: RecurringPatch, _=Depends(owner_dep)
    ) -> dict[str, Any]:
        today = datetime.date.today()
        today_str = today.isoformat()
        now = ledger.now()
        sent = body.model_fields_set

        with db.tx() as con:
            existing = _get_item_or_404(con, item_id)
            cur_status = existing["status"] or "suggested"
            updates: dict[str, Any] = {}

            if "status" in sent:
                if body.status is None:
                    raise HTTPException(400, "status cannot be null")
                new_status = body.status
                if new_status != cur_status:
                    allowed = _ALLOWED_TRANSITIONS.get(cur_status, frozenset())
                    if new_status not in allowed:
                        raise HTTPException(
                            400, f"Can't change {cur_status} to {new_status}"
                        )
                    updates["status"] = new_status
                    if cur_status == "suggested" and new_status == "active":
                        updates["created_at"] = now
                        updates["seen"] = 1
                    if new_status == "ended" and "ends_on" not in sent:
                        updates["ends_on"] = today_str

            if "name" in sent:
                if body.name is None:
                    raise HTTPException(400, "name cannot be null")
                updates["name"] = body.name
            if "kind" in sent:
                if body.kind is None:
                    raise HTTPException(400, "kind cannot be null")
                updates["kind"] = body.kind
            if "category" in sent:
                updates["category"] = body.category
            if "amount" in sent:
                amt_paise = _rupees_to_paise(body.amount)
                updates["amount"] = amt_paise
                if "amount_tolerance" not in sent:
                    eff_kind = updates.get("kind") or existing["kind"]
                    updates["amount_tolerance"] = (
                        200
                        if eff_kind == "card_bill"
                        else recurring.default_tolerance(amt_paise)
                    )
            if "amount_tolerance" in sent:
                updates["amount_tolerance"] = _rupees_to_paise(body.amount_tolerance)
            if "cadence" in sent:
                if body.cadence is None:
                    raise HTTPException(400, "cadence cannot be null")
                updates["cadence"] = body.cadence
            if "every_days" in sent:
                updates["every_days"] = body.every_days
            if "due_day" in sent:
                updates["due_day"] = body.due_day
            if "due_window_end" in sent:
                updates["due_window_end"] = body.due_window_end
            if "pay_method" in sent:
                updates["pay_method"] = body.pay_method
            if "instrument" in sent:
                updates["instrument"] = body.instrument
            if "started_on" in sent:
                updates["started_on"] = (
                    body.started_on.isoformat() if body.started_on else None
                )
            if "ends_on" in sent:
                updates["ends_on"] = (
                    body.ends_on.isoformat() if body.ends_on else None
                )
            if "note" in sent:
                updates["note"] = body.note
            if "warning" in sent:
                updates["warning"] = body.warning
            if "remind_days" in sent:
                updates["remind_days"] = body.remind_days
            if "share_pct" in sent:
                updates["share_pct"] = body.share_pct

            new_payee = (body.payee or "").strip() if "payee" in sent else ""
            if new_payee:
                con.execute(
                    "UPDATE recurring_payees SET active=0, until=? WHERE recurring_id=? AND active=1",
                    (today_str, item_id),
                )
                con.execute(
                    """INSERT OR REPLACE INTO recurring_payees(
                           recurring_id, merchant_key, label, active, since, until
                       ) VALUES(?,?,?,1,NULL,NULL)""",
                    (item_id, _payee_key(new_payee), new_payee),
                )
            # R6: a rent suggestion can't be accepted without a payee (it could never match) or an amount.
            eff_kind = updates.get("kind") or existing["kind"]
            if cur_status == "suggested" and updates.get("status") == "active" and eff_kind == "rent":
                has_payee = con.execute(
                    "SELECT 1 FROM recurring_payees WHERE recurring_id=? AND active=1", (item_id,)
                ).fetchone()
                if not has_payee:
                    raise HTTPException(400, "Add who you pay rent to (name or UPI id) before accepting")
                if updates.get("amount", existing["amount"]) is None:
                    raise HTTPException(400, "Add the monthly rent amount before accepting")

            eff_cadence = updates.get("cadence", existing["cadence"])
            eff_every_days = updates.get("every_days", existing["every_days"])
            eff_due_day = updates.get("due_day", existing["due_day"])
            if eff_cadence == "days" and eff_every_days is None:
                raise HTTPException(400, "every_days is required when cadence is 'days'")
            if eff_cadence == "monthly" and eff_due_day is None:
                raise HTTPException(400, "due_day is required when cadence is 'monthly'")

            updates["updated_at"] = now
            set_clause = ", ".join(f"{k}=?" for k in updates)
            con.execute(
                f"UPDATE recurring SET {set_clause} WHERE id=?",
                [*updates.values(), item_id],
            )

            eff_status = updates.get("status", cur_status)
            schedule_fields = {"due_day", "due_window_end", "cadence", "every_days", "amount"}
            if eff_status == "active" and (sent & schedule_fields):
                con.execute(
                    """DELETE FROM recurring_cycles
                       WHERE recurring_id = ?
                         AND source_msg IS NULL
                         AND COALESCE(status, '') NOT IN ('paid', 'partial', 'skipped')
                         AND due_on >= ?""",
                    (item_id, today_str),
                )

            recurring.refresh_item(con, item_id, today=today)
            row = _get_item_or_404(con, item_id)
            return recurring.item_view(con, row, today=today)

    @router.post("/api/recurring/{item_id}/payees")
    def add_or_replace_payee(
        item_id: int, body: PayeeIn, _=Depends(owner_dep)
    ) -> dict[str, Any]:
        today = datetime.date.today()
        today_str = today.isoformat()
        now = ledger.now()
        mkey = _payee_key(body.merchant_key)
        label = body.label.strip() if (body.label and body.label.strip()) else body.merchant_key.strip()

        with db.tx() as con:
            _get_item_or_404(con, item_id)
            if body.replace:
                con.execute(
                    """UPDATE recurring_payees
                       SET active=0, until=?
                       WHERE recurring_id=? AND active=1""",
                    (today_str, item_id),
                )
            con.execute(
                """INSERT OR REPLACE INTO recurring_payees(
                       recurring_id, merchant_key, label, active, since, until
                   ) VALUES(?,?,?,1,?,NULL)""",
                (item_id, mkey, label, today_str),
            )
            con.execute("UPDATE recurring SET updated_at=? WHERE id=?", (now, item_id))
            recurring.refresh_item(con, item_id, today=today)
            row = _get_item_or_404(con, item_id)
            return recurring.item_view(con, row, today=today)

    @router.post("/api/recurring/{item_id}/merge")
    def merge_recurring(
        item_id: int, body: MergeIn, _=Depends(owner_dep)
    ) -> dict[str, Any]:
        if body.other_id == item_id:
            raise HTTPException(400, "Cannot merge an item into itself")

        today = datetime.date.today()
        now = ledger.now()
        with db.tx() as con:
            _get_item_or_404(con, item_id)
            other = _get_item_or_404(con, body.other_id)

            other_payees = con.execute(
                "SELECT * FROM recurring_payees WHERE recurring_id=?",
                (body.other_id,),
            ).fetchall()
            for p in other_payees:
                con.execute(
                    """INSERT OR IGNORE INTO recurring_payees(
                           recurring_id, merchant_key, label, active, since, until
                       ) VALUES(?,?,?,?,?,?)""",
                    (
                        item_id,
                        p["merchant_key"],
                        p["label"],
                        p["active"],
                        p["since"],
                        p["until"],
                    ),
                )
            con.execute(
                "DELETE FROM recurring_payees WHERE recurring_id=?",
                (body.other_id,),
            )

            con.execute(
                "UPDATE recurring_signals SET recurring_id=? WHERE recurring_id=?",
                (item_id, body.other_id),
            )

            existing_dues = {
                r["due_on"]
                for r in con.execute(
                    "SELECT due_on FROM recurring_cycles WHERE recurring_id=?",
                    (item_id,),
                ).fetchall()
            }
            other_cycles = con.execute(
                "SELECT id, due_on FROM recurring_cycles WHERE recurring_id=?",
                (body.other_id,),
            ).fetchall()
            for oc in other_cycles:
                if oc["due_on"] in existing_dues:
                    con.execute("DELETE FROM recurring_cycles WHERE id=?", (oc["id"],))
                else:
                    con.execute(
                        "UPDATE recurring_cycles SET recurring_id=? WHERE id=?",
                        (item_id, oc["id"]),
                    )
                    existing_dues.add(oc["due_on"])

            con.execute(
                "UPDATE txns SET recurring_id=? WHERE recurring_id=?",
                (item_id, body.other_id),
            )

            con.execute(
                """UPDATE recurring
                   SET status='dismissed', note=?, updated_at=?
                   WHERE id=?""",
                (f"Merged into #{item_id}", now, body.other_id),
            )
            con.execute("UPDATE recurring SET updated_at=? WHERE id=?", (now, item_id))
            _ = other  # referenced for clarity
            recurring.refresh_item(con, item_id, today=today)
            row = _get_item_or_404(con, item_id)
            return recurring.item_view(con, row, today=today)

    @router.get("/api/recurring/{item_id}/cycles/{due_on}/candidates")
    def cycle_candidates(item_id: int, due_on: str, _=Depends(owner_dep)) -> dict[str, Any]:
        """R2 "Did you pay?": likely payments for this cycle plus the date a manual mark would use."""
        due_str = _parse_date(due_on).isoformat()
        today = datetime.date.today()
        with db.tx() as con:
            item = _get_item_or_404(con, item_id)
            cands = recurring.candidate_txns(con, item, due_str)
            cyc = con.execute(
                "SELECT * FROM recurring_cycles WHERE recurring_id=? AND due_on=?",
                (item_id, due_str),
            ).fetchone()
            default_on = recurring.manual_paid_on(con, item, cyc)[0] if cyc else (
                cands[0]["date"] if cands else due_str
            )
            return {
                "due_on": due_str,
                "candidates": cands,
                "default_paid_on": default_on,
                "too_early_days": recurring.mark_too_early(due_str, today),
            }

    @router.post("/api/recurring/{item_id}/cycles/{due_on}")
    def mark_cycle(
        item_id: int, due_on: str, body: CycleMarkIn, _=Depends(owner_dep)
    ) -> dict[str, Any]:
        due_dt = _parse_date(due_on)
        due_str = due_dt.isoformat()
        today = datetime.date.today()
        today_str = today.isoformat()

        with db.tx() as con:
            item = _get_item_or_404(con, item_id)
            con.execute(
                """INSERT OR IGNORE INTO recurring_cycles(
                       recurring_id, due_on, amount, status, estimated
                   ) VALUES(?,?,?,'upcoming',0)""",
                (item_id, due_str, item["amount"]),
            )
            cyc = con.execute(
                "SELECT * FROM recurring_cycles WHERE recurring_id=? AND due_on=?",
                (item_id, due_str),
            ).fetchone()
            assert cyc is not None
            cyc_id = int(cyc["id"])

            if body.status == "paid":
                if body.txn_id is not None:
                    txn = con.execute(
                        "SELECT * FROM txns WHERE id=?", (body.txn_id,)
                    ).fetchone()
                    if not txn:
                        raise HTTPException(404, "Transaction not found")
                    if txn["status"] == "duplicate" and txn["linked_to"] is not None:
                        txn = con.execute(
                            "SELECT * FROM txns WHERE id=?", (txn["linked_to"],)
                        ).fetchone()
                        if not txn:
                            raise HTTPException(404, "Linked transaction not found")
                    if txn["direction"] != "out" or txn["status"] != "ok":
                        raise HTTPException(400, "Transaction must be an ok outflow")

                    resolved_id = int(txn["id"])
                    other_cyc = con.execute(
                        "SELECT id FROM recurring_cycles WHERE paid_txn=? AND id!=?",
                        (resolved_id, cyc_id),
                    ).fetchone()
                    if other_cyc:
                        raise HTTPException(
                            409, "Transaction is already matched to another cycle"
                        )
                    if txn["recurring_id"] is not None and int(txn["recurring_id"]) != item_id:
                        raise HTTPException(
                            409, "Transaction is already linked to another recurring item"
                        )

                    paid_on_str = _txn_local_date(txn["occurred_at"], today)
                    paid_amt = int(txn["amount"] or 0)
                    con.execute(
                        """UPDATE recurring_cycles
                           SET status='paid', paid_txn=?, paid_on=?, paid_amount=?, note=?
                           WHERE id=?""",
                        (resolved_id, paid_on_str, paid_amt, body.note, cyc_id),
                    )
                    con.execute(
                        "UPDATE txns SET recurring_id=? WHERE id=? AND recurring_id IS NULL",
                        (item_id, resolved_id),
                    )
                else:
                    early = recurring.mark_too_early(due_str, today)
                    if early is not None and not body.force:
                        raise HTTPException(
                            409,
                            {
                                "error": "too_early",
                                "message": f"This cycle is due in {early} days. Mark it paid anyway?",
                                "due_in_days": early,
                                "candidates": recurring.candidate_txns(con, item, due_str),
                            },
                        )
                    if body.paid_on is not None:
                        if body.paid_on > today:
                            raise HTTPException(400, "Paid date can't be in the future")
                        paid_on_str = body.paid_on.isoformat()
                        date_src = "picked"
                    else:
                        paid_on_str, date_src = recurring.manual_paid_on(con, item, cyc)
                    paid_amt = (
                        int(cyc["amount"])
                        if cyc["amount"] is not None
                        else (int(item["amount"]) if item["amount"] is not None else None)
                    )
                    note_val = body.note if body.note is not None else "Paid outside the app"
                    if date_src == "due":
                        note_val += " (date assumed: due date)"
                    elif date_src == "candidate":
                        note_val += " (date from a likely payment)"
                    if early is not None:
                        note_val += f" [forced early mark on {today_str}, {early} days before due]"
                    con.execute(
                        """UPDATE recurring_cycles
                           SET status='paid', paid_txn=NULL, paid_on=?, paid_amount=?, note=?
                           WHERE id=?""",
                        (paid_on_str, paid_amt, note_val[:300], cyc_id),
                    )
            elif body.status == "skipped":
                con.execute(
                    """UPDATE recurring_cycles
                       SET status='skipped', note=?
                       WHERE id=?""",
                    (body.note, cyc_id),
                )
            elif body.status == "open":
                old_paid_txn = cyc["paid_txn"]
                con.execute(
                    """UPDATE recurring_cycles
                       SET status='upcoming', paid_txn=NULL, paid_on=NULL, paid_amount=NULL, note=?
                       WHERE id=?""",
                    (body.note, cyc_id),
                )
                if old_paid_txn is not None:
                    con.execute(
                        "UPDATE txns SET recurring_id=NULL WHERE id=? AND recurring_id=?",
                        (int(old_paid_txn), item_id),
                    )

            recurring.refresh_item(con, item_id, today=today)
            updated_cyc = con.execute(
                "SELECT * FROM recurring_cycles WHERE id=?", (cyc_id,)
            ).fetchone()
            assert updated_cyc is not None
            return dict(updated_cyc)

    @router.delete("/api/recurring/{item_id}")
    def delete_recurring(item_id: int, _=Depends(owner_dep)) -> dict[str, Any]:
        today_str = datetime.date.today().isoformat()
        now = ledger.now()
        with db.tx() as con:
            item = _get_item_or_404(con, item_id)
            if (item["source"] or "") == "manual":
                con.execute("DELETE FROM recurring_payees WHERE recurring_id=?", (item_id,))
                con.execute("DELETE FROM recurring_cycles WHERE recurring_id=?", (item_id,))
                con.execute(
                    "UPDATE recurring_signals SET recurring_id=NULL WHERE recurring_id=?",
                    (item_id,),
                )
                con.execute(
                    "UPDATE txns SET recurring_id=NULL WHERE recurring_id=?",
                    (item_id,),
                )
                con.execute("DELETE FROM recurring WHERE id=?", (item_id,))
                return {"ok": True, "deleted": True}

            con.execute(
                """UPDATE recurring
                   SET status='ended', ends_on=COALESCE(ends_on, ?), updated_at=?
                   WHERE id=?""",
                (today_str, now, item_id),
            )
            return {"ok": True, "deleted": False}

    return router


# ---------------------------------------------------------------------------
# Read-only Gmail backfill (PRD §12)
# ---------------------------------------------------------------------------


def _day_epoch_seconds(day_str: str) -> int:
    """Convert YYYY-MM-DD local midnight to integer epoch seconds."""
    return int(datetime.datetime.fromisoformat(day_str).astimezone().timestamp())


def backfill(
    con: sqlite3.Connection,
    svc: Any,
    *,
    log: Callable[[str], Any] = print,
    start_date: str | None = None,
    max_msgs: int = 200,
    per_sec: float = 4.0,
    sleep: Callable[[float], Any] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, int]:
    """Read-only Gmail scan for historical recurring signals, oldest first."""
    if max_msgs <= 0:
        return {"listed": 0, "read": 0, "signals": 0, "skipped": 0}

    effective_start = start_date or db.setting(con, "start_date") or "2026-01-01"
    after_epoch = _day_epoch_seconds(effective_start)

    seen_ids = {
        str(r[0])
        for r in con.execute("SELECT DISTINCT msg_id FROM recurring_signals").fetchall()
        if r[0]
    }

    candidate_ids: list[str] = []
    for mid in gmail_client.list_message_ids(svc, after_epoch, rules.BACKFILL_QUERY):
        candidate_ids.append(str(mid))
        if len(candidate_ids) >= max_msgs:
            break

    listed = len(candidate_ids)
    to_read: list[str] = []
    skipped = 0
    for mid in candidate_ids:
        if mid in seen_ids:
            skipped += 1
        else:
            to_read.append(mid)

    messages: list[dict[str, Any]] = []
    min_interval = (1.0 / per_sec) if per_sec > 0 else 0.0
    last_call_at: float | None = None

    for mid in to_read:
        if len(messages) >= max_msgs:
            break
        if last_call_at is not None and min_interval > 0.0:
            elapsed = clock() - last_call_at
            wait = min_interval - elapsed
            if wait > 0:
                sleep(wait)
        last_call_at = clock()
        try:
            msg = gmail_client.get_message(svc, mid)
            messages.append(msg)
        except Exception as exc:
            log(f"recurring.backfill skipped {mid}: {type(exc).__name__}: {exc}")

    messages.sort(key=lambda m: int(m.get("internal_ms") or 0))

    total_signals = 0
    for msg in messages:
        sigs = recurring.safe_observe(
            con,
            msg,
            None,
            files=(lambda m=msg: docs.attachment_text(svc, m)),
            log=log,
        )
        total_signals += len(sigs)

    return {
        "listed": listed,
        "read": len(messages),
        "signals": total_signals,
        "skipped": skipped,
    }


def backfill_all(
    *,
    log: Callable[[str], Any] = print,
    force: bool = False,
    max_msgs: int = 200,
    refresh_first: bool = False,
) -> dict[str, Any]:
    """Run read-only backfill across all connected Gmail accounts under the sync lock."""
    if not force:
        with db.tx() as con:
            if db.setting(con, "recurring_backfill_v1") == "done":
                return {"skipped": "done"}

    lock_cm = host.run_lock(host.tenant_lock_name())
    if not lock_cm.__enter__():
        lock_cm.__exit__(None, None, None)
        return {"skipped": "sync running"}

    started_iso = ledger.now()
    with _job_lock:
        _job.update(
            {
                "running": True,
                "started": started_iso,
                "finished": None,
                "read": 0,
                "signals": 0,
                "error": None,
            }
        )

    total_listed = 0
    total_read = 0
    total_signals = 0
    total_skipped = 0
    last_error: str | None = None

    try:
        db.init()
        if refresh_first:
            recurring.safe_refresh(log=log)

        accounts = sync.connected_accounts()
        remaining = int(max_msgs)
        for email in accounts:
            if remaining <= 0:
                break
            try:
                svc = gmail_client.service(email)
            except Exception as exc:
                err_msg = f"{email}: {type(exc).__name__}: {exc}"
                last_error = err_msg
                log(f"recurring.backfill_all account error: {err_msg}")
                continue

            try:
                with db.tx() as con:
                    res = backfill(con, svc, log=log, max_msgs=remaining)
            except Exception as exc:
                err_msg = f"{email}: {type(exc).__name__}: {exc}"
                last_error = err_msg
                log(f"recurring.backfill_all read error: {err_msg}")
                continue

            total_listed += res["listed"]
            total_read += res["read"]
            total_signals += res["signals"]
            total_skipped += res["skipped"]
            remaining -= res["read"]
            with _job_lock:
                _job["read"] = total_read
                _job["signals"] = total_signals

        recurring.safe_refresh(log=log)

        if last_error is None:
            with db.tx() as con:
                con.execute(
                    "INSERT OR REPLACE INTO settings(key, value) VALUES('recurring_backfill_v1', 'done')"
                )

        return {
            "listed": total_listed,
            "read": total_read,
            "signals": total_signals,
            "skipped": total_skipped,
            "error": last_error,
        }
    except Exception as exc:
        last_error = f"{type(exc).__name__}: {exc}"
        log(f"recurring.backfill_all failed: {last_error}")
        return {
            "listed": total_listed,
            "read": total_read,
            "signals": total_signals,
            "skipped": total_skipped,
            "error": last_error,
        }
    finally:
        with _job_lock:
            _job["running"] = False
            _job["finished"] = ledger.now()
            _job["read"] = total_read
            _job["signals"] = total_signals
            _job["error"] = last_error
        lock_cm.__exit__(None, None, None)


def start_backfill(
    force: bool = False,
    log: Callable[[str], Any] = print,
    refresh_first: bool = False,
) -> bool:
    """Start backfill_all in a background daemon thread unless already running."""
    with _job_lock:
        if _job["running"]:
            return False
        _job["running"] = True
        _job["started"] = ledger.now()
        _job["finished"] = None
        _job["read"] = 0
        _job["signals"] = 0
        _job["error"] = None

    def _worker() -> None:
        try:
            res = backfill_all(log=log, force=force, refresh_first=refresh_first)
            if res.get("skipped"):  # returned before its own bookkeeping: report why
                with _job_lock:
                    _job["error"] = f"skipped: {res['skipped']}"
        except Exception as exc:
            with _job_lock:
                _job["error"] = f"{type(exc).__name__}: {exc}"
            log(f"recurring.start_backfill worker failed: {type(exc).__name__}: {exc}")
        finally:  # backfill_all's early returns ("done", "sync running") must not leave the job marked running
            with _job_lock:
                _job["running"] = False
                _job["finished"] = ledger.now()

    # copy_context: keep the caller's tenant binding (app/tenancy.py) inside the worker thread
    t = threading.Thread(target=contextvars.copy_context().run, args=(_worker,), name="recurring-backfill", daemon=True)
    t.start()
    return True


def start_first_backfill(log: Callable[[str], Any] = print) -> bool:
    """Start one-time initial backfill if recurring_backfill_v1 is not yet done. Never raises."""
    try:
        with db.tx() as con:
            if db.setting(con, "recurring_backfill_v1") == "done":
                return False
        return start_backfill(force=False, log=log)
    except Exception as exc:
        try:
            log(f"recurring.start_first_backfill skipped: {type(exc).__name__}: {exc}")
        except Exception:
            pass
        return False
