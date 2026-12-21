"""Notification builders for events outbox messages: participants are told when
an event they were invited to is published or cancelled."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.notifications import Message
from app.core.outbox import OutboxEvent
from app.modules.events.models import Event, EventParticipant


def _participants(title: str, statuses=("INVITED", "ACCEPTED", "TENTATIVE")):
    def build(db: Session, ev: OutboxEvent) -> list[Message]:
        event = db.get(Event, uuid.UUID(ev.payload["event_id"]))
        if event is None:
            return []
        users = db.scalars(
            select(EventParticipant.user_id).where(
                EventParticipant.event_id == event.id, EventParticipant.rsvp_status.in_(statuses)
            )
        )
        body = event.starts_at.isoformat()
        if ev.payload.get("reason"):
            body += f" - {ev.payload['reason']}"
        return [
            Message(u, f"{title}: {event.title}", body, {"event_id": str(event.id)}) for u in users
        ]

    return build


def _waitlist_promoted(db: Session, ev: OutboxEvent) -> list[Message]:
    event = db.get(Event, uuid.UUID(ev.payload["event_id"]))
    if event is None:
        return []
    uid = uuid.UUID(ev.payload["user_id"])
    return [
        Message(
            uid,
            f"Spot available: {event.title}",
            f"You have been promoted from the waitlist for {event.title} "
            f"({event.starts_at.isoformat()}).",
            {"event_id": str(event.id)},
        )
    ]


def register() -> None:
    from app.core.notifications import register_builder
    from app.modules.events.jobs import OUTBOX_REMINDER
    from app.modules.events.service import (
        OUTBOX_CANCELLED,
        OUTBOX_PUBLISHED,
        OUTBOX_WAITLIST_PROMOTED,
    )

    register_builder(OUTBOX_PUBLISHED, _participants("Event published"))
    register_builder(OUTBOX_CANCELLED, _participants("Event cancelled"))
    register_builder(OUTBOX_WAITLIST_PROMOTED, _waitlist_promoted)
    from app.modules.events.series import OUTBOX_UPDATED

    register_builder(OUTBOX_UPDATED, _participants("Event changed"))
    # Reminders go only to people who said they are coming (or might).
    register_builder(OUTBOX_REMINDER, _participants("Reminder", ("ACCEPTED", "TENTATIVE")))
    register_group()


def _group(prefix: str):
    """Group-safe text (ADR-0015): organization-wide events only, title and local
    start time; no description, location, participants or budget."""

    def render(db: Session, ev: OutboxEvent) -> str | None:
        from zoneinfo import ZoneInfo

        from app.core.models import Organization

        event = db.get(Event, uuid.UUID(ev.payload["event_id"]))
        if event is None or event.visibility != "ORGANIZATION":
            return None
        org = db.get(Organization, event.organization_id)
        local = event.starts_at.astimezone(ZoneInfo(org.timezone))
        return f"{prefix}: {event.title}\n{local:%Y-%m-%d %H:%M} ({org.timezone})"

    return render


def register_group() -> None:
    from app.core.telegram import register_group_renderer
    from app.modules.events.series import OUTBOX_UPDATED
    from app.modules.events.service import OUTBOX_CANCELLED, OUTBOX_PUBLISHED

    register_group_renderer(OUTBOX_PUBLISHED, _group("New event"))
    register_group_renderer(OUTBOX_CANCELLED, _group("Event cancelled"))
    register_group_renderer(OUTBOX_UPDATED, _group("Event changed"))
