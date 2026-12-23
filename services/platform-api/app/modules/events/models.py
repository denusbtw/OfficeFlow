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
from sqlalchemy.dialects.postgresql import CITEXT, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, created_at_col, uuid_pk

EVENT_STATUSES = (
    "DRAFT",
    "PENDING_APPROVAL",
    "APPROVED",
    "REJECTED",
    "SCHEDULED",
    "ACTIVE",
    "COMPLETED",
    "CANCELLED",
)
RSVP_STATUSES = ("INVITED", "ACCEPTED", "DECLINED", "TENTATIVE", "CANCELLED", "WAITLISTED")


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


class EventTemplate(Base):
    """organization_id NULL => built-in system template (read-only for tenants)."""

    __tablename__ = "event_templates"
    __table_args__ = (
        Index(
            "uq_event_templates_org_key",
            "organization_id",
            "key",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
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
        ForeignKeyConstraint(
            ["organization_id", "department_id"],
            ["core.departments.organization_id", "core.departments.id"],
            name="fk_events_department",
        ),
        ForeignKeyConstraint(
            ["organization_id", "organizer_membership_id"],
            ["core.memberships.organization_id", "core.memberships.id"],
            name="fk_events_organizer_membership",
        ),
        CheckConstraint("ends_at > starts_at", name="period"),
        CheckConstraint("capacity IS NULL OR capacity > 0", name="capacity"),
        CheckConstraint(
            "registration_deadline IS NULL OR registration_deadline <= starts_at", name="deadline"
        ),
        CheckConstraint(_in("status", EVENT_STATUSES), name="status"),
        CheckConstraint(
            "visibility IN ('ORGANIZATION','DEPARTMENT','INVITE_ONLY')", name="visibility"
        ),
        CheckConstraint(
            "visibility <> 'DEPARTMENT' OR department_id IS NOT NULL", name="department_visibility"
        ),
        CheckConstraint("location_mode IN ('ONSITE','ONLINE','HYBRID')", name="location_mode"),
        ForeignKeyConstraint(
            ["organization_id", "series_id"],
            ["events.event_series.organization_id", "events.event_series.id"],
            name="fk_events_series",
        ),
        UniqueConstraint("series_id", "occurrence_key", name="uq_events_series_occurrence"),
        CheckConstraint("(series_id IS NULL) = (occurrence_key IS NULL)", name="series_occurrence"),
        CheckConstraint(
            "archived_at IS NULL OR status IN ('COMPLETED','CANCELLED')", name="archived_finished"
        ),
        Index("ix_events_org_starts", "organization_id", "starts_at"),
        Index("ix_events_org_status", "organization_id", "status"),
        {"schema": "events"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    organizer_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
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
    # Recurring series (ADR-0013): occurrence_key is the original local start
    # (recurrence id). is_exception = edited or cancelled individually, so
    # series-level changes no longer touch it.
    series_id: Mapped[uuid.UUID | None] = mapped_column()
    occurrence_key: Mapped[str | None] = mapped_column(String(10))
    is_exception: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("identity.users.id"))
    # First publication. An event cancelled before it was never public.
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Finished events can be put away. Not a status: "completed" and "cancelled"
    # stay true, and reports keep telling them apart.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __mapper_args__ = {"version_id_col": version}


class EventParticipant(Base):
    """Invitation/RSVP state. Actual attendance is EventAttendance."""

    __tablename__ = "event_participants"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "event_id"],
            ["events.events.organization_id", "events.events.id"],
            ondelete="CASCADE",
            name="fk_event_participants_event",
        ),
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
        ForeignKeyConstraint(
            ["organization_id", "event_id"],
            ["events.events.organization_id", "events.events.id"],
            name="fk_event_reminders_event",
            ondelete="CASCADE",
        ),
        UniqueConstraint("event_id", "kind", name="uq_event_reminders_event_kind"),
        {"schema": "events"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    event_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    sent_at: Mapped[datetime] = created_at_col()


class EventSeries(Base):
    """A recurring series. Occurrences are ordinary Event rows (own lifecycle,
    RSVPs, links), materialized up to a rolling horizon (ADR-0013)."""

    __tablename__ = "event_series"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_event_series_org_id"),
        CheckConstraint("freq IN ('DAILY','WEEKLY','MONTHLY')", name="freq"),
        CheckConstraint("interval >= 1 AND interval <= 52", name="interval"),
        CheckConstraint("count IS NULL OR until IS NULL", name="count_or_until"),
        CheckConstraint("status IN ('ACTIVE','ENDED')", name="status"),
        CheckConstraint("duration_minutes BETWEEN 5 AND 10080", name="duration"),
        {"schema": "events"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    organizer_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    organizer_membership_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    # Snapshot of event fields applied to every new occurrence.
    template: Mapped[dict] = mapped_column(JSONB, nullable=False)
    freq: Mapped[str] = mapped_column(String(10), nullable=False)
    interval: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    by_weekday: Mapped[list[int]] = mapped_column(JSONB, nullable=False, default=list)
    count: Mapped[int | None] = mapped_column(Integer)
    until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dtstart_local: Mapped[datetime] = mapped_column(DateTime(timezone=False), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    published: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # {"user_ids": [...], "department_ids": [...]}: departments are resolved when
    # each occurrence is materialized, so new department members are included.
    invitees: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="ACTIVE")
    generated_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = created_at_col()

    __mapper_args__ = {"version_id_col": version}


class EventAttendance(Base):
    """Actual presence, recorded separately from the invitation/RSVP state."""

    __tablename__ = "event_attendance"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "event_id"],
            ["events.events.organization_id", "events.events.id"],
            ondelete="CASCADE",
            name="fk_event_attendance_event",
        ),
        UniqueConstraint("event_id", "user_id", name="uq_event_attendance_event_user"),
        CheckConstraint("status IN ('PRESENT','LATE','ABSENT','EXCUSED')", name="status"),
        CheckConstraint("method IN ('SELF_CHECK_IN','ORGANIZER','QR_CODE')", name="method"),
        {"schema": "events"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    event_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    method: Mapped[str] = mapped_column(String(20), nullable=False)
    recorded_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EventSession(Base):
    """Agenda item inside an event (e.g. a talk at a conference). Not an event of
    its own: no separate lifecycle, RSVP or approval."""

    __tablename__ = "event_sessions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "event_id"],
            ["events.events.organization_id", "events.events.id"],
            ondelete="CASCADE",
            name="fk_event_sessions_event",
        ),
        CheckConstraint("ends_at > starts_at", name="period"),
        Index("ix_event_sessions_event_start", "event_id", "starts_at"),
        {"schema": "events"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    event_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    speaker: Mapped[str | None] = mapped_column(String(200))
    location_text: Mapped[str | None] = mapped_column(String(300))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = created_at_col()


class EventGuest(Base):
    """External (non-member) guest invited to an event."""

    __tablename__ = "event_guests"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "event_id"],
            ["events.events.organization_id", "events.events.id"],
            ondelete="CASCADE",
            name="fk_event_guests_event",
        ),
        CheckConstraint(
            "status IN ('INVITED','CONFIRMED','CHECKED_IN','CANCELLED')", name="status"
        ),
        Index("ix_event_guests_event", "organization_id", "event_id"),
        {"schema": "events"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    event_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str | None] = mapped_column(CITEXT)
    company: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="INVITED")
    checked_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    invited_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    created_at: Mapped[datetime] = created_at_col()


class EventCheckInToken(Base):
    """Time-bounded, revocable QR check-in code for an event (EV-06)."""

    __tablename__ = "event_check_in_tokens"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "event_id"],
            ["events.events.organization_id", "events.events.id"],
            ondelete="CASCADE",
            name="fk_event_check_in_tokens_event",
        ),
        Index("ix_event_check_in_tokens_event", "organization_id", "event_id"),
        {"schema": "events"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    event_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    created_at: Mapped[datetime] = created_at_col()
