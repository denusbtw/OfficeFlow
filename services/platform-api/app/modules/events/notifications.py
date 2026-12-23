"""Notification builders for events outbox messages: participants are told when
an event they were invited to is published, changed or cancelled; approvers when one
waits for them; the organizer what they decided."""

import uuid
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.l10n import T
from app.core.models import Membership, RoleAssignment
from app.core.notifications import Message
from app.core.outbox import OutboxEvent
from app.core.permissions import Perm, Role, role_permissions
from app.modules.events.models import Event, EventParticipant

PUBLISHED = T("Event published", "Подію опубліковано")
CANCELLED = T("Event cancelled", "Подію скасовано")
CHANGED = T("Event changed", "Подію змінено")
REMINDER = T("Reminder", "Нагадування")
INVITED = T("You are invited", "Вас запрошено")
APPROVED = T("Event approved", "Подію погоджено")
REJECTED = T("Event rejected", "Подію відхилено")
NEW = T("New event", "Нова подія")


def _when(event: Event) -> str:
    return f"{event.starts_at.astimezone(ZoneInfo(event.timezone)):%Y-%m-%d %H:%M}"


def _about(event: Event, title: T, users, reason: str | None = None) -> list[Message]:
    body = f"{_when(event)} ({event.timezone})"
    if reason:
        body += f" - {reason}"
    return [
        Message(
            u,
            T("{what}: {title}", "{what}: {title}", what=title, title=event.title),
            body,
            {"event_id": str(event.id)},
        )
        for u in users
    ]


def _participants(title: T, statuses=("INVITED", "ACCEPTED", "TENTATIVE", "WAITLISTED")):
    def build(db: Session, ev: OutboxEvent) -> list[Message]:
        event = db.get(Event, uuid.UUID(ev.payload["event_id"]))
        if event is None or event.published_at is None:  # a draft is nobody's business yet
            return []
        users = db.scalars(
            select(EventParticipant.user_id).where(
                EventParticipant.event_id == event.id, EventParticipant.rsvp_status.in_(statuses)
            )
        )
        return _about(event, title, users, ev.payload.get("reason"))

    return build


def _invited(db: Session, ev: OutboxEvent) -> list[Message]:
    event = db.get(Event, uuid.UUID(ev.payload["event_id"]))
    if event is None:
        return []
    return _about(event, INVITED, [uuid.UUID(u) for u in ev.payload["user_ids"]])


def _organizer(title: T):
    def build(db: Session, ev: OutboxEvent) -> list[Message]:
        event = db.get(Event, uuid.UUID(ev.payload["event_id"]))
        if event is None:
            return []
        return _about(event, title, [event.organizer_user_id], ev.payload.get("reason"))

    return build


def _approvers(db: Session, ev: OutboxEvent) -> list[Message]:
    event = db.get(Event, uuid.UUID(ev.payload["event_id"]))
    if event is None or event.status != "PENDING_APPROVAL":
        return []  # state moved on since the event was written
    roles = [r.value for r in Role if Perm.EVENTS_APPROVE.value in role_permissions(r)]
    users = db.scalars(
        select(Membership.user_id)
        .join(RoleAssignment, RoleAssignment.membership_id == Membership.id)
        .where(
            Membership.organization_id == event.organization_id,
            Membership.status == "ACTIVE",
            Membership.kind == "MEMBER",
            Membership.user_id != event.organizer_user_id,
            RoleAssignment.role.in_(roles),
            or_(
                RoleAssignment.department_id.is_(None),
                RoleAssignment.department_id == event.department_id,
            ),
        )
        .distinct()
    )
    return _about(event, T("Approval needed", "Потрібне погодження"), users)


def _waitlist_promoted(db: Session, ev: OutboxEvent) -> list[Message]:
    event = db.get(Event, uuid.UUID(ev.payload["event_id"]))
    if event is None:
        return []
    uid = uuid.UUID(ev.payload["user_id"])
    return [
        Message(
            uid,
            T("Spot available: {title}", "Звільнилося місце: {title}", title=event.title),
            T(
                "You have been promoted from the waitlist for {title} ({when}).",
                "Вас переведено зі списку очікування на подію {title} ({when}).",
                title=event.title,
                when=_when(event),
            ),
            {"event_id": str(event.id)},
        )
    ]


