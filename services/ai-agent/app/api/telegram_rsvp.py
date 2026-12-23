"""Narrow, operator-enabled internal RPC. No routes forward requests to the platform."""

import hashlib
import hmac
import os
import re
import time
import uuid
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from app.agents import telegram_rsvp as model
from app.agents import telegram_rsvp_decisions as ledger
from app.api.telegram_read import AccessClaim
from app.db import get_sessionmaker
from app.errors import NotFound, Unauthorized, Unprocessable
from app.security.access import Access

router = APIRouter(prefix="/internal/v1/telegram-rsvp", include_in_schema=False)
DOMAIN = b"officeflow:telegram-private-rsvp:v1\n"


class Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    issued_at: int
    account_id: uuid.UUID
    telegram_user_id: int = Field(gt=0, lt=2**63)
    private_chat_id: int = Field(gt=0, lt=2**63)
    access: AccessClaim


class Suggest(Envelope):
    question: model.Request


class Stage(Envelope):
    action: ledger.Contract


class Decide(Stage):
    decision: Literal["confirm", "cancel"]


class Settle(Stage):
    outcome: Literal["EXECUTED", "CANCELLED", "STALE"]


def _run(e):
    rights = Access.from_platform(e.access.model_dump(mode="json"))
    if not rights.has("ai.use_tools", rights.department_id) or "events" not in (
        rights.enabled_modules or ()
    ):
        raise NotFound("Action unavailable")
    if isinstance(e, Suggest):
        choice = model.suggest(e.question)
        return {"selection": choice.model_dump() if choice else None}
    with get_sessionmaker()() as db:
        if isinstance(e, Settle):
            return ledger.settle(db, rights, e.account_id, e.action, e.outcome)
        if isinstance(e, Decide):
            return ledger.decide(db, rights, e.account_id, e.action, e.decision)
        result = ledger.persist(db, rights, e.account_id, e.action)
        db.commit()
        return {"proposal_hash": result}


@router.post("/{op}")
async def scoped_operation(op: str, request: Request):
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
        os.getenv("AI_TELEGRAM_RSVP_SECRET", ""),
        DOMAIN,
        "x-officeflow-rsvp-signature",
    )
    return await run_in_threadpool(_run, env)


async def verified_envelope(
    request: Request,
    op: str,
    schema: type[Envelope] | None,
    secret: str,
    domain: bytes,
    header: str,
) -> Envelope:
    if not schema or len(secret.encode()) < 32:
        raise NotFound("Action unavailable")
    if request.headers.get("cookie") or request.headers.get("authorization"):
        raise Unauthorized("Invalid channel request")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 32768:
            raise Unprocessable("Invalid channel request")
        raw.extend(chunk)
    signed = request.headers.get(header, "")
    if not re.fullmatch(r"[a-f0-9]{64}", signed) or not hmac.compare_digest(
        signed,
        hmac.new(secret.encode(), domain + op.encode() + b"\n" + raw, hashlib.sha256).hexdigest(),
    ):
        raise Unauthorized("Invalid channel request")
    try:
        env = schema.model_validate_json(bytes(raw))
    except ValidationError:
        raise Unprocessable("Invalid channel request") from None
    if (
        not int(time.time()) - 30 <= env.issued_at <= int(time.time()) + 3
        or env.telegram_user_id != env.private_chat_id
    ):
        raise Unauthorized("Invalid channel request")
    return env
