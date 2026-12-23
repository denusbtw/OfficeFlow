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

from app.core import audit, modules
from app.core.context import resolve_tenant_context
from app.core.db import Base
from app.core.errors import AppError
from app.core.models import Membership, Organization, User
from app.core.permissions import Perm
from app.modules.events import service
from app.modules.events.models import EventParticipant
from app.modules.events.schemas import RsvpChoice

Choice = Literal["ACCEPTED", "DECLINED", "TENTATIVE"]
Decision = Literal["confirm", "cancel"]
TTL = timedelta(minutes=5)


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
    from app.core import telegram_profile_grants as profiles

    st, acc = profiles.transport(db, tg_id)
    if (st and st.blocked_at is not None) or (acc and acc.blocked_at is not None):
        return None
    owner = db.get(User, acc.user_id) if acc else None
    if not acc or not owner or owner.status != "ACTIVE":
        return None
    orgs = db.scalars(
        select(Membership.organization_id)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(
            Membership.user_id == owner.id,
            Membership.kind == "MEMBER",
            Membership.status == "ACTIVE",
            Organization.status == "ACTIVE",
        )
    ).all()
    if st and (st.epoch or st.organization_id is not None):
        orgs = [org for org in orgs if org == st.organization_id]
    if len(orgs) != 1:
        return None
    ctx = resolve_tenant_context(db, owner, orgs[0])
    if not modules.is_enabled(db, ctx.org_id, "events") or not ctx.has(
        Perm.AI_USE_TOOLS, ctx.membership.department_id
    ):
        return None
    return acc, ctx


def _epoch(db, acc):
    from app.core.telegram_profile_grants import Scope

    st = db.get(Scope, acc.id)
    return st.epoch if st else 0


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
    names = {
        "ACCEPTED": ("Беру участь", "Attending"),
        "DECLINED": ("Не беру участі", "Not attending"),
        "TENTATIVE": ("Можливо", "Maybe"),
    }
    i = int(locale != "uk")
    title = " ".join("".join(c if c.isprintable() else " " for c in ev.title).split())
    text = f"{title}\n{ev.starts_at.isoformat()}\nRSVP: {names[action.choice][i]}"
    labels = (("Підтвердити", "Скасувати"), ("Confirm", "Cancel"))[i]
    return Card(
        action,
        text,
        {
            "inline_keyboard": [
                [
                    {"text": label, "callback_data": "ar:" + token}
                    for label, token in zip(labels, tokens, strict=True)
                ]
            ]
        },
    )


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


def decide(
    db: Session,
    *,
    callback: dict[str, Any],
    confirm_at_ai: Callable[[BoundAction, Decision], DecisionReceipt],
) -> str:
    """Invoke only via already verified Telegram webhook. No effect without an exact AI receipt."""
    sender = callback.get("from")
    msg = callback.get("message")
    data = callback.get("data")
    if (
        not isinstance(sender, dict)
        or sender.get("is_bot") is not False
        or not isinstance(msg, dict)
        or not isinstance(data, str)
        or not re.fullmatch(r"ar:[A-Za-z0-9_-]{32}", data)
    ):
        return "ignored"
    chat = msg.get("chat")
    tg_id = sender.get("id")
    msg_id = msg.get("message_id")
    if (
        type(tg_id) is not int
        or tg_id <= 0
        or type(msg_id) is not int
        or msg_id <= 0
        or not isinstance(chat, dict)
        or chat.get("type") != "private"
        or type(chat.get("id")) is not int
        or chat["id"] != tg_id
    ):
        return "ignored"
    current = _ctx(db, tg_id)
    if not current:
        return "ignored"
    acc, ctx = current
    hashed = _hash(data[3:])
    g = db.scalar(
        select(RsvpGrant)
        .where(
            RsvpGrant.account_id == acc.id,
            RsvpGrant.organization_id == ctx.org_id,
            RsvpGrant.user_id == ctx.user_id,
            RsvpGrant.message_id == msg_id,
            (RsvpGrant.confirm_hash == hashed) | (RsvpGrant.cancel_hash == hashed),
        )
        .with_for_update()
    )
    if not g or g.status != "PRESENTED" or g.profile_epoch != _epoch(db, acc):
        return "ignored"
    action = BoundAction(
        g.action_id,
        g.account_id,
        g.organization_id,
        g.user_id,
        g.event_id,
        g.event_version,
        g.participant_revision,
        g.choice,
        g.expires_at,
    )
    decision: Decision = "confirm" if hmac.compare_digest(hashed, g.confirm_hash) else "cancel"

    def stale():
        g.status = "STALE"
        audit.record_by(db, ctx, "telegram.ai.rsvp.stale", "ai_action", g.action_id)
        return "stale"

    if g.expires_at <= datetime.now(UTC) or not hmac.compare_digest(action.digest, g.proposal_hash):
        return stale()
    if decision == "confirm":
        try:
            ev = service.get_visible(db, ctx, action.event_id, lock=True)
        except AppError:
            return stale()
        if ev.version != action.event_version or _snap(db, ctx, ev) != action.participant_revision:
            return stale()
    receipt = confirm_at_ai(action, decision)
    if receipt != DecisionReceipt(action.action_id, action.digest, acc.id, decision):
        return "not_confirmed"
    if g.expires_at <= datetime.now(UTC):
        return stale()
    if decision == "confirm":
        try:
            with db.begin_nested():
                service.rsvp(db, ctx, action.event_id, RsvpChoice(action.choice), waitlist=False)
        except AppError:
            return stale()
    g.status = "EXECUTED" if decision == "confirm" else "CANCELLED"
    audit.record_by(db, ctx, "telegram.ai.rsvp." + g.status.lower(), "ai_action", g.action_id)
    return g.status.lower()
