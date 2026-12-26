import uuid

from sqlalchemy.orm import Session

from app.core.l10n import T
from app.core.notifications import Message, register_builder
from app.core.outbox import OutboxEvent
from app.modules.booking.models import Booking, Resource


def _to_owner(title: T):
    def build(db: Session, ev: OutboxEvent) -> list[Message]:
        b = db.get(Booking, uuid.UUID(ev.payload["booking_id"]))
        if b is None:
            return []
        r = db.get(Resource, b.resource_id)
        name = r.name if r else ""
        heading = title
        if ev.payload.get("moved") is False:
            heading = T(
                "Booking cancelled: event moved and the slot is taken",
                "Бронювання скасовано: подію перенесено, а цей час зайнято",
            )
        if ev.payload.get("needs_approval"):
            heading = T(
                "A slot you waited for is free: your request awaits approval",
                "Звільнився час, на який ви чекали: запит чекає погодження",
            )
        reason = f" - {ev.payload['reason']}" if ev.payload.get("reason") else ""
        start = b.starts_at.astimezone(_zone(b.timezone)).strftime("%Y-%m-%d %H:%M")
        return [
            Message(u, heading, f"{name}, {start}{reason}", {"booking_id": str(b.id)})
            for u in {b.user_id, b.booked_for_user_id}
            if u is not None and str(u) != ev.payload.get("actor_user_id")
        ]

    return build


def _zone(name: str):
    from zoneinfo import ZoneInfo

    return ZoneInfo(name)


def register() -> None:
    from app.modules.booking import service

    register_builder(
        service.OUTBOX_WAITLIST_PROMOTED,
        _to_owner(T("A waitlisted slot is yours", "Час зі списку очікування тепер ваш")),
    )
    register_builder(
        service.OUTBOX_NO_SHOW,
        _to_owner(
            T("Booking released: no check-in", "Бронювання знято: немає відмітки про прихід")
        ),
    )
    register_builder(
        service.OUTBOX_EVENT_RESCHEDULE,
        _to_owner(T("Booking moved with its event", "Бронювання перенесено разом із подією")),
    )
    register_builder(
        service.OUTBOX_RESOURCE_UNAVAILABLE,
        _to_owner(T("Your booked resource was deactivated", "Заброньований вами ресурс вимкнено")),
    )
    register_builder(
        service.OUTBOX_APPROVED,
        _to_owner(T("Your booking was approved", "Ваше бронювання погоджено")),
    )
    register_builder(
        service.OUTBOX_REJECTED,
        _to_owner(T("Your booking was declined", "Ваше бронювання відхилено")),
    )
    register_builder(
        service.OUTBOX_CANCELLED,
        _to_owner(T("Your booking was cancelled", "Ваше бронювання скасовано")),
    )
    register_builder(
        service.OUTBOX_RESCHEDULED,
        _to_owner(T("Your booking was moved", "Ваше бронювання перенесено")),
    )
