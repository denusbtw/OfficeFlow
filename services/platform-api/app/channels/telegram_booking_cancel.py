"""Private consent for cancelling a single *own* future standalone internal reservation.

The model selects only a row number. No generic methods, query paths, tokens or user sessions.
Grant lifecycle and shared AI action decision remain independent of RSVP schema/state.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    delete,
    or_,
    select,
    update,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core import audit
from app.core import telegram_ai_channel as channel
from app.core import telegram_callbacks as callbacks
from app.core.clock import local_period
from app.core.config import get_settings
from app.core.db import Base, session_factory
from app.core.errors import AppError
from app.core.org_service import access_snapshot
from app.core.permissions import Perm
from app.core.telegram_models import TelegramAccount, TelegramUpdate
from app.core.telegram_profile_grants import Actor, Scope
from app.modules.booking import service

KIND = "telegram_own_booking_cancel_v1"
PREFIX = "acb:"
_BUTTON = re.compile(r"acb:[A-Za-z0-9_-]{32}")
DOMAIN = b"officeflow:telegram-private-booking-cancel:v1\n"
TTL = timedelta(minutes=4)


class CancelGrant(Base):
    __tablename__ = "telegram_ai_booking_cancel_grants"
    __table_args__ = (
        CheckConstraint(
            "status IN ('CREATED','PRESENTED','EXECUTED','CANCELLED','STALE')", name="state"
        ),
        {"schema": "integration"},
    )
    action_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.telegram_accounts.id", ondelete="CASCADE")
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id", ondelete="CASCADE"))
    profile_epoch: Mapped[int] = mapped_column(BigInteger)
    booking_id: Mapped[uuid.UUID]
    booking_version: Mapped[int]
    resource_id: Mapped[uuid.UUID]
    display_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    digest: Mapped[str] = mapped_column(String(64))
    yes: Mapped[str] = mapped_column(String(64), unique=True)
    no: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(10))
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_report_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@dataclass(frozen=True)
class Intent:
    action_id: uuid.UUID
    account_id: uuid.UUID
    user_id: uuid.UUID
    organization_id: uuid.UUID
    profile_epoch: int
    booking_id: uuid.UUID
    booking_version: int
    resource_id: uuid.UUID
    display_hash: str
    expires_at: datetime

    def wire(self):
        return {
            **asdict(self),
            "kind": KIND,
            "expires_at": self.expires_at.astimezone(UTC).isoformat(),
        }

    def digest(self):
        return _digest(self.wire())


def _digest(obj):
    return hashlib.sha256(
        json.dumps(
            obj, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False
        ).encode()
    ).hexdigest()


def _token(t):
    return hashlib.sha256(t.encode("ascii")).hexdigest()


def _intent(row):
    return Intent(**{k: getattr(row, k) for k in Intent.__dataclass_fields__})


def configured():
    return (
        os.getenv("OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_ENABLED", "").lower() == "true"
        and len(os.getenv("OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_SECRET", "").encode()) >= 32
    )


def _ctx(db, tg_id):
    # Holds the stable per-chat profile lock through the domain commit.
    person = callbacks.linked(db, tg_id)
    if person is None:
        return None
    account, owner = person
    ctx = callbacks.private_context(db, account, owner, "booking")
    if ctx is None or not all(
        ctx.has(perm, ctx.membership.department_id)
        for perm in (Perm.AI_USE_TOOLS, Perm.BOOKINGS_CREATE)
    ):
        return None
    epoch = db.get_one(Scope, account.id).epoch
    return Actor(account.id, owner.id, ctx.org_id, epoch), ctx


def _owner(a, intent, ctx):
    return (a.account_id, a.user_id, ctx.org_id, a.epoch) == (
        intent.account_id,
        intent.user_id,
        intent.organization_id,
        intent.profile_epoch,
    )


def _simple_own_booking(ctx, b, now) -> bool:
    """Do not offer bookings managed for others, event-linked, recurrent, externally synced,
    shared-capacity or underway reservations: those have consequences beyond one employee."""
    own = (
        b.organization_id == ctx.org_id
        and b.user_id == ctx.user_id
        and b.booked_for_user_id in (None, ctx.user_id)
    )
    linked = (b.event_id, b.recurrence_group_id, b.external_sync, b.external_event_id)
    return (
        own
        and b.kind == "RESERVATION"
        and b.status in ("CONFIRMED", "PENDING_APPROVAL")
        and not b.is_shared_capacity
        and all(value is None for value in linked)
        and b.checked_in_at is None
        and b.starts_at > now
    )


def _label(db, ctx, b, now, *, lock_resource=False):
    if not _simple_own_booking(ctx, b, now):
        return None
    r = service.get_resource(db, ctx, b.resource_id, lock=lock_resource)
    if r.calendar_mode != "INTERNAL" or r.calendar_connection_id is not None:
        return None
    name = " ".join("".join(c if c.isprintable() else " " for c in r.name).split())
    return {
        "resource": name or "—",
        "starts_at": b.starts_at.isoformat(),
        "ends_at": b.ends_at.isoformat(),
    }


def _current(db, ctx, i):
    b = service.get_booking(db, ctx, i.booking_id, lock=True)
    label = _label(db, ctx, b, datetime.now(UTC), lock_resource=True)
    return (
        label
        if label
        and b.version == i.booking_version
        and b.resource_id == i.resource_id
        and _digest(label) == i.display_hash
        else None
    )


def _rpc(op, actor, access, tg_id, data):
    # Only static operation paths. The AI process never receives a credential for Platform.
    if not configured() or op not in {"suggest", "stage", "decide", "settle"}:
        raise channel.PrivateAiUnavailable("Booking AI unavailable")
    return channel.post_signed(
        "telegram-booking-cancel/" + op,
        channel.card_payload(actor.account_id, tg_id, access, data),
        secret=os.environ["OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_SECRET"],
        domain=DOMAIN,
        header="X-OfficeFlow-Booking-Cancel-Signature",
        timeout=httpx.Timeout(55 if op == "suggest" else 3, connect=2),
    )


def _clarification(binding, expected, actor, deadline):
    if deadline <= datetime.now(UTC) or channel._resolve(binding)[1] != expected:
        return "SUPPRESSED"
    with session_factory().begin() as db:
        scope = _ctx(db, binding.telegram_user_id)
        if not scope or scope[0] != actor or scope[1].org_id != expected.organization_id:
            return "SUPPRESSED"
        text = (
            "Нічого не змінено. Вкажіть назву ресурсу та час одного з найближчих власних бронювань."
            if binding.locale == "uk"
            else "Nothing changed. Name the resource and time of your upcoming booking."
        )
        sent = channel.send_card(binding.chat_id, text)
    return "SENT" if sent is not None else "UNCERTAIN"


def _choices(db, ctx):
    """The caller's next bookings that the assistant may offer to cancel."""
    now = datetime.now(UTC)
    rows, _ = service.list_bookings(
        db,
        ctx,
        mine=True,
        starts_from=now,
        statuses=["CONFIRMED", "PENDING_APPROVAL"],
        limit=30,
    )
    labelled = ((b, _label(db, ctx, b, now)) for b in rows)
    return [
        (
            b.id,
            b.version,
            b.resource_id,
            label,
            local_period(b.starts_at, b.ends_at, ctx.organization.timezone),
        )
        for b, label in labelled
        if label
    ][:8]


