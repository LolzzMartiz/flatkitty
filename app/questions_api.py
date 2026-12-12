"""Questions queue endpoints (app/questions.py). `access` decides who may call: in the personal app the owner's
session, or the host machine itself (a local dashboard reads and answers from 127.0.0.1); in the SaaS build the household owner."""
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from . import db, questions


class AnswerIn(BaseModel):
    option: str
    value: float | None = None


def make_router(access: Callable[..., Any]) -> APIRouter:
    router = APIRouter()

    @router.get("/api/questions")
    def list_questions(status: str = "open", _=Depends(access)):
        if status not in ("open", "answered", "dismissed"):
            raise HTTPException(400, "bad status")
        with db.tx() as con:
            return {"open": questions.counts(con)["open"], "questions": questions.list_questions(con, status)}

    @router.post("/api/questions/{qid}/answer")
    def answer_question(qid: int, body: AnswerIn, _=Depends(access)):
        try:
            with db.tx() as con:
                return questions.answer(con, qid, body.option, body.value)
        except LookupError:
            raise HTTPException(404, "Not found") from None
        except questions.AnswerError as e:
            raise HTTPException(400, str(e)) from None

    return router
