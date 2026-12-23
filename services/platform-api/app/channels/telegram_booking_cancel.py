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
import time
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

from app.core import audit, modules, telegram
from app.core import telegram_ai_channel as channel
from app.core.api_org import _access
from app.core.config import get_settings
from app.core.db import Base, session_factory
from app.core.errors import AppError
from app.core.models import Membership, Organization, User
from app.core.permissions import Perm
from app.modules.booking import service

KIND = "telegram_own_booking_cancel_v1"
PREFIX = "acb:"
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
    # 0023 is a hard dependency. Hold its stable per-chat lock through domain commit.
    from app.core import telegram_profile_grants as profiles

    actor = profiles.actor(db, tg_id)
    owner = db.get(User, actor.user_id, populate_existing=True)
    if not owner or owner.status != "ACTIVE":
        return None
    org = actor.org_id
    if org is None:
        orgs = db.scalars(
            select(Membership.organization_id)
            .join(Organization, Organization.id == Membership.organization_id)
            .where(
                Membership.user_id == actor.user_id,
                Membership.kind == "MEMBER",
                Membership.status == "ACTIVE",
                Organization.status == "ACTIVE",
            )
        ).all()
        if actor.epoch or len(orgs) != 1:
            return None
        org = orgs[0]
    ctx = profiles.eligible_context(db, owner, org)
    if (
        not modules.is_enabled(db, ctx.org_id, "booking")
        or not ctx.has(Perm.AI_USE_TOOLS, ctx.membership.department_id)
        or not ctx.has(Perm.BOOKINGS_CREATE, ctx.membership.department_id)
    ):
        return None
    return actor, ctx


def _owner(a, intent, ctx):
    return (a.account_id, a.user_id, ctx.org_id, a.epoch) == (
        intent.account_id,
        intent.user_id,
        intent.organization_id,
        intent.profile_epoch,
    )


def _label(db, ctx, b, now, *, lock_resource=False):
    # Do not offer bookings managed for others, event-linked, recurrent, externally synced,
    # shared-capacity or underway reservations: those have consequences beyond one employee.
    if not (
        b.organization_id == ctx.org_id
        and b.user_id == ctx.user_id
        and b.booked_for_user_id in (None, ctx.user_id)
        and b.kind == "RESERVATION"
        and b.status in ("CONFIRMED", "PENDING_APPROVAL")
        and b.event_id is None
        and b.recurrence_group_id is None
        and not b.is_shared_capacity
        and b.checked_in_at is None
        and b.external_sync is None
        and b.external_event_id is None
        and b.starts_at > now
    ):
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


