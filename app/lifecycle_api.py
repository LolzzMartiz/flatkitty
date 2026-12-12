"""Owner-only review queue for the lifecycle linker (app/lifecycle.py): events the linker would not merge on its own
(a low score, a tie, or a refund with no matching charge). Tenant-scoped like every route: db.tx() opens the
signed-in household's own database (app/tenancy.py), so one household never sees another's reviews."""
from __future__ import annotations

import json
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from . import db, lifecycle as L, lifecycle_wire


class ResolveIn(BaseModel):
    accept: bool


def _event(con, eid):
    r = con.execute("SELECT event_type, merchant, merchant_family, occurred_at, amount, order_ref, pnr, booking_ref, "
                    "source_kind FROM lifecycle_events WHERE id=?", (eid,)).fetchone()
    return dict(r) if r else None


def _candidate(con, lid):
    if not lid:
        return None
    r = con.execute("SELECT l.id, l.merchant, l.merchant_family, l.state, l.charged, l.refunded, l.opened_at, "
                    "l.expense_id, e.merchant AS expense_merchant, e.total AS expense_total FROM lifecycles l "
                    "LEFT JOIN expenses e ON e.id=l.expense_id WHERE l.id=?", (lid,)).fetchone()
    return dict(r) if r else None


def reviews(con) -> list[dict]:
    out = []
    for r in L.open_reviews(con):
        try:
            reasons = json.loads(r["reasons"] or "[]")
        except ValueError:
            reasons = []
        out.append({"id": r["id"], "score": r["score"], "reasons": [str(x) for x in reasons],
                    "created_at": r["created_at"], "event": _event(con, r["event_id"]),
                    "candidate": _candidate(con, r["candidate_id"])})
    return out


def make_router(owner_dep):
    r = APIRouter()

    @r.get("/api/lifecycle/reviews")
    def list_reviews(_=Depends(owner_dep)):
        with db.tx() as con:
            return {"reviews": reviews(con)}

    @r.post("/api/lifecycle/reviews/{rid}/resolve")
    def resolve(rid: int, body: ResolveIn, me=Depends(owner_dep)):
        actor = f"owner:{me.get('id')}"
        try:
            with db.tx() as con:
                L.ensure_schema(con)
                ev = con.execute("SELECT event_id FROM lifecycle_reviews WHERE id=?", (rid,)).fetchone()
                lid = L.resolve_review(con, rid, body.accept, actor=actor)
                if body.accept and ev and lid:
                    lifecycle_wire.after_review(con, ev["event_id"], lid)
                left = reviews(con)
        except ValueError:
            raise HTTPException(404, "no open review with that id")
        except sqlite3.Error:
            raise HTTPException(409, "could not save, try again")
        return {"ok": True, "lifecycle_id": lid, "reviews": left}

    return r
