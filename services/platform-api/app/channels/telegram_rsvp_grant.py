"""Private, narrowly scoped RSVP executor. No API route, bearer token, or AI-selected path.

Portable seam: the trusted private webhook supplies the callback and the composition
root supplies a receipt from the authoritative AI action decision, not user/model JSON.
The platform alone resolves the current principal and calls the existing RSVP service.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core import audit
from app.core import telegram_callbacks as callbacks
from app.core.clock import local_time
from app.core.db import Base
from app.core.errors import AppError
from app.core.permissions import Perm
from app.core.telegram_ai_channel import PrivateAiUnavailable
from app.core.telegram_profile_grants import Scope
from app.modules.events import service
from app.modules.events.models import EventParticipant
from app.modules.events.schemas import RsvpChoice

Choice = Literal["ACCEPTED", "DECLINED", "TENTATIVE"]
Decision = Literal["confirm", "cancel"]
TTL = timedelta(minutes=5)
_BUTTON = re.compile(r"ar:[A-Za-z0-9_-]{32}")


class RsvpGrant(Base):
    __tablename__ = "telegram_ai_rsvp_grants"
    __table_args__ = (
        CheckConstraint("choice IN ('ACCEPTED','DECLINED','TENTATIVE')", name="choice"),
        CheckConstraint(
            "status IN ('CREATED','PRESENTED','EXECUTED','CANCELLED','STALE')", name="status"
        ),
        {"schema": "integration"},
    )
    action_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id", ondelete="CASCADE")
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.telegram_accounts.id", ondelete="CASCADE")
    )
    profile_epoch: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id", ondelete="CASCADE"))
    event_id: Mapped[uuid.UUID]
    event_version: Mapped[int]
    participant_revision: Mapped[str] = mapped_column(String(64))
    choice: Mapped[Choice] = mapped_column(String(12))
    proposal_hash: Mapped[str] = mapped_column(String(64))
    confirm_hash: Mapped[str] = mapped_column(String(64), unique=True)
    cancel_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_report_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(10))


@dataclass(frozen=True)
class BoundAction:
    action_id: uuid.UUID
    account_id: uuid.UUID
    organization_id: uuid.UUID
    user_id: uuid.UUID
    event_id: uuid.UUID
    event_version: int
    participant_revision: str
    choice: Choice
    expires_at: datetime

    @property
    def digest(self) -> str:
        data = dict(kind="telegram_private_rsvp_v1", **vars(self))
        data["expires_at"] = self.expires_at.astimezone(UTC).isoformat()
        return hashlib.sha256(
            json.dumps(data, default=str, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()


@dataclass(frozen=True)
class Card:
    action: BoundAction
    text: str
    markup: dict


@dataclass(frozen=True)
class DecisionReceipt:
    action_id: uuid.UUID
    proposal_hash: str
    actor_account_id: uuid.UUID
    decision: Decision


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def _ctx(db, tg_id: int):
    person = callbacks.linked(db, tg_id)
    ctx = callbacks.private_context(db, *person, "events") if person is not None else None
    if person is None or ctx is None:
        return None
    if not ctx.has(Perm.AI_USE_TOOLS, ctx.membership.department_id):
        return None
    return person[0], ctx


def _epoch(db, acc):
    return db.get_one(Scope, acc.id).epoch


def _snap(db, ctx, ev):
    member = db.scalar(
        select(EventParticipant).where(
            EventParticipant.organization_id == ctx.org_id,
            EventParticipant.event_id == ev.id,
            EventParticipant.user_id == ctx.user_id,
        )
    )
    return _participant_revision(member)


def _participant_revision(member):
    snapshot = (
        (
            str(member.id),
            member.rsvp_status,
            member.source,
            member.responded_at.isoformat() if member.responded_at else None,
        )
        if member
        else None
    )
    return hashlib.sha256(json.dumps(snapshot, separators=(",", ":")).encode()).hexdigest()


def create(db: Session, *, tg_id: int, action: BoundAction, locale: str) -> Card | None:
    """Trusted caller supplies immutable platform facts matched to an AI action. No mutation."""
    now = datetime.now(UTC)
    if (
        type(tg_id) is not int
        or tg_id <= 0
        or action.expires_at.tzinfo is None
        or not now < action.expires_at <= now + TTL
        or action.choice not in {"ACCEPTED", "DECLINED", "TENTATIVE"}
    ):
        return None
    current = _ctx(db, tg_id)
    if not current:
        return None
    acc, ctx = current
    if (acc.id, ctx.org_id, ctx.user_id) != (
        action.account_id,
        action.organization_id,
        action.user_id,
    ):
        return None
    ev = service.get_visible(db, ctx, action.event_id, lock=True)
    if (
        ev.version != action.event_version
        or _snap(db, ctx, ev) != action.participant_revision
        or ev.status != "SCHEDULED"
        or "rsvp" not in ev.capabilities
        or (ev.registration_deadline or ev.starts_at) <= now
    ):
        return None
    if db.get(RsvpGrant, action.action_id):
        return None
    tokens = [secrets.token_urlsafe(24) for _ in range(2)]
    db.add(
        RsvpGrant(
            profile_epoch=_epoch(db, acc),
            **vars(action),
            proposal_hash=action.digest,
            confirm_hash=_hash(tokens[0]),
            cancel_hash=_hash(tokens[1]),
            status="CREATED",
        )
    )
    audit.record_by(db, ctx, "telegram.ai.rsvp.proposed", "ai_action", action.action_id)
    return _card(action, ev, tokens, locale)


_ANSWERS = {
    "ACCEPTED": ("Беру участь", "Attending"),
    "DECLINED": ("Не беру участі", "Not attending"),
    "TENTATIVE": ("Можливо", "Maybe"),
}


def _card(action: BoundAction, ev, tokens: list[str], locale: str) -> Card:
    i = int(locale != "uk")
    title = " ".join("".join(c if c.isprintable() else " " for c in ev.title).split())
    text = f"{title}\n{local_time(ev.starts_at, ev.timezone)}\nRSVP: {_ANSWERS[action.choice][i]}"
    labels = (("Підтвердити", "Скасувати"), ("Confirm", "Cancel"))[i]
    buttons = [
        callbacks.button(label, "ar:" + token) for label, token in zip(labels, tokens, strict=True)
    ]
    return Card(action, text, {"inline_keyboard": [buttons]})


def presented(db: Session, card: Card, *, chat_id: int, message_id: int) -> bool:
    """Trusted worker supplies sendMessage's actual private destination and returned ID."""
    if type(message_id) is not int or message_id <= 0:
        return False
    current = _ctx(db, chat_id)
    if not current:
        return False
    acc, ctx = current
    g = db.get(RsvpGrant, card.action.action_id, with_for_update=True)
    if (
        not g
        or (g.account_id, g.user_id, g.organization_id) != (acc.id, ctx.user_id, ctx.org_id)
        or g.profile_epoch != _epoch(db, acc)
        or g.status != "CREATED"
        or g.expires_at <= datetime.now(UTC)
        or not hmac.compare_digest(g.proposal_hash, card.action.digest)
    ):
        return False
    g.message_id, g.status = message_id, "PRESENTED"
    return True


