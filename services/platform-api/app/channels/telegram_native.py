"""Native private Telegram event actions using the same tenant and business rules."""

import base64
import hashlib
import hmac
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core import modules, telegram
from app.core.config import get_settings
from app.core.context import TenantContext, resolve_tenant_context
from app.core.errors import AppError
from app.core.l10n import T, resolve
from app.core.models import Membership, Organization, User
from app.core.money import format_minor
from app.core.permissions import Perm
from app.core.telegram_profile_grants import lookup as _profile_lookup
from app.core.telegram_profile_grants import signature_scope
from app.modules.booking import service as booking_service
from app.modules.booking.schemas import BookingCreate
from app.modules.events import service
from app.modules.events.schemas import RsvpChoice
from app.modules.finance import service as finance_service
from app.modules.food import service as food_service

TTL = 600
CHOICES = {"y": RsvpChoice.ACCEPTED, "n": RsvpChoice.DECLINED, "m": RsvpChoice.TENTATIVE}
LABELS = {
    "y": T("Confirm attendance", "Підтвердити участь"),
    "n": T("Decline", "Відмовитися"),
    "m": T("Maybe", "Можливо"),
}


def _context(db: Session, owner: User, module: str = "events") -> TenantContext | None:
    from app.core import telegram_profile_grants as profiles

    if profiles.enabled():
        acc = db.scalar(
            select(telegram.TelegramAccount).where(telegram.TelegramAccount.user_id == owner.id)
        )
        scope = db.get(profiles.Scope, acc.id) if acc else None
        if scope is not None and scope.epoch and scope.organization_id is None:
            return None
        if scope is not None and scope.organization_id is not None:
            if not modules.is_enabled(db, scope.organization_id, module):
                return None
            return profiles.eligible_context(db, owner, scope.organization_id)
    # Until native organization selection is implemented, ambiguity fails closed.
    orgs = db.scalars(
        select(Membership.organization_id)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(
            Membership.user_id == owner.id,
            Membership.status == "ACTIVE",
            Membership.kind == "MEMBER",
            Organization.status == "ACTIVE",
        )
    ).all()
    if len(orgs) != 1 or not modules.is_enabled(db, orgs[0], module):
        return None
    return resolve_tenant_context(db, owner, orgs[0])


def _signature(
    acc: telegram.TelegramAccount, org: uuid.UUID, event: str, choice: str, expires: int
) -> str:
    secret = get_settings().telegram_webhook_secret
    if secret is None:
        raise RuntimeError("Telegram webhook is not configured")
    body = (
        f"officeflow:telegram-rsvp:v1:{signature_scope(acc)}:{acc.telegram_user_id}:"
        f"{org}:{event}:{choice}:{expires}"
    )
    return hmac.new(secret.get_secret_value().encode(), body.encode(), hashlib.sha256).hexdigest()[
        :24
    ]


def _reply(
    db: Session,
    ctx: TenantContext,
    acc: telegram.TelegramAccount,
    text: str,
    markup: dict | None = None,
) -> None:
    telegram.queue(
        db,
        chat_id=acc.telegram_user_id,
        user_id=acc.user_id,
        organization_id=ctx.org_id,
        kind="REPLY",
        text=text,
        reply_markup=markup,
    )


def events_menu(db: Session, acc: telegram.TelegramAccount, owner: User, locale: str | None) -> str:
    if acc.blocked_at is not None:
        return "ignored"
    ctx = _context(db, owner)
    if ctx is None:
        telegram._reply(
            db,
            acc.telegram_user_id,
            T(
                "Choose an organization in OfficeFlow first.",
                "Спершу оберіть організацію в OfficeFlow.",
            ),
            locale,
            telegram.mini_app_markup(locale),
            user_id=acc.user_id,
        )
        return "native_org_required"
    now = datetime.now(UTC)
    events, _ = service.list_events(db, ctx, status="SCHEDULED", starts_from=now, limit=10)
    available = [
        ev
        for ev in events
        if "rsvp" in ev.capabilities and now < (ev.registration_deadline or ev.starts_at)
    ]
    if not available:
        _reply(
            db,
            ctx,
            acc,
            T(
                "No upcoming events open for RSVP.",
                "Немає майбутніх подій з відкритою реєстрацією.",
            ).render(locale),
        )
        return "native_events"
    expiry = int(now.timestamp()) + TTL
    for ev in available[:5]:
        event = base64.urlsafe_b64encode(ev.id.bytes).decode().rstrip("=")
        buttons = [
            {
                "text": label.render(locale),
                "callback_data": (
                    f"r:{event}:{choice}:{expiry}:"
                    + _signature(acc, ctx.org_id, event, choice, expiry)
                ),
            }
            for choice, label in LABELS.items()
        ]
        _reply(
            db, ctx, acc, f"{ev.title}\n{ev.starts_at.isoformat()}", {"inline_keyboard": [buttons]}
        )
    return "native_events"


