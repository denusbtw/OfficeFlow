"""Native private Telegram actions for events and bookings.

They use the same tenant context and business services as the web application. Button text
and signed data bind the displayed object, account and organization.
"""

import hmac
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.clock import local_period, local_time
from app.core.context import TenantContext
from app.core.errors import AppError
from app.core.l10n import T
from app.core.models import User
from app.core.permissions import Perm
from app.core.telegram_callbacks import (
    Click,
    authorize,
    base36,
    button,
    claim,
    decode_id,
    encode_id,
    organization_required,
    parse,
    private_context,
    reply,
    sign,
)
from app.core.telegram_models import TelegramAccount
from app.modules.booking import service as booking_service
from app.modules.booking.schemas import BookingCreate
from app.modules.events import service
from app.modules.events.models import Event
from app.modules.events.schemas import RsvpChoice

TTL = 600
BOOKING_TTL_MINUTES = 10
CARDS = 5
CHOICES = {"y": RsvpChoice.ACCEPTED, "n": RsvpChoice.DECLINED, "m": RsvpChoice.TENTATIVE}
LABELS = {
    "y": T("Confirm attendance", "Підтвердити участь"),
    "n": T("Decline", "Відмовитися"),
    "m": T("Maybe", "Можливо"),
}
_RSVP = re.compile(r"r:([A-Za-z0-9_-]{22}):([ynm]):([0-9]{1,10}):([a-f0-9]{24})")
_BOOK = re.compile(
    r"b:([A-Za-z0-9_-]{22}):([0-9a-z]{1,7}):([0-9a-z]{1,7}):([0-9a-z]{1,7}):([a-f0-9]{20})"
)
_CANCEL = re.compile(r"c:([A-Za-z0-9_-]{22}):([0-9a-z]{1,7}):([0-9a-z]{1,7}):([a-f0-9]{20})")


# ------------------------------------------------------------------ events


def rsvp_button(
    account: TelegramAccount, ctx: TenantContext, event: Event, choice: str, text: str
) -> dict[str, str]:
    code, expires = encode_id(event.id), int(datetime.now(UTC).timestamp()) + TTL
    signature = sign("rsvp", account, f"{ctx.org_id}:{code}:{choice}:{expires}", 24)
    return button(text, f"r:{code}:{choice}:{expires}:{signature}")


def event_card(event: Event) -> str:
    return f"{' '.join(event.title.split())}\n{local_time(event.starts_at, event.timezone)}"


def events_menu(
    db: Session,
    acc: TelegramAccount,
    owner: User,
    locale: str | None,
    _command: str,
    arg: str | None,
) -> str:
    if arg is not None or acc.blocked_at is not None:
        return "ignored"
    ctx = private_context(db, acc, owner, "events")
    if ctx is None:
        return organization_required(db, acc, locale)
    now = datetime.now(UTC)
    events, _ = service.list_events(db, ctx, status="SCHEDULED", starts_from=now, limit=10)
    available = [
        ev
        for ev in events
        if "rsvp" in ev.capabilities and now < (ev.registration_deadline or ev.starts_at)
    ]
    if not available:
        text = T(
            "No upcoming events open for RSVP.", "Немає майбутніх подій з відкритою реєстрацією."
        )
        reply(db, ctx, acc, text.render(locale))
    for ev in available[:CARDS]:
        buttons = [
            rsvp_button(acc, ctx, ev, choice, label.render(locale))
            for choice, label in LABELS.items()
        ]
        reply(db, ctx, acc, event_card(ev), {"inline_keyboard": [buttons]})
    return "native_events"