def _pressed_grant(db, pressed, acc, ctx) -> RsvpGrant | None:
    hashed = _hash(pressed.data[3:])
    return db.scalar(
        select(RsvpGrant)
        .where(
            RsvpGrant.account_id == acc.id,
            RsvpGrant.organization_id == ctx.org_id,
            RsvpGrant.user_id == ctx.user_id,
            RsvpGrant.message_id == pressed.message_id,
            RsvpGrant.status == "PRESENTED",
            RsvpGrant.profile_epoch == _epoch(db, acc),
            (RsvpGrant.confirm_hash == hashed) | (RsvpGrant.cancel_hash == hashed),
        )
        .with_for_update()
    )


def bound_action(g: RsvpGrant) -> BoundAction:
    return BoundAction(**{name: getattr(g, name) for name in BoundAction.__dataclass_fields__})


def decide(
    db: Session,
    *,
    callback: dict[str, Any],
    confirm_at_ai: Callable[[BoundAction, Decision], DecisionReceipt],
) -> str:
    """Invoke only via already verified Telegram webhook. No effect without an exact AI receipt."""
    pressed = callbacks.parse(callback)
    if (
        pressed is None
        or not pressed.declared_human
        or pressed.message_id is None
        or not _BUTTON.fullmatch(pressed.data)
    ):
        return "ignored"
    current = _ctx(db, pressed.tg_id)
    if not current:
        return "ignored"
    acc, ctx = current
    g = _pressed_grant(db, pressed, acc, ctx)
    if g is None:
        return "ignored"
    confirmed = hmac.compare_digest(_hash(pressed.data[3:]), g.confirm_hash)
    outcome = _outcome(db, ctx, g, confirmed, confirm_at_ai)
    if outcome is None:
        return "not_confirmed"
    g.status = outcome
    audit.record_by(db, ctx, "telegram.ai.rsvp." + outcome.lower(), "ai_action", g.action_id)
    return outcome.lower()


def _outcome(db, ctx, g: RsvpGrant, confirmed: bool, confirm_at_ai) -> str | None:
    """The final state of the card, or None if the AI service did not record the decision:
    the card then stays open."""
    action = bound_action(g)
    if g.expires_at <= datetime.now(UTC) or not hmac.compare_digest(action.digest, g.proposal_hash):
        return "STALE"
    if confirmed:
        try:
            ev = service.get_visible(db, ctx, action.event_id, lock=True)
        except AppError:
            return "STALE"
        if ev.version != action.event_version or _snap(db, ctx, ev) != action.participant_revision:
            return "STALE"
    decision: Decision = "confirm" if confirmed else "cancel"
    try:
        receipt = confirm_at_ai(action, decision)
    except PrivateAiUnavailable:
        return None
    if receipt != DecisionReceipt(action.action_id, action.digest, action.account_id, decision):
        return None
    if g.expires_at <= datetime.now(UTC):
        return "STALE"
    if not confirmed:
        return "CANCELLED"
    try:
        with db.begin_nested():
            service.rsvp(db, ctx, action.event_id, RsvpChoice(action.choice), waitlist=False)
    except AppError:
        return "STALE"
    return "EXECUTED"
