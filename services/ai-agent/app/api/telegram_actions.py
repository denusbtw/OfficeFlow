"""Internal channels for one confirmed action each: own RSVP, own booking cancellation.

Every channel is enabled by its own secret and has a fixed schema per operation. No route
forwards anything to the platform.
"""

import os
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from app.agents import telegram_booking_cancel, telegram_rsvp
from app.agents import telegram_rsvp_decisions as ledger
from app.api.telegram_envelope import AccessClaim, Strict, signed_body
from app.db import get_sessionmaker
from app.errors import NotFound, ServiceUnavailable, Unauthorized, Unprocessable
from app.providers.llm import LLMError
from app.security.access import Access

MAX_AGE, MAX_SKEW = 30, 3


class Envelope(Strict):
    issued_at: int
    account_id: uuid.UUID
    telegram_user_id: int = Field(gt=0, lt=2**63)
    private_chat_id: int = Field(gt=0, lt=2**63)
    access: AccessClaim


class Suggest[Question](Envelope):
    question: Question


class Stage[Contract](Envelope):
    action: Contract


class Decide[Contract](Stage[Contract]):
    decision: Literal["confirm", "cancel"]


class Settle[Contract](Stage[Contract]):
    outcome: Literal["EXECUTED", "CANCELLED", "STALE"]


@dataclass(frozen=True)
class Channel:
    path: str
    secret_env: str
    domain: bytes
    header: str
    contract: type[ledger.TypedAction]
    schemas: dict[str, type[Envelope]]
    suggest: Callable[[Any], dict[str, Any]]

    def run(self, op: str, e: Any) -> dict[str, Any]:
        access = Access.from_platform(e.access.model_dump(mode="json"))
        if not ledger.may_use(access, self.contract):
            raise NotFound("Action unavailable")
        if op == "suggest":
            try:
                return self.suggest(e.question)
            except LLMError:
                raise ServiceUnavailable("Suggestion unavailable") from None
        with get_sessionmaker()() as db:
            if op == "settle":
                return ledger.settle(db, access, e.account_id, e.action, e.outcome)
            if op == "decide":
                return ledger.decide(db, access, e.account_id, e.action, e.decision)
            digest = ledger.persist(db, access, e.account_id, e.action)
            db.commit()
            return {"proposal_hash": digest}


def _rsvp(question: telegram_rsvp.Request) -> dict[str, Any]:
    choice = telegram_rsvp.suggest(question)
    return {"selection": choice.model_dump() if choice else None}


def _booking(question: telegram_booking_cancel.Request) -> dict[str, Any]:
    return {"booking_index": telegram_booking_cancel.suggest(question)}


CHANNELS = (
    Channel(
        path="telegram-rsvp",
        secret_env="AI_TELEGRAM_RSVP_SECRET",  # noqa: S106 - the variable's name
        domain=b"officeflow:telegram-private-rsvp:v1\n",
        header="x-officeflow-rsvp-signature",
        contract=ledger.Contract,
        schemas={
            "suggest": Suggest[telegram_rsvp.Request],
            "stage": Stage[ledger.Contract],
            "decide": Decide[ledger.Contract],
            "settle": Settle[ledger.Contract],
        },
        suggest=_rsvp,
    ),
    Channel(
        path="telegram-booking-cancel",
        secret_env="AI_TELEGRAM_BOOKING_CANCEL_SECRET",  # noqa: S106 - the variable's name
        domain=b"officeflow:telegram-private-booking-cancel:v1\n",
        header="x-officeflow-booking-cancel-signature",
        contract=ledger.BookingCancelContract,
        schemas={
            "suggest": Suggest[telegram_booking_cancel.Request],
            "stage": Stage[ledger.BookingCancelContract],
            "decide": Decide[ledger.BookingCancelContract],
            "settle": Settle[ledger.BookingCancelContract],
        },
        suggest=_booking,
    ),
)

router = APIRouter(prefix="/internal/v1", include_in_schema=False)


def _serve(channel: Channel) -> None:
    @router.post(f"/{channel.path}/{{op}}")
    async def operation(op: str, request: Request) -> dict[str, Any]:
        if op not in channel.schemas:
            raise NotFound("Action unavailable")
        raw = await signed_body(
            request,
            secret=os.getenv(channel.secret_env),
            domain=channel.domain,
            operation=op,
            header=channel.header,
        )
        try:
            e: Any = channel.schemas[op].model_validate_json(raw)
        except ValidationError:
            raise Unprocessable("Invalid channel request") from None
        now = int(time.time())
        if (
            not now - MAX_AGE <= e.issued_at <= now + MAX_SKEW
            or e.telegram_user_id != e.private_chat_id
        ):
            raise Unauthorized("Invalid channel request")
        return await run_in_threadpool(channel.run, op, e)


for _channel in CHANNELS:
    _serve(_channel)