def _rpc(op, actor, ctx_access, tg_id, data):
    # Only static operation paths. The AI process never receives a credential for Platform.
    if not configured() or op not in {"suggest", "stage", "decide", "settle"}:
        raise channel.PrivateAiUnavailable("Booking AI unavailable")
    raw = json.dumps(
        {
            "issued_at": int(time.time()),
            "account_id": str(actor.account_id),
            "telegram_user_id": tg_id,
            "private_chat_id": tg_id,
            "access": ctx_access,
            **data,
        },
        default=str,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode()
    if len(raw) > 32768:
        raise channel.PrivateAiUnavailable("Booking AI unavailable")
    sig = hmac.new(
        os.environ["OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_SECRET"].encode(),
        DOMAIN + op.encode() + b"\n" + raw,
        hashlib.sha256,
    ).hexdigest()
    try:
        with httpx.Client(
            timeout=httpx.Timeout(55 if op == "suggest" else 3, connect=2),
            follow_redirects=False,
            trust_env=False,
        ) as c:
            r = c.post(
                channel._config().base_url + "/internal/v1/telegram-booking-cancel/" + op,
                content=raw,
                headers={
                    "Content-Type": "application/json",
                    "X-OfficeFlow-Booking-Cancel-Signature": sig,
                },
            )
        if r.status_code != 200 or len(r.content) > 2048:
            raise ValueError
        return r.json()
    except (ValueError, httpx.HTTPError):
        raise channel.PrivateAiUnavailable("Booking AI unavailable") from None


def _clarification(binding, expected, actor, deadline):
    if deadline <= datetime.now(UTC) or channel._resolve(binding)[1] != expected:
        return "SUPPRESSED"
    with session_factory().begin() as db:
        scope = _ctx(db, binding.telegram_user_id)
        if not scope or scope[0] != actor or scope[1].org_id != expected.organization_id:
            return "SUPPRESSED"
        txt = (
            "Нічого не змінено. Вкажіть назву ресурсу та час одного з найближчих власних бронювань."
            if binding.locale == "uk"
            else "Nothing changed. Name the resource and time of your upcoming booking."
        )
        with httpx.Client(timeout=6, follow_redirects=False, trust_env=False) as c:
            sent, _, _ = telegram._send(
                c, telegram.TelegramMessage(kind="REPLY", chat_id=binding.chat_id, text=txt)
            )
    return "SENT" if sent == "sent" else "UNCERTAIN"


def deliver(binding, question, expected, deadline):
    if (
        not configured()
        or not question
        or len(question) > 600
        or get_settings().telegram_mode != "live"
    ):
        return "SUPPRESSED"
    if channel._resolve(binding)[1] != expected:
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
        access = _access(db, ctx)
        now = datetime.now(UTC)
        rows, _ = service.list_bookings(
            db,
            ctx,
            mine=True,
            starts_from=now,
            statuses=["CONFIRMED", "PENDING_APPROVAL"],
            limit=30,
        )
        choices = [
            (b.id, b.version, b.resource_id, label)
            for b in rows
            if (label := _label(db, ctx, b, now))
        ][:8]
    if not choices:
        return _clarification(binding, expected, actor, deadline)
    index = _rpc(
        "suggest",
        actor,
        access,
        tg_id,
        {"question": {"question": question, "bookings": [i[3] for i in choices]}},
    ).get("booking_index")
    if type(index) is not int or not 1 <= index <= len(choices):
        return _clarification(binding, expected, actor, deadline)
    if channel._resolve(binding)[1] != expected:
        return "SUPPRESSED"
    bid, ver, rid, label = choices[index - 1]
    i = Intent(
        uuid.uuid4(),
        actor.account_id,
        actor.user_id,
        expected.organization_id,
        actor.epoch,
        bid,
        ver,
        rid,
        _digest(label),
        min(deadline, datetime.now(UTC) + TTL),
    )
    if i.expires_at <= datetime.now(UTC):
        return "SUPPRESSED"
    if _rpc("stage", actor, access, tg_id, {"action": i.wire()}).get("proposal_hash") != i.digest():
        return "SUPPRESSED"
    yes, no = (secrets.token_urlsafe(24) for _ in range(2))
    with session_factory().begin() as db:
        scope = _ctx(db, tg_id)
        if not scope:
            return "SUPPRESSED"
        a, ctx = scope
        if not _owner(a, i, ctx) or not _current(db, ctx, i):
            return "SUPPRESSED"
        db.add(
            CancelGrant(
                **asdict(i), digest=i.digest(), yes=_token(yes), no=_token(no), status="CREATED"
            )
        )
        audit.record_by(db, ctx, "telegram.ai.booking_cancel.proposed", "ai_action", i.action_id)
    uk = binding.locale == "uk"
    lines = [
        "Скасувати лише це бронювання?" if uk else "Cancel only this booking?",
        label["resource"],
        label["starts_at"] + " — " + label["ends_at"],
    ]
    lines.append(
        "Місце звільниться; його може отримати наступна людина в черзі."
        if uk
        else "This frees the slot; the next person on the waitlist may receive it."
    )
    markup = {
        "inline_keyboard": [
            [
                {
                    "text": "Так, скасувати бронювання" if uk else "Confirm cancellation",
                    "callback_data": PREFIX + yes,
                },
                {
                    "text": "Залишити бронювання" if uk else "Keep booking",
                    "callback_data": PREFIX + no,
                },
            ]
        ]
    }
    # Lock 0023's stable profile throughout the one outbound private send. No retries.
    with session_factory().begin() as db:
        scope = _ctx(db, tg_id)
        if not scope:
            return "SUPPRESSED"
        a, ctx = scope
        if not _owner(a, i, ctx) or not _current(db, ctx, i) or i.expires_at <= datetime.now(UTC):
            return "SUPPRESSED"
        g = db.get(CancelGrant, i.action_id, with_for_update=True)
        result = {}

        def capture(r):
            r.read()
            try:
                m = r.json()["result"]
                if (
                    r.status_code == 200
                    and m["chat"]["type"] == "private"
                    and m["chat"]["id"] == tg_id
                    and type(m["message_id"]) is int
                    and m["message_id"] > 0
                ):
                    result["id"] = m["message_id"]
            except (ValueError, KeyError, TypeError):
                pass

        with httpx.Client(
            timeout=8, follow_redirects=False, trust_env=False, event_hooks={"response": [capture]}
        ) as c:
            sent, _, _ = telegram._send(
                c,
                telegram.TelegramMessage(
                    kind="REPLY", chat_id=tg_id, text="\n".join(lines), reply_markup=markup
                ),
            )
        if sent != "sent" or "id" not in result:
            return "UNCERTAIN"
        g.message_id = result["id"]
        g.status = "PRESENTED"
    return "SENT"


def handle(db, callback, uid):
    if not configured() or type(uid) is not int or uid < 0:
        return "ignored"
    update = db.get(telegram.TelegramUpdate, uid)
    if not update or update.received_at < datetime.now(UTC) - timedelta(seconds=90):
        return "ignored"
    sender = callback.get("from")
    m = callback.get("message")
    tok = callback.get("data")
    if (
        not isinstance(sender, dict)
        or sender.get("is_bot") is not False
        or not isinstance(m, dict)
        or not isinstance(tok, str)
        or not re.fullmatch(r"acb:[A-Za-z0-9_-]{32}", tok)
    ):
        return "ignored"
    tg_id = sender.get("id")
    msg = m.get("message_id")
    chat = m.get("chat")
    if (
        type(tg_id) is not int
        or tg_id <= 0
        or type(msg) is not int
        or msg <= 0
        or not isinstance(chat, dict)
        or chat.get("type") != "private"
        or type(chat.get("id")) is not int
        or chat["id"] != tg_id
    ):
        return "ignored"
    try:
        scope = _ctx(db, tg_id)
    except AppError:
        return "ignored"
    if not scope:
        return "ignored"
    a, ctx = scope
    token = _token(tok[len(PREFIX) :])
    g = db.scalar(
        select(CancelGrant)
        .where(
            CancelGrant.account_id == a.account_id,
            CancelGrant.profile_epoch == a.epoch,
            CancelGrant.organization_id == ctx.org_id,
            CancelGrant.user_id == ctx.user_id,
            CancelGrant.message_id == msg,
            or_(CancelGrant.yes == token, CancelGrant.no == token),
        )
        .with_for_update()
    )
    if not g or g.status != "PRESENTED":
        return "ignored"
    i = _intent(g)
    decision = "confirm" if hmac.compare_digest(g.yes, token) else "cancel"

    def stale():
        g.status = "STALE"
        audit.record_by(db, ctx, "telegram.ai.booking_cancel.stale", "ai_action", i.action_id)
        return "stale"

    if not _owner(a, i, ctx) or g.digest != i.digest() or i.expires_at <= datetime.now(UTC):
        return stale()
    if decision == "confirm":
        try:
            if not _current(db, ctx, i):
                return stale()
        except AppError:
            return stale()
    receipt = _rpc("decide", a, _access(db, ctx), tg_id, {"action": i.wire(), "decision": decision})
    if receipt != {
        "action_id": str(i.action_id),
        "actor_account_id": str(i.account_id),
        "proposal_hash": i.digest(),
        "decision": decision,
    }:
        return "not_confirmed"
    if i.expires_at <= datetime.now(UTC):
        return stale()
    # The profile lock is still held. Re-read the account, role assignments and module
    # state after the internal receipt request, immediately before a domain write.
    db.expire_all()
    user = db.get(User, i.user_id, populate_existing=True)
    if user is None or user.status != "ACTIVE":
        return stale()
    from app.core import telegram_profile_grants as profiles

    try:
        ctx = profiles.eligible_context(db, user, i.organization_id)
    except AppError:
        return stale()
    if (
        not modules.is_enabled(db, ctx.org_id, "booking")
        or not ctx.has(Perm.AI_USE_TOOLS, ctx.membership.department_id)
        or not ctx.has(Perm.BOOKINGS_CREATE, ctx.membership.department_id)
    ):
        return stale()
    if decision == "confirm":
        try:
            with db.begin_nested():
                service.cancel_booking(db, ctx, i.booking_id, if_match_version=i.booking_version)
        except AppError:
            return stale()
    g.status = "EXECUTED" if decision == "confirm" else "CANCELLED"
    audit.record_by(
        db, ctx, "telegram.ai.booking_cancel." + g.status.lower(), "ai_action", i.action_id
    )
    return "ai_booking_cancelled" if decision == "confirm" else "ai_booking_kept"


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
        acc = db.get(telegram.TelegramAccount, g.account_id)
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
            "settle", a, _access(db, ctx), tg_id, {"action": i.wire(), "outcome": status}
        )
        if response != {"action_id": str(i.action_id), "outcome": status}:
            return False
        db.execute(
            update(CancelGrant)
            .where(CancelGrant.action_id == i.action_id, CancelGrant.status == status)
            .values(reported_at=now)
        )
    return True