def _card(locale, resource, period, yes, no):
    uk = locale == "uk"
    text = "\n".join(
        [
            "Скасувати лише це бронювання?" if uk else "Cancel only this booking?",
            resource,
            period,
            "Місце звільниться; його може отримати наступна людина в черзі."
            if uk
            else "This frees the slot; the next person on the waitlist may receive it.",
        ]
    )
    confirm = "Так, скасувати бронювання" if uk else "Confirm cancellation"
    keep = "Залишити бронювання" if uk else "Keep booking"
    row = [callbacks.button(confirm, PREFIX + yes), callbacks.button(keep, PREFIX + no)]
    return text, {"inline_keyboard": [row]}


def _live(db, tg_id, intent):
    """The caller's context, if the proposed cancellation is still exactly theirs to make."""
    scope = _ctx(db, tg_id)
    if not scope or not _owner(scope[0], intent, scope[1]) or not _current(db, scope[1], intent):
        return None
    return scope[1] if intent.expires_at > datetime.now(UTC) else None


def deliver(binding, question, expected, deadline):
    if (
        not configured()
        or not question
        or len(question) > 600
        or get_settings().telegram_mode != "live"
        or channel._resolve(binding)[1] != expected
    ):
        return "SUPPRESSED"
    tg_id = binding.telegram_user_id
    with session_factory().begin() as db:
        scope = _ctx(db, tg_id)
        if not scope:
            return "SUPPRESSED"
        actor, ctx = scope
        if (actor.account_id, actor.user_id, ctx.org_id) != (
            binding.account_id,
            expected.user_id,
            expected.organization_id,
        ):
            return "SUPPRESSED"
        access = access_snapshot(db, ctx)
        choices = _choices(db, ctx)
    if not choices:
        return _clarification(binding, expected, actor, deadline)
    visible = {"question": question, "bookings": [label for _, _, _, label, _ in choices]}
    index = _rpc("suggest", actor, access, tg_id, {"question": visible}).get("booking_index")
    if type(index) is not int or not 1 <= index <= len(choices):
        return _clarification(binding, expected, actor, deadline)
    if channel._resolve(binding)[1] != expected:
        return "SUPPRESSED"
    bid, version, resource_id, label, period = choices[index - 1]
    intent = Intent(
        action_id=uuid.uuid4(),
        account_id=actor.account_id,
        user_id=actor.user_id,
        organization_id=expected.organization_id,
        profile_epoch=actor.epoch,
        booking_id=bid,
        booking_version=version,
        resource_id=resource_id,
        display_hash=_digest(label),
        expires_at=min(deadline, datetime.now(UTC) + TTL),
    )
    staged = _rpc("stage", actor, access, tg_id, {"action": intent.wire()})
    if staged.get("proposal_hash") != intent.digest():
        return "SUPPRESSED"
    yes, no = (secrets.token_urlsafe(24) for _ in range(2))
    with session_factory().begin() as db:
        ctx = _live(db, tg_id, intent)
        if ctx is None:
            return "SUPPRESSED"
        db.add(
            CancelGrant(
                **asdict(intent),
                digest=intent.digest(),
                yes=_token(yes),
                no=_token(no),
                status="CREATED",
            )
        )
        audit.record_by(
            db, ctx, "telegram.ai.booking_cancel.proposed", "ai_action", intent.action_id
        )
    text, markup = _card(binding.locale, label["resource"], period, yes, no)
    # Hold the profile lock throughout the one outbound private send. No retries.
    with session_factory().begin() as db:
        if _live(db, tg_id, intent) is None:
            return "SUPPRESSED"
        grant = db.get_one(CancelGrant, intent.action_id, with_for_update=True)
        message_id = channel.send_card(tg_id, text, markup)
        if message_id is None:
            return "UNCERTAIN"
        grant.message_id, grant.status = message_id, "PRESENTED"
    return "SENT"