def rsvp_callback(db: Session, callback: dict[str, Any]) -> str:
    pressed = parse(callback)
    match = _RSVP.fullmatch(pressed.data) if pressed is not None else None
    if pressed is None or match is None:
        return "ignored"
    code, choice, raw_expires, signature = match.groups()
    expires, now = int(raw_expires), int(datetime.now(UTC).timestamp())
    if not now <= expires <= now + TTL:
        return "callback_expired"
    click = authorize(db, pressed, "events")
    if click is None or not hmac.compare_digest(
        signature,
        sign("rsvp", click.account, f"{click.ctx.org_id}:{code}:{choice}:{expires}", 24),
    ):
        return "ignored"
    if not claim(db, "telegram-rsvp:" + pressed.data, expires):
        return "callback_replayed"
    try:
        with db.begin_nested():
            service.rsvp(db, click.ctx, decode_id(code), CHOICES[choice])
    except (AppError, ValueError):
        text = T(
            "The event can no longer be updated. Open OfficeFlow for details.",
            "Не вдалося оновити участь. Перевірте подію в OfficeFlow.",
        )
        outcome = "rsvp_rejected"
    else:
        text, outcome = T("Participation updated.", "Участь оновлено."), "rsvp_updated"
    reply(db, click.ctx, click.account, text.render(click.locale))
    return outcome


# ------------------------------------------------------------------ bookings


def _booking_markup(acc: TelegramAccount, ctx: TenantContext, payload: str, label: str) -> dict:
    signature = sign("booking", acc, f"{ctx.org_id}:{payload}", 20)
    return {"inline_keyboard": [[button(label, f"{payload}:{signature}")]]}