def register() -> None:
    from app.core.notifications import register_builder
    from app.modules.events.jobs import OUTBOX_REMINDER
    from app.modules.events.service import (
        OUTBOX_APPROVED,
        OUTBOX_CANCELLED,
        OUTBOX_INVITED,
        OUTBOX_PUBLISHED,
        OUTBOX_REJECTED,
        OUTBOX_SUBMITTED,
        OUTBOX_UPDATED,
        OUTBOX_WAITLIST_PROMOTED,
    )

    register_builder(OUTBOX_PUBLISHED, _participants(PUBLISHED))
    register_builder(OUTBOX_CANCELLED, _participants(CANCELLED))
    register_builder(OUTBOX_WAITLIST_PROMOTED, _waitlist_promoted)
    register_builder(OUTBOX_UPDATED, _participants(CHANGED))
    register_builder(OUTBOX_INVITED, _invited)
    register_builder(OUTBOX_SUBMITTED, _approvers)
    register_builder(OUTBOX_APPROVED, _organizer(APPROVED))
    register_builder(OUTBOX_REJECTED, _organizer(REJECTED))
    # Reminders go only to people who said they are coming (or might).
    register_builder(OUTBOX_REMINDER, _participants(REMINDER, ("ACCEPTED", "TENTATIVE")))
    register_group()


def _group(prefix: T):
    """Group-safe text (ADR-0015): organization-wide events only, title and local
    start time; no description, location, participants or budget."""

    def render(db: Session, ev: OutboxEvent) -> str | None:
        from app.core.models import Organization

        event = db.get(Event, uuid.UUID(ev.payload["event_id"]))
        if event is None or event.visibility != "ORGANIZATION" or event.published_at is None:
            return None
        org = db.get(Organization, event.organization_id)
        if org is None:
            return None
        local = event.starts_at.astimezone(ZoneInfo(org.timezone))
        return (
            f"{prefix.render(org.locale)}: {event.title}\n{local:%Y-%m-%d %H:%M} ({org.timezone})"
        )

    return render


def _group_reminder(db: Session, ev: OutboxEvent) -> str | None:
    event = db.get(Event, uuid.UUID(ev.payload["event_id"]))
    if (
        event is None
        or event.organization_id != ev.organization_id
        or event.status != "SCHEDULED"
        or event.starts_at <= datetime.now(UTC)
    ):
        return None
    message = _group(REMINDER)(db, ev)
    if message is None:
        return None
    count = (
        db.scalar(
            select(func.count())
            .select_from(EventParticipant)
            .join(
                Membership,
                (Membership.user_id == EventParticipant.user_id)
                & (Membership.organization_id == event.organization_id),
            )
            .where(
                EventParticipant.event_id == event.id,
                EventParticipant.rsvp_status == "ACCEPTED",
                Membership.status == "ACTIVE",
                Membership.kind == "MEMBER",
            )
        )
        or 0
    )
    if count >= 10:
        from app.core.models import Organization

        org = db.get(Organization, event.organization_id)
        message += "\n" + T(
            "{count}+ confirmed", "Підтвердили участь: {count}+", count=(count // 10) * 10
        ).render(org.locale if org else None)
    return message


def register_group() -> None:
    from app.core.telegram import register_group_renderer
    from app.modules.events.jobs import OUTBOX_REMINDER
    from app.modules.events.service import OUTBOX_CANCELLED, OUTBOX_PUBLISHED, OUTBOX_UPDATED

    register_group_renderer(OUTBOX_PUBLISHED, _group(NEW))
    register_group_renderer(OUTBOX_CANCELLED, _group(CANCELLED))
    register_group_renderer(OUTBOX_UPDATED, _group(CHANGED))
    # Opt-in only; group destinations explicitly select this event type.
    register_group_renderer(OUTBOX_REMINDER, _group_reminder)
