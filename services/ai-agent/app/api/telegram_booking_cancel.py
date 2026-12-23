"""Private, separate credential and fixed schema for one operation: own booking cancellation."""

import os
from typing import Literal

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from app.agents import telegram_booking_cancel as model
from app.agents import telegram_rsvp_decisions as ledger
from app.api.telegram_rsvp import Envelope, verified_envelope
from app.db import get_sessionmaker
from app.errors import NotFound
from app.security.access import Access

router = APIRouter(prefix="/internal/v1/telegram-booking-cancel", include_in_schema=False)
DOMAIN = b"officeflow:telegram-private-booking-cancel:v1\n"


class Suggest(Envelope):
    question: model.Request


class Stage(Envelope):
    action: ledger.BookingCancelContract


class Decide(Stage):
    decision: Literal["confirm", "cancel"]


class Settle(Stage):
    outcome: Literal["EXECUTED", "CANCELLED", "STALE"]


def _run(e):
    rights = Access.from_platform(e.access.model_dump(mode="json"))
    if (
        not rights.has("ai.use_tools", rights.department_id)
        or not rights.has("bookings.create", rights.department_id)
        or "booking" not in (rights.enabled_modules or ())
    ):
        raise NotFound("Action unavailable")
    if isinstance(e, Suggest):
        return {"booking_index": model.suggest(e.question)}
    with get_sessionmaker()() as db:
        if isinstance(e, Settle):
            return ledger.settle(db, rights, e.account_id, e.action, e.outcome)
        if isinstance(e, Decide):
            return ledger.decide(db, rights, e.account_id, e.action, e.decision)
        h = ledger.persist(db, rights, e.account_id, e.action)
        db.commit()
        return {"proposal_hash": h}


@router.post("/{op}")
async def scoped(op: str, request: Request):
    schemas: dict[str, type[Envelope]] = {
        "suggest": Suggest,
        "stage": Stage,
        "decide": Decide,
        "settle": Settle,
    }
    env = await verified_envelope(
        request,
        op,
        schemas.get(op),
        os.getenv("AI_TELEGRAM_BOOKING_CANCEL_SECRET", ""),
        DOMAIN,
        "x-officeflow-booking-cancel-signature",
    )
    return await run_in_threadpool(_run, env)
