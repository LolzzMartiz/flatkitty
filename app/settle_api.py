"""Recordable settle-up and the money change history (D9). The settle-up plan proposes transfers between
any two people; a plan row marked as paid is booked as a payment from its payer to its receiver, so the plan clears
and every balance moves by the amount. Amounts in the API are rupees; the ledger keeps paise."""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import db, ledger


class PlanPaymentIn(BaseModel):
    from_id: int
    to_id: int
    amount: float = Field(gt=0, le=100_000_000, allow_inf_nan=False)  # rupees; at most the plan row (part payments ok)
    paid_on: date | None = None  # default today (India time)
    note: str = ""
    client_key: str | None = None  # D10: a retried tap returns the first payment


def make_router(owner_dep):
    r = APIRouter()

    def _replay(body, request, **_):
        key = (body.client_key or request.headers.get("idempotency-key") or "").strip()[:100] or None
        if not key:
            return None
        with db.tx() as con:
            hit = con.execute("SELECT id FROM payments WHERE client_key=?", (key,)).fetchone()
            return {**ledger.settle_up(con), "payment_id": hit[0], "duplicate": True} if hit else None

    @r.post("/api/settle-up/record")
    @db.on_key_race(_replay)
    def record_plan_payment(body: PlanPaymentIn, request: Request, me=Depends(owner_dep)):
        key = (body.client_key or request.headers.get("idempotency-key") or "").strip()[:100] or None
        amount = db.rupees_to_paise(body.amount)
        paid_on = (body.paid_on.isoformat() if body.paid_on else ledger.now()[:10])
        with db.tx() as con:
            if key:
                hit = con.execute("SELECT id FROM payments WHERE client_key=?", (key,)).fetchone()
                if hit:
                    return {**ledger.settle_up(con), "payment_id": hit[0], "duplicate": True}
            plan = ledger.settle_up(con)["plan"]
            row = next((t for t in plan if t["from"] == body.from_id and t["to"] == body.to_id), None)
            if not row:
                raise HTTPException(409, "That payment isn't in the settle-up plan any more. Refresh and try again.")
            if amount > row["amount"]:
                raise HTTPException(409, "That's more than the plan says is owed")
            try:
                pid, _ = ledger.record_payment(con, body.from_id, body.to_id, amount, paid_on,
                                               body.note or "Settle up", key, me["id"])
            except ValueError as e:
                raise HTTPException(400, str(e))
            from . import money  # late import: money imports ledger
            money.link_payment_to_credit(con, pid)  # its bank credit is the same money
            return {**ledger.settle_up(con), "payment_id": pid, "duplicate": False}

    @r.get("/api/changes")
    def changes(entity: str | None = None, entity_id: int | None = None, limit: int = 200, _=Depends(owner_dep)):
        if entity not in (None, "expense", "payment"):
            raise HTTPException(400, "entity must be expense or payment")
        with db.tx() as con:
            return {"changes": ledger.history(con, entity, entity_id, max(1, min(limit, 1000)))}

    return r