def rsvp_callback(db: Session, callback: dict[str, Any]) -> str:
    sender, message = callback.get("from"), callback.get("message")
    if not isinstance(sender, dict) or not isinstance(message, dict):
        return "ignored"
    chat, data, tg_id = message.get("chat"), callback.get("data"), sender.get("id")
    if (
        not isinstance(chat, dict)
        or chat.get("type") != "private"
        or not isinstance(tg_id, int)
        or chat.get("id") != tg_id
    ):
        return "ignored"
    if not isinstance(data, str) or len(data.encode()) > 64:
        return "ignored"
    parts = data.split(":")
    if len(parts) != 5:
        return "ignored"
    prefix, event, choice, exp, sig = parts
    if (
        prefix != "r"
        or choice not in CHOICES
        or not re.fullmatch(r"[A-Za-z0-9_-]{22}", event)
        or not re.fullmatch(r"[0-9]{1,10}", exp)
        or not re.fullmatch(r"[a-f0-9]{24}", sig)
    ):
        return "ignored"
    expires, now = int(exp), int(datetime.now(UTC).timestamp())
    if not now <= expires <= now + TTL:
        return "callback_expired"
    acc = _profile_lookup(db, tg_id)
    owner = db.get(User, acc.user_id) if acc else None
    if not acc or not owner or owner.status != "ACTIVE" or acc.blocked_at is not None:
        return "ignored"
    ctx = _context(db, owner)
    if ctx is None or not hmac.compare_digest(
        sig, _signature(acc, ctx.org_id, event, choice, expires)
    ):
        return "ignored"
    claimed = db.execute(
        insert(telegram.TelegramAuthReplay)
        .values(
            digest=hashlib.sha256(("telegram-rsvp:" + data).encode()).hexdigest(),
            expires_at=datetime.fromtimestamp(expires, UTC),
        )
        .on_conflict_do_nothing()
        .returning(telegram.TelegramAuthReplay.digest)
    ).scalar()
    if claimed is None:
        return "callback_replayed"
    locale = resolve(owner.locale, sender.get("language_code"))
    try:
        event_id = uuid.UUID(bytes=base64.urlsafe_b64decode(event + "=="))
        with db.begin_nested():
            service.rsvp(db, ctx, event_id, CHOICES[choice])
    except (AppError, ValueError):
        _reply(
            db,
            ctx,
            acc,
            T(
                "The event can no longer be updated. Open OfficeFlow for details.",
                "Не вдалося оновити участь. Перевірте подію в OfficeFlow.",
            ).render(locale),
        )
        return "rsvp_rejected"
    _reply(db, ctx, acc, T("Participation updated.", "Участь оновлено.").render(locale))
    return "rsvp_updated"


# Native booking commands use the existing Booking service. Button text and signed data
# bind the displayed period, resource, account and organization; confirmation is explicit.
def _b36(n: int) -> str:
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while n:
        n, digit = divmod(n, 36)
        out = alphabet[digit] + out
    return out or "0"


def _booking_sig(acc: telegram.TelegramAccount, org: uuid.UUID, data: str) -> str:
    key = get_settings().telegram_webhook_secret
    if key is None:
        raise RuntimeError("Telegram webhook is not configured")
    body = (
        f"officeflow:telegram-booking:v1:{signature_scope(acc)}:{acc.telegram_user_id}:{org}:{data}"
    )
    return hmac.new(key.get_secret_value().encode(), body.encode(), hashlib.sha256).hexdigest()[:20]


def _booking_button(acc, ctx, payload, title):
    data = payload + ":" + _booking_sig(acc, ctx.org_id, payload)
    if len(data.encode()) > 64:
        raise ValueError("Callback is too long")
    return {"inline_keyboard": [[{"text": title, "callback_data": data}]]}