def _pressed_grant(db, pressed, actor, ctx, token):
    return db.scalar(
        select(CancelGrant)
        .where(
            CancelGrant.account_id == actor.account_id,
            CancelGrant.profile_epoch == actor.epoch,
            CancelGrant.organization_id == ctx.org_id,
            CancelGrant.user_id == ctx.user_id,
            CancelGrant.message_id == pressed.message_id,
            CancelGrant.status == "PRESENTED",
            or_(CancelGrant.yes == token, CancelGrant.no == token),
        )
        .with_for_update()
    )


def _fresh_update(db, uid) -> bool:
    row = db.get(TelegramUpdate, uid) if type(uid) is int and uid >= 0 else None
    return row is not None and row.received_at >= datetime.now(UTC) - timedelta(seconds=90)


def handle(db, callback, uid):
    pressed = callbacks.parse(callback)
    if (
        pressed is None
        or not pressed.declared_human
        or pressed.message_id is None
        or not _BUTTON.fullmatch(pressed.data)
        or not configured()
        or not _fresh_update(db, uid)
    ):
        return "ignored"
    scope = _ctx(db, pressed.tg_id)
    if not scope:
        return "ignored"
    actor, ctx = scope
    token = _token(pressed.data[len(PREFIX) :])
    grant = _pressed_grant(db, pressed, actor, ctx, token)
    if grant is None:
        return "ignored"
    intent = _intent(grant)
    confirmed = hmac.compare_digest(grant.yes, token)
    outcome = _decide(db, pressed.tg_id, intent, grant.digest, confirmed)
    if outcome is None:
        return "not_confirmed"
    grant.status = outcome
    audit.record_by(
        db, ctx, "telegram.ai.booking_cancel." + outcome.lower(), "ai_action", intent.action_id
    )
    return {
        "EXECUTED": "ai_booking_cancelled",
        "CANCELLED": "ai_booking_kept",
        "STALE": "stale",
    }[outcome]