def _booking_expiry(now: datetime) -> str:
    return base36(int(now.timestamp() // 60) + BOOKING_TTL_MINUTES)


def booking_menu(
    db: Session,
    acc: TelegramAccount,
    owner: User,
    locale: str | None,
    command: str,
    arg: str | None,
) -> str:
    if acc.blocked_at is not None:
        return "ignored"
    ctx = private_context(db, acc, owner, "booking")
    if ctx is None:
        return organization_required(db, acc, locale)
    if command == "book_room":
        return _offer_rooms(db, acc, ctx, locale, arg)
    return _offer_cancellations(db, acc, ctx, locale)


def _offer_cancellations(
    db: Session, acc: TelegramAccount, ctx: TenantContext, locale: str | None
) -> str:
    now = datetime.now(UTC)
    rows, _ = booking_service.list_bookings(db, ctx, mine=True, starts_from=now, limit=30)
    own = [
        b
        for b in rows
        if b.user_id == ctx.user_id
        and b.starts_at > now
        and b.status in ("CONFIRMED", "PENDING_APPROVAL")
    ]
    if not own:
        text = T("No future bookings to cancel.", "Немає майбутніх бронювань для скасування.")
        reply(db, ctx, acc, text.render(locale))
    label = T("Confirm cancellation", "Підтвердити скасування").render(locale)
    for b in own[:CARDS]:
        resource = booking_service.get_resource(db, ctx, b.resource_id)
        payload = f"c:{encode_id(b.id)}:{base36(b.version)}:{_booking_expiry(now)}"
        period = local_period(b.starts_at, b.ends_at, ctx.organization.timezone)
        markup = _booking_markup(acc, ctx, payload, label)
        reply(db, ctx, acc, f"{resource.name}\n{period}", markup)
    return "native_bookings"


def _room_period(ctx: TenantContext, arg: str | None, now: datetime) -> tuple[datetime, int]:
    """Start and minutes of `/book_room <ISO time with offset>,<minutes>`."""
    if arg is None:
        raise ValueError("a period is required")
    raw, duration = arg.rsplit(",", 1)
    start, minutes = datetime.fromisoformat(raw), int(duration)
    if start.tzinfo is None or start.second or start.microsecond:
        raise ValueError("whole minutes with an offset are required")
    if not 15 <= minutes <= 120 or not now < start <= now + timedelta(days=90):
        raise ValueError("period out of range")
    ctx.require(Perm.BOOKINGS_CREATE)
    return start, minutes


def _offer_rooms(
    db: Session, acc: TelegramAccount, ctx: TenantContext, locale: str | None, arg: str | None
) -> str:
    now = datetime.now(UTC)
    try:
        start, minutes = _room_period(ctx, arg, now)
    except (ValueError, AppError):
        usage = T(
            "Use /book_room YYYY-MM-DDTHH:MM+02:00,60 (15–120 minutes).",
            "Формат: /book_room РРРР-ММ-ДДTГГ:ХХ+02:00,60 (15–120 хв).",
        )
        reply(db, ctx, acc, usage.render(locale))
        return "native_booking_input"
    end = start + timedelta(minutes=minutes)
    available = booking_service.availability(db, ctx, start, end, resource_type="ROOM")
    rooms = [r for r, is_free, _ in available if is_free and r.max_booking_minutes >= minutes]
    if not rooms:
        text = T("No available rooms for that period.", "Немає вільних кімнат на цей час.")
        reply(db, ctx, acc, text.render(locale))
    label = T("Confirm booking", "Підтвердити бронювання").render(locale)
    period = local_period(start, end, ctx.organization.timezone)
    for r in rooms[:CARDS]:
        start_code = base36(int(start.timestamp() // 60))
        payload = f"b:{encode_id(r.id)}:{start_code}:{base36(minutes)}:{_booking_expiry(now)}"
        reply(db, ctx, acc, f"{r.name}\n{period}", _booking_markup(acc, ctx, payload, label))
    return "native_room_options"


def _book(db: Session, ctx: TenantContext, code: str, start_code: str, length: str) -> str:
    minutes = int(length, 36)
    start = datetime.fromtimestamp(int(start_code, 36) * 60, UTC)
    if not 15 <= minutes <= 120 or start <= datetime.now(UTC):
        raise ValueError("period out of range")
    booking = booking_service.create_booking(
        db,
        ctx,
        BookingCreate(
            resource_id=decode_id(code),
            starts_at=start,
            ends_at=start + timedelta(minutes=minutes),
            purpose="OfficeFlow Telegram",
            attendee_count=1,
            priority=0,
        ),
    )
    return booking.status


def _cancel(db: Session, ctx: TenantContext, code: str, version: str) -> None:
    booking = booking_service.get_booking(db, ctx, decode_id(code))
    if booking.user_id != ctx.user_id or booking.starts_at <= datetime.now(UTC):
        raise ValueError("not an own future booking")
    booking_service.cancel_booking(db, ctx, booking.id, if_match_version=int(version, 36))


def booking_callback(db: Session, callback: dict[str, Any]) -> str:
    pressed = parse(callback)
    if pressed is None:
        return "ignored"
    match = _BOOK.fullmatch(pressed.data) or _CANCEL.fullmatch(pressed.data)
    if match is None:
        return "ignored"
    *arguments, raw_expiry, signature = match.groups()
    expiry, now = int(raw_expiry, 36), int(datetime.now(UTC).timestamp() // 60)
    if not now <= expiry <= now + BOOKING_TTL_MINUTES:
        return "callback_expired"
    click = authorize(db, pressed, "booking")
    payload = pressed.data.rpartition(":")[0]
    if click is None or not hmac.compare_digest(
        signature, sign("booking", click.account, f"{click.ctx.org_id}:{payload}", 20)
    ):
        return "ignored"
    if not claim(db, "telegram-booking:" + pressed.data, expiry * 60 + 59):
        return "callback_replayed"
    outcome, text = _change_booking(db, click, payload[0], arguments)
    reply(db, click.ctx, click.account, text.render(click.locale))
    return outcome


def _change_booking(db: Session, click: Click, kind: str, arguments: list[str]) -> tuple[str, T]:
    try:
        with db.begin_nested():
            if kind == "c":
                _cancel(db, click.ctx, *arguments)
                return "booking_cancelled", T("Booking cancelled.", "Бронювання скасовано.")
            status = _book(db, click.ctx, *arguments)
    except (AppError, ValueError, OverflowError):
        return "booking_rejected", T(
            "Booking action rejected. Check availability and current status.",
            "Не вдалося виконати бронювання. Перевірте доступність і статус.",
        )
    if status == "PENDING_APPROVAL":
        return "booking_created", T(
            "Booking request sent. It waits for approval.",
            "Запит на бронювання надіслано. Він очікує погодження.",
        )
    return "booking_created", T("Booking created.", "Бронювання створено.")