def booking_menu(
    db: Session,
    acc: telegram.TelegramAccount,
    owner: User,
    locale: str | None,
    arg: str | None,
    *,
    create: bool = False,
) -> str:
    if acc.blocked_at is not None:
        return "ignored"
    ctx = _context(db, owner, "booking")
    if ctx is None:
        telegram._reply(
            db,
            acc.telegram_user_id,
            T("Choose your organization in OfficeFlow.", "Оберіть організацію в OfficeFlow."),
            locale,
            telegram.mini_app_markup(locale),
            user_id=acc.user_id,
        )
        return "native_org_required"
    now = datetime.now(UTC)
    expiry = _b36(int(now.timestamp() // 60) + 10)
    if not create:
        rows, _ = booking_service.list_bookings(db, ctx, mine=True, starts_from=now, limit=30)
        rows = [
            b
            for b in rows
            if b.user_id == ctx.user_id
            and b.starts_at > now
            and b.status in ("CONFIRMED", "PENDING_APPROVAL")
        ]
        if not rows:
            _reply(
                db,
                ctx,
                acc,
                T(
                    "No future bookings to cancel.", "Немає майбутніх бронювань для скасування."
                ).render(locale),
            )
        for b in rows[:5]:
            rid = base64.urlsafe_b64encode(b.id.bytes).decode().rstrip("=")
            resource = booking_service.get_resource(db, ctx, b.resource_id)
            label = T("Confirm cancellation", "Підтвердити скасування").render(locale)
            markup = _booking_button(acc, ctx, f"c:{rid}:{_b36(b.version)}:{expiry}", label)
            _reply(
                db,
                ctx,
                acc,
                f"{resource.name}\n{b.starts_at.isoformat()} — {b.ends_at.isoformat()}",
                markup,
            )
        return "native_bookings"
    try:
        if arg is None:
            raise ValueError
        raw, duration_raw = arg.rsplit(",", 1)
        start = datetime.fromisoformat(raw)
        minutes = int(duration_raw)
        if (
            start.tzinfo is None
            or start.second
            or start.microsecond
            or not 15 <= minutes <= 120
            or not now < start <= now + timedelta(days=90)
        ):
            raise ValueError
        ctx.require(Perm.BOOKINGS_CREATE)
    except (ValueError, AppError):
        _reply(
            db,
            ctx,
            acc,
            T(
                "Use /book_room YYYY-MM-DDTHH:MM+02:00,60 (15–120 minutes).",
                "Формат: /book_room РРРР-ММ-ДДTГГ:ХХ+02:00,60 (15–120 хв).",
            ).render(locale),
        )
        return "native_booking_input"
    end = start + timedelta(minutes=minutes)
    available = booking_service.availability(db, ctx, start, end, resource_type="ROOM")
    rooms = [
        r for r, is_available, _ in available if is_available and r.max_booking_minutes >= minutes
    ]
    if not rooms:
        _reply(
            db,
            ctx,
            acc,
            T("No available rooms for that period.", "Немає вільних кімнат на цей час.").render(
                locale
            ),
        )
    for r in rooms[:5]:
        rid = base64.urlsafe_b64encode(r.id.bytes).decode().rstrip("=")
        payload = f"b:{rid}:{_b36(int(start.timestamp() // 60))}:{_b36(minutes)}:{expiry}"
        markup = _booking_button(
            acc, ctx, payload, T("Confirm booking", "Підтвердити бронювання").render(locale)
        )
        _reply(db, ctx, acc, f"{r.name}\n{start.isoformat()} — {end.isoformat()}", markup)
    return "native_room_options"


def booking_callback(db: Session, callback: dict[str, Any]) -> str:
    sender, message = callback.get("from"), callback.get("message")
    if not isinstance(sender, dict) or not isinstance(message, dict):
        return "ignored"
    chat, data, tg_id = message.get("chat"), callback.get("data"), sender.get("id")
    if (
        not isinstance(chat, dict)
        or chat.get("type") != "private"
        or not isinstance(tg_id, int)
        or chat.get("id") != tg_id
    ):
        return "ignored"
    if not isinstance(data, str) or len(data.encode()) > 64:
        return "ignored"
    parts = data.split(":")
    if len(parts) not in (5, 6):
        return "ignored"
    prefix, obj = parts[:2]
    if (
        (prefix == "b" and len(parts) != 6)
        or (prefix == "c" and len(parts) != 5)
        or prefix not in ("b", "c")
        or not re.fullmatch(r"[A-Za-z0-9_-]{22}", obj)
    ):
        return "ignored"
    if not all(re.fullmatch(r"[0-9a-z]{1,7}", v) for v in parts[2:-1]) or not re.fullmatch(
        r"[a-f0-9]{20}", parts[-1]
    ):
        return "ignored"
    expiry, now = int(parts[-2], 36), int(datetime.now(UTC).timestamp() // 60)
    if not now <= expiry <= now + 10:
        return "callback_expired"
    acc = _profile_lookup(db, tg_id)
    owner = db.get(User, acc.user_id) if acc else None
    if not acc or not owner or owner.status != "ACTIVE" or acc.blocked_at is not None:
        return "ignored"
    ctx = _context(db, owner, "booking")
    if ctx is None or not hmac.compare_digest(
        parts[-1], _booking_sig(acc, ctx.org_id, ":".join(parts[:-1]))
    ):
        return "ignored"
    claimed = db.execute(
        insert(telegram.TelegramAuthReplay)
        .values(
            digest=hashlib.sha256(("telegram-booking:" + data).encode()).hexdigest(),
            expires_at=datetime.fromtimestamp((expiry + 1) * 60, UTC),
        )
        .on_conflict_do_nothing()
        .returning(telegram.TelegramAuthReplay.digest)
    ).scalar()
    if claimed is None:
        return "callback_replayed"
    locale = resolve(owner.locale, sender.get("language_code"))
    try:
        oid = uuid.UUID(bytes=base64.urlsafe_b64decode(obj + "=="))
        with db.begin_nested():
            if prefix == "b":
                minutes = int(parts[3], 36)
                if not 15 <= minutes <= 120:
                    raise ValueError
                start = datetime.fromtimestamp(int(parts[2], 36) * 60, UTC)
                if start <= datetime.now(UTC):
                    raise ValueError
                booking_service.create_booking(
                    db,
                    ctx,
                    BookingCreate(
                        resource_id=oid,
                        starts_at=start,
                        ends_at=start + timedelta(minutes=minutes),
                        purpose="OfficeFlow Telegram",
                        attendee_count=1,
                        priority=0,
                    ),
                )
            else:
                b = booking_service.get_booking(db, ctx, oid)
                if b.user_id != ctx.user_id or b.starts_at <= datetime.now(UTC):
                    raise ValueError
                booking_service.cancel_booking(db, ctx, oid, if_match_version=int(parts[2], 36))
    except (AppError, ValueError, OverflowError):
        _reply(
            db,
            ctx,
            acc,
            T(
                "Booking action rejected. Check availability and current status.",
                "Не вдалося виконати бронювання. Перевірте доступність і статус.",
            ).render(locale),
        )
        return "booking_rejected"
    _reply(
        db,
        ctx,
        acc,
        (
            T("Booking created.", "Бронювання створено.")
            if prefix == "b"
            else T("Booking cancelled.", "Бронювання скасовано.")
        ).render(locale),
    )
    return "booking_created" if prefix == "b" else "booking_cancelled"


def business_menu(
    db: Session,
    acc: telegram.TelegramAccount,
    owner: User,
    locale: str | None,
    command: str,
) -> str:
    """Read the existing business services; never return sensitive information to groups."""
    if acc.blocked_at is not None:
        return "ignored"
    module = "food" if command == "food_chat" else "finance"
    ctx = _context(db, owner, module)
    if ctx is None:
        telegram._reply(
            db,
            acc.telegram_user_id,
            T(
                "Choose an organization in OfficeFlow first.",
                "Спочатку виберіть організацію в OfficeFlow.",
            ),
            locale,
            telegram.mini_app_markup(locale),
            user_id=acc.user_id,
        )
        return "native_org_required"
    if module == "food":
        sessions = food_service.list_sessions(db, ctx, status="OPEN", limit=30)
        sessions = [s for s in sessions if s.deadline_at > datetime.now(UTC)]
        if not sessions:
            _reply(
                db,
                ctx,
                acc,
                T("No open food orders.", "Немає відкритих замовлень харчування.").render(locale),
            )
        for session in sessions[:3]:
            lines = [session.title, session.deadline_at.isoformat()]
            for vid in food_service.vendor_ids(db, session)[:3]:
                vendor = food_service.get_vendor(db, ctx, vid)
                if vendor.status != "ACTIVE":
                    continue
                lines.append(vendor.name)
                for item in food_service.menu(db, ctx, vid)[:5]:
                    lines.append(
                        f"  {item.name} - {format_minor(item.price_minor, session.currency)}"
                    )
            _reply(db, ctx, acc, "\n".join(lines)[:3900], telegram.mini_app_markup(locale))
        return "native_food"
    pending = command == "approvals_chat"
    requests, _ = finance_service.list_requests(
        db, ctx, mine=not pending, awaiting_my_approval=pending, limit=8
    )
    if not requests:
        _reply(
            db,
            ctx,
            acc,
            T(
                "No pending requests." if pending else "No personal requests.",
                "Немає заявок для погодження." if pending else "Немає особистих фінансових заявок.",
            ).render(locale),
        )
    for request in requests:
        amount = format_minor(request.estimated_amount_minor, request.currency)
        text = f"{request.title}\n{amount}\n{request.status}"
        _reply(db, ctx, acc, text, telegram.mini_app_markup(locale))
    return "native_approvals" if pending else "native_finance"
