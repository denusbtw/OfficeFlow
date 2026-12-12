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
        users = db.scalars(select(EventParticipant.user_id).where(
            EventParticipant.event_id == event.id,
            EventParticipant.rsvp_status.in_(statuses)))
        body = event.starts_at.isoformat()
        if ev.payload.get("reason"):
            body += f" - {ev.payload['reason']}"
        return [Message(u, f"{title}: {event.title}", body, {"event_id": str(event.id)})
                for u in users]

    return build


def register() -> None:
    from app.core.notifications import register_builder
    from app.modules.events.jobs import OUTBOX_REMINDER
    from app.modules.events.service import OUTBOX_CANCELLED, OUTBOX_PUBLISHED

    register_builder(OUTBOX_PUBLISHED, _participants("Event published"))
    register_builder(OUTBOX_CANCELLED, _participants("Event cancelled"))
    from app.modules.events.series import OUTBOX_UPDATED

    register_builder(OUTBOX_UPDATED, _participants("Event changed"))
    # Reminders go only to people who said they are coming (or might).
    register_builder(OUTBOX_REMINDER, _participants("Reminder", ("ACCEPTED", "TENTATIVE")))