def _decide(db, tg_id, intent, digest, confirmed) -> str | None:
    """The final state of the card, or None if the AI service did not record the decision:
    the card then stays open."""

    def live():
        # A refusal only needs the same person; a confirmation needs the same booking too.
        scope = _ctx(db, tg_id)
        if not scope or not _owner(scope[0], intent, scope[1]):
            return None
        try:
            if confirmed and not _current(db, scope[1], intent):
                return None
        except AppError:
            return None
        return scope if intent.expires_at > datetime.now(UTC) else None

    scope = live() if digest == intent.digest() else None
    if scope is None:
        return "STALE"
    decision = "confirm" if confirmed else "cancel"
    try:
        receipt = _rpc(
            "decide",
            scope[0],
            access_snapshot(db, scope[1]),
            tg_id,
            {"action": intent.wire(), "decision": decision},
        )
    except channel.PrivateAiUnavailable:
        return None
    if receipt != {
        "action_id": str(intent.action_id),
        "actor_account_id": str(intent.account_id),
        "proposal_hash": intent.digest(),
        "decision": decision,
    }:
        return None
    # The profile lock is still held. Re-read the account, role assignments and module
    # state after the internal receipt request, immediately before a domain write.
    db.expire_all()
    scope = live()
    if scope is None:
        return "STALE"
    if not confirmed:
        return "CANCELLED"
    try:
        with db.begin_nested():
            service.cancel_booking(
                db, scope[1], intent.booking_id, if_match_version=intent.booking_version
            )
    except AppError:
        return "STALE"
    return "EXECUTED"


def reconcile_one():
    if not configured():
        return False
    now = datetime.now(UTC)
    with session_factory().begin() as db:
        db.execute(
            update(CancelGrant)
            .where(CancelGrant.status.in_(("CREATED", "PRESENTED")), CancelGrant.expires_at <= now)
            .values(status="STALE")
        )
        db.execute(delete(CancelGrant).where(CancelGrant.expires_at < now - timedelta(days=1)))
        g = db.scalar(
            select(CancelGrant)
            .where(
                CancelGrant.status.in_(("EXECUTED", "CANCELLED", "STALE")),
                CancelGrant.reported_at.is_(None),
                or_(CancelGrant.next_report_at.is_(None), CancelGrant.next_report_at <= now),
            )
            .order_by(CancelGrant.expires_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if not g:
            return False
        i = _intent(g)
        status = g.status
        g.next_report_at = now + timedelta(minutes=2)
        acc = db.get(TelegramAccount, g.account_id)
        if not acc:
            return False
        tg_id = acc.telegram_user_id
    with session_factory().begin() as db:
        scope = _ctx(db, tg_id)
        if not scope:
            return False
        a, ctx = scope
        if not _owner(a, i, ctx):
            return False
        response = _rpc(
            "settle", a, access_snapshot(db, ctx), tg_id, {"action": i.wire(), "outcome": status}
        )
        if response != {"action_id": str(i.action_id), "outcome": status}:
            return False
        db.execute(
            update(CancelGrant)
            .where(CancelGrant.action_id == i.action_id, CancelGrant.status == status)
            .values(reported_at=now)
        )
    return True
