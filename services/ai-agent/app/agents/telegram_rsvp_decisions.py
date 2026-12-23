"""Separate, non-HTTP internal decision contract: no web sessions, broad tools or HTTP writes.

Only a trusted Telegram entry point may supply account_id and fresh Access.
The authoritative AI Action row is decided before the platform RSVP executor may proceed.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.proposal import proposal_hash
from app.agents.service import claim_pending_decision
from app.errors import Conflict, NotFound
from app.models import Action, Conversation, Run
from app.providers.llm import model_info
from app.security.access import Access

KIND: Literal["telegram_private_rsvp_v1"] = "telegram_private_rsvp_v1"


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    kind: Literal["telegram_private_rsvp_v1"] = KIND
    action_id: uuid.UUID
    account_id: uuid.UUID
    user_id: uuid.UUID
    organization_id: uuid.UUID
    event_id: uuid.UUID
    event_version: int = Field(ge=1)
    participant_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    choice: Literal["ACCEPTED", "TENTATIVE", "DECLINED"]
    expires_at: datetime

    def wire(self) -> dict:
        obj = self.model_dump(mode="json")
        obj["expires_at"] = self.expires_at.astimezone(UTC).isoformat()
        return obj


class BookingCancelContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    kind: Literal["telegram_own_booking_cancel_v1"] = "telegram_own_booking_cancel_v1"
    action_id: uuid.UUID
    account_id: uuid.UUID
    user_id: uuid.UUID
    organization_id: uuid.UUID
    profile_epoch: int = Field(ge=0)
    booking_id: uuid.UUID
    booking_version: int = Field(ge=1)
    resource_id: uuid.UUID
    display_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    expires_at: datetime

    def wire(self) -> dict:
        obj = self.model_dump(mode="json")
        obj["expires_at"] = self.expires_at.astimezone(UTC).isoformat()
        return obj


TypedAction = Contract | BookingCancelContract


def _current(access: Access, account: uuid.UUID, c: TypedAction) -> bool:
    return (
        (access.organization_id, access.user_id, account)
        == (c.organization_id, c.user_id, c.account_id)
        and access.enabled_modules is not None
        and (
            (
                "booking" in access.enabled_modules
                and access.has("bookings.create", access.department_id)
            )
            if isinstance(c, BookingCancelContract)
            else "events" in access.enabled_modules
        )
        and access.has("ai.use_tools", access.department_id)
    )


def persist(db: Session, access: Access, account: uuid.UUID, c: TypedAction) -> str:
    now = datetime.now(UTC)
    if (
        not _current(access, account, c)
        or c.expires_at.tzinfo is None
        or not now < c.expires_at <= now + timedelta(minutes=5)
    ):
        raise NotFound("Action unavailable")
    obj = c.wire()
    digest = proposal_hash(obj)
    act = db.get(Action, c.action_id)
    if act:
        if act.proposal_hash != digest or act.proposal != obj or act.status != "PENDING":
            raise Conflict("Action unavailable")
        return digest
    info = model_info()
    conv = Conversation(
        organization_id=c.organization_id,
        user_id=c.user_id,
        title="Telegram booking" if isinstance(c, BookingCancelContract) else "Telegram RSVP",
    )
    db.add(conv)
    db.flush()
    run = Run(
        organization_id=c.organization_id,
        user_id=c.user_id,
        conversation_id=conv.id,
        kind="AGENT",
        status="AWAITING_CONFIRMATION",
        intent={"channel": c.kind},
        llm_provider=info["provider"],
        llm_model=info["model"],
    )
    db.add(run)
    db.flush()
    db.add(
        Action(
            id=c.action_id,
            run_id=run.id,
            organization_id=c.organization_id,
            user_id=c.user_id,
            proposal=obj,
            proposal_hash=digest,
            expires_at=c.expires_at,
        )
    )
    db.flush()
    return digest


def decide(
    db: Session,
    access: Access,
    account: uuid.UUID,
    c: TypedAction,
    decision: Literal["confirm", "cancel"],
) -> dict:
    if decision not in ("confirm", "cancel") or not _current(access, account, c):
        raise NotFound("Action unavailable")
    obj = c.wire()
    digest = proposal_hash(obj)
    now = datetime.now(UTC)
    act = db.scalar(
        select(Action)
        .where(
            Action.id == c.action_id,
            Action.organization_id == access.organization_id,
            Action.user_id == access.user_id,
        )
        .with_for_update()
    )
    if not act or act.proposal_hash != digest or act.proposal != obj or act.expires_at <= now:
        raise NotFound("Action unavailable")
    target = "CONFIRMED" if decision == "confirm" else "REJECTED"
    if act.status != target:
        if not claim_pending_decision(
            db, act, access.user_id, digest, now, confirm=decision == "confirm"
        ):
            raise Conflict("Decision unavailable")
        run = db.get(Run, act.run_id)
        if not run:
            raise NotFound("Action unavailable")
        run.status = "EXECUTING" if decision == "confirm" else "REJECTED"
        run.updated_at = now
    # A CONFIRMED decision is not a report that the domain RSVP succeeded.
    db.commit()
    return {
        "action_id": str(c.action_id),
        "proposal_hash": digest,
        "actor_account_id": str(account),
        "decision": decision,
    }


def settle(db: Session, access: Access, account: uuid.UUID, c: TypedAction, outcome: str) -> dict:
    """Record a durable platform result after its separate domain transaction has committed."""
    if not _current(access, account, c) or outcome not in ("EXECUTED", "CANCELLED", "STALE"):
        raise NotFound("Action unavailable")
    obj = c.wire()
    act = db.scalar(
        select(Action)
        .where(
            Action.id == c.action_id,
            Action.organization_id == access.organization_id,
            Action.user_id == access.user_id,
        )
        .with_for_update()
    )
    if not act or act.proposal != obj or act.proposal_hash != proposal_hash(obj):
        raise NotFound("Action unavailable")
    required = {
        "EXECUTED": {"CONFIRMED", "EXECUTED"},
        "CANCELLED": {"REJECTED"},
        "STALE": {"PENDING", "CONFIRMED", "EXPIRED", "FAILED"},
    }
    if act.status not in required[outcome]:
        raise Conflict("Outcome unavailable")
    run = db.get(Run, act.run_id)
    if not run:
        raise NotFound("Action unavailable")
    act.status = {"EXECUTED": "EXECUTED", "CANCELLED": "REJECTED", "STALE": "FAILED"}[outcome]
    run.status = {"EXECUTED": "DONE", "CANCELLED": "REJECTED", "STALE": "FAILED"}[outcome]
    run.result = {"channel": c.kind, "outcome": outcome}
    run.updated_at = run.finished_at = datetime.now(UTC)
    db.commit()
    return {"action_id": str(c.action_id), "outcome": outcome}
