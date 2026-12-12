import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, created_at_col, uuid_pk

EVENT_STATUSES = ("DRAFT", "PENDING_APPROVAL", "APPROVED", "REJECTED", "SCHEDULED", "ACTIVE",
                  "COMPLETED", "CANCELLED")
RSVP_STATUSES = ("INVITED", "ACCEPTED", "DECLINED", "TENTATIVE", "CANCELLED")


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


class EventTemplate(Base):
    """organization_id NULL => built-in system template (read-only for tenants)."""

    __tablename__ = "event_templates"
    __table_args__ = (
        Index("uq_event_templates_org_key", "organization_id", "key", unique=True,
              postgresql_nulls_not_distinct=True),
        CheckConstraint("default_duration_minutes BETWEEN 5 AND 10080", name="duration"),
        {"schema": "events"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("core.organizations.id"))
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    capabilities: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False)
    default_duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    default_visibility: Mapped[str] = mapped_column(String(20), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = created_at_col()


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_events_org_id"),
        ForeignKeyConstraint(["organization_id", "department_id"],
                             ["core.departments.organization_id", "core.departments.id"],
                             name="fk_events_department"),
        ForeignKeyConstraint(["organization_id", "organizer_membership_id"],
                             ["core.memberships.organization_id", "core.memberships.id"],
                             name="fk_events_organizer_membership"),
        CheckConstraint("ends_at > starts_at", name="period"),
        CheckConstraint("capacity IS NULL OR capacity > 0", name="capacity"),
        CheckConstraint("registration_deadline IS NULL OR registration_deadline <= starts_at",
                        name="deadline"),
        CheckConstraint(_in("status", EVENT_STATUSES), name="status"),
        CheckConstraint("visibility IN ('ORGANIZATION','DEPARTMENT','INVITE_ONLY')",
                        name="visibility"),
        CheckConstraint("visibility <> 'DEPARTMENT' OR department_id IS NOT NULL",
                        name="department_visibility"),
        CheckConstraint("location_mode IN ('ONSITE','ONLINE','HYBRID')", name="location_mode"),
        Index("ix_events_org_starts", "organization_id", "starts_at"),
        Index("ix_events_org_status", "organization_id", "status"),
        {"schema": "events"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("core.organizations.id"),
                                                       nullable=False)
    organizer_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"),
                                                         nullable=False)
    organizer_membership_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    department_id: Mapped[uuid.UUID | None] = mapped_column()
    template_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("events.event_templates.id"))
    # Snapshot of the template at creation: later template edits never mutate this event.
    template_version: Mapped[int | None] = mapped_column(Integer)
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    capabilities: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False)

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    visibility: Mapped[str] = mapped_column(String(20), nullable=False)
    location_mode: Mapped[str] = mapped_column(String(10), nullable=False)
    location_text: Mapped[str | None] = mapped_column(String(300))
    online_url: Mapped[str | None] = mapped_column(String(500))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    capacity: Mapped[int | None] = mapped_column(Integer)
    registration_deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    status: Mapped[str] = mapped_column(String(20), nullable=False, default="DRAFT")
    status_reason: Mapped[str | None] = mapped_column(String(500))
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("identity.users.id"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now(), nullable=False)

    __mapper_args__ = {"version_id_col": version}


class EventParticipant(Base):
    """Invitation/RSVP state. Actual attendance is a separate concern (not modelled yet)."""

    __tablename__ = "event_participants"
    __table_args__ = (
        ForeignKeyConstraint(["organization_id", "event_id"],
                             ["events.events.organization_id", "events.events.id"],
                             ondelete="CASCADE", name="fk_event_participants_event"),
        UniqueConstraint("event_id", "user_id", name="uq_event_participants_event_user"),
        CheckConstraint(_in("rsvp_status", RSVP_STATUSES), name="rsvp_status"),
        CheckConstraint("source IN ('INVITATION','SELF_REGISTRATION')", name="source"),
        Index("ix_event_participants_user", "organization_id", "user_id"),
        {"schema": "events"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    event_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), nullable=False)
    rsvp_status: Mapped[str] = mapped_column(String(20), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = created_at_col()
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EventReminder(Base):
    """One row per (event, kind) that was sent: the uniqueness makes the reminder
    job idempotent across runs and replicas."""

    __tablename__ = "event_reminders"
    __table_args__ = (
        ForeignKeyConstraint(["organization_id", "event_id"],
                             ["events.events.organization_id", "events.events.id"],
                             name="fk_event_reminders_event", ondelete="CASCADE"),
        UniqueConstraint("event_id", "kind", name="uq_event_reminders_event_kind"),
        {"schema": "events"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    event_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    sent_at: Mapped[datetime] = created_at_col()
