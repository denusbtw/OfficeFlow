import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, TSTZRANGE, ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, created_at_col, uuid_pk


class FloorPlan(Base):
    """Interactive office map / floor plan metadata."""

    __tablename__ = "floor_plans"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_floor_plans_org_id"),
        UniqueConstraint("organization_id", "name", name="uq_floor_plans_org_name"),
        CheckConstraint("width > 0 AND height > 0", name="dimensions"),
        {"schema": "booking"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    floor: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    width: Mapped[int] = mapped_column(Integer, nullable=False, default=1000)
    height: Mapped[int] = mapped_column(Integer, nullable=False, default=600)
    layout: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = created_at_col()


class Resource(Base):
    __tablename__ = "resources"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_resources_org_id"),
        UniqueConstraint("organization_id", "name", name="uq_resources_org_name"),
        CheckConstraint(
            "resource_type IN ('ROOM','EQUIPMENT','WORKSTATION','PARKING','CUSTOM','OTHER')",
            name="type",
        ),
        CheckConstraint("status IN ('ACTIVE','INACTIVE')", name="status"),
        CheckConstraint("capacity IS NULL OR capacity > 0", name="capacity"),
        CheckConstraint("NOT is_shared_capacity OR capacity IS NOT NULL", name="shared_capacity"),
        CheckConstraint("max_booking_minutes BETWEEN 5 AND 10080", name="max_minutes"),
        CheckConstraint("calendar_mode IN ('INTERNAL','EXTERNAL')", name="calendar_mode"),
        CheckConstraint(
            "calendar_mode = 'INTERNAL' OR (calendar_connection_id IS NOT NULL "
            "AND external_calendar_id IS NOT NULL)",
            name="calendar_mapping",
        ),
        ForeignKeyConstraint(
            ["organization_id", "calendar_connection_id"],
            ["booking.calendar_connections.organization_id", "booking.calendar_connections.id"],
            name="fk_resources_calendar_connection",
        ),
        ForeignKeyConstraint(
            ["organization_id", "floor_plan_id"],
            ["booking.floor_plans.organization_id", "booking.floor_plans.id"],
            name="fk_resources_floor_plan",
            ondelete="SET NULL",
        ),
        {"schema": "booking"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    resource_type: Mapped[str] = mapped_column(String(20), nullable=False)
    custom_type: Mapped[str | None] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    location: Mapped[str | None] = mapped_column(String(300))
    floor: Mapped[str | None] = mapped_column(String(50))
    zone: Mapped[str | None] = mapped_column(String(100))
    floor_plan_id: Mapped[uuid.UUID | None] = mapped_column()
    map_x: Mapped[int | None] = mapped_column(Integer)
    map_y: Mapped[int | None] = mapped_column(Integer)
    capacity: Mapped[int | None] = mapped_column(Integer)
    is_shared_capacity: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    max_booking_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=480)
    requires_approval: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    min_priority: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    # INTERNAL: OfficeFlow owns reservations. EXTERNAL: the mapped provider
    # calendar is authoritative (ADR-0014).
    calendar_mode: Mapped[str] = mapped_column(
        String(20), nullable=False, default="INTERNAL", server_default="INTERNAL"
    )
    calendar_connection_id: Mapped[uuid.UUID | None] = mapped_column()
    external_calendar_id: Mapped[str | None] = mapped_column(String(300))
    sync_token: Mapped[str | None] = mapped_column(Text)
    last_pulled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()


# Statuses that hold the slot. SYNC_ERROR keeps holding it: the provider may or
# may not have the event, and freeing the slot locally could double-book.
ACTIVE_STATUSES = ("CONFIRMED", "PENDING_EXTERNAL", "SYNC_ERROR")
# Not settled yet: the above and requests, which hold no slot.
OPEN_STATUSES = (*ACTIVE_STATUSES, "PENDING_APPROVAL")


class Booking(Base):
    """CONFIRMED bookings of an exclusive resource can never overlap: enforced by
    a GiST exclusion constraint, so two concurrent requests cannot both succeed.
    Shared-capacity resources enforce capacity under Resource FOR UPDATE lock.

    status is the reservation state; external_sync is whether the provider
    calendar matches it (NULL for internal resources). See ADR-0014."""

    __tablename__ = "bookings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "resource_id"],
            ["booking.resources.organization_id", "booking.resources.id"],
            name="fk_bookings_resource",
        ),
        ForeignKeyConstraint(
            ["organization_id", "event_id"],
            ["events.events.organization_id", "events.events.id"],
            name="fk_bookings_event",
        ),
        CheckConstraint("ends_at > starts_at", name="period"),
        CheckConstraint(
            "status IN ('PENDING_APPROVAL','PENDING_EXTERNAL','CONFIRMED','REJECTED',"
            "'SYNC_ERROR','CANCELLED','NO_SHOW')",
            name="status",
        ),
        CheckConstraint("kind IN ('RESERVATION','BLOCK','EXTERNAL')", name="kind"),
        CheckConstraint(
            "external_sync IS NULL OR external_sync IN ('PENDING','SYNCED','FAILED')",
            name="external_sync",
        ),
        CheckConstraint("attendee_count IS NULL OR attendee_count > 0", name="attendees"),
        ExcludeConstraint(
            ("resource_id", "="),
            ("period", "&&"),
            using="gist",
            where=(
                "NOT is_shared_capacity AND status IN ('CONFIRMED','PENDING_EXTERNAL','SYNC_ERROR')"
            ),
            name="ex_bookings_no_overlap",
        ),
        Index(
            "uq_bookings_external_event",
            "resource_id",
            "external_event_id",
            unique=True,
            postgresql_where="external_event_id IS NOT NULL",
        ),
        Index("ix_bookings_org_starts", "organization_id", "starts_at"),
        # What is taken in a period: without it the whole past of the organization is read.
        Index("ix_bookings_org_period", "organization_id", "period", postgresql_using="gist"),
        Index("ix_bookings_user", "user_id", "starts_at"),
        Index(
            "ix_bookings_booked_for",
            "booked_for_user_id",
            postgresql_where="booked_for_user_id IS NOT NULL",
        ),
        Index("ix_bookings_event", "event_id"),
        {"schema": "booking"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    resource_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), nullable=False)
    booked_for_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("identity.users.id"))
    event_id: Mapped[uuid.UUID | None] = mapped_column()
    recurrence_group_id: Mapped[uuid.UUID | None] = mapped_column()
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="RESERVATION")
    purpose: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    attendee_count: Mapped[int | None] = mapped_column(Integer)
    is_shared_capacity: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period = mapped_column(
        TSTZRANGE, Computed("tstzrange(starts_at, ends_at, '[)')", persisted=True), nullable=False
    )
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="CONFIRMED")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("identity.users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approval_comment: Mapped[str | None] = mapped_column(String(500))
    checked_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("identity.users.id"))
    cancel_reason: Mapped[str | None] = mapped_column(String(300))
    external_sync: Mapped[str | None] = mapped_column(String(20))
    external_event_id: Mapped[str | None] = mapped_column(String(300))
    external_etag: Mapped[str | None] = mapped_column(String(300))
    external_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sync_error: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = created_at_col()

    __mapper_args__ = {"version_id_col": version}


class BookingWaitlist(Base):
    """FIFO waiting list for busy resources."""

    __tablename__ = "waitlist"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "resource_id"],
            ["booking.resources.organization_id", "booking.resources.id"],
            ondelete="CASCADE",
            name="fk_waitlist_resource",
        ),
        CheckConstraint("ends_at > starts_at", name="period"),
        CheckConstraint("attendee_count IS NULL OR attendee_count > 0", name="attendees"),
        CheckConstraint("status IN ('WAITING','PROMOTED','CANCELLED','EXPIRED')", name="status"),
        Index("ix_booking_waitlist_resource_status", "resource_id", "status", "created_at"),
        {"schema": "booking"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    resource_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    purpose: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    attendee_count: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="WAITING")
    promoted_booking_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("booking.bookings.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = created_at_col()


class CalendarConnection(Base):
    """A provider account. Credentials are encrypted (ADR-0012) and never
    returned by the API; REVOKED wipes them."""

    __tablename__ = "calendar_connections"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_calendar_connections_org_id"),
        UniqueConstraint("organization_id", "name", name="uq_calendar_connections_org_name"),
        CheckConstraint("provider IN ('MOCK','GOOGLE')", name="provider"),
        CheckConstraint("status IN ('ACTIVE','ERROR','REVOKED')", name="status"),
        {"schema": "booking"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    credentials: Mapped[str | None] = mapped_column(Text)
    # Owner of bookings imported from the provider calendar.
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()


class CalendarSyncIssue(Base):
    """Review list for administrators: anything the sync could not settle on its own."""

    __tablename__ = "calendar_sync_issues"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('PUSH_FAILED','EXTERNAL_REJECTED','CONFLICT',"
            "'TOKEN_EXPIRED','PULL_FAILED','DELETE_FAILED')",
            name="kind",
        ),
        CheckConstraint("status IN ('OPEN','RESOLVED')", name="status"),
        Index("ix_calendar_sync_issues_org_status", "organization_id", "status", "created_at"),
        {"schema": "booking"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    resource_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("booking.resources.id", ondelete="CASCADE")
    )
    booking_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("booking.bookings.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="OPEN")
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("identity.users.id"))
    created_at: Mapped[datetime] = created_at_col()


class MockCalendar(Base):
    """State of one calendar in the mock provider (a test double that lives in
    the database so the API and worker processes see the same calendar)."""

    __tablename__ = "mock_calendars"
    __table_args__ = {"schema": "booking"}

    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("booking.calendar_connections.id", ondelete="CASCADE"), primary_key=True
    )
    calendar_id: Mapped[str] = mapped_column(String(300), primary_key=True)
    # Sync tokens below this sequence number are rejected as expired.
    token_floor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    outage_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MockCalendarEvent(Base):
    __tablename__ = "mock_calendar_events"
    __table_args__ = (
        Index("ix_mock_calendar_events_seq", "connection_id", "calendar_id", "seq"),
        {"schema": "booking"},
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("booking.calendar_connections.id", ondelete="CASCADE"), primary_key=True
    )
    calendar_id: Mapped[str] = mapped_column(String(300), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(300), primary_key=True)
    summary: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="confirmed")
    etag: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)


class DepartmentQuota(Base):
    """Per-department booking quota (weekly hours and/or concurrent active bookings, BK-07)."""

    __tablename__ = "department_quotas"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "department_id"],
            ["core.departments.organization_id", "core.departments.id"],
            ondelete="CASCADE",
            name="fk_department_quotas_department",
        ),
        CheckConstraint(
            "resource_type IS NULL OR resource_type IN "
            "('ROOM','EQUIPMENT','WORKSTATION','PARKING','CUSTOM','OTHER')",
            name="resource_type",
        ),
        CheckConstraint("max_hours_per_week IS NULL OR max_hours_per_week > 0", name="max_hours"),
        CheckConstraint(
            "max_active_bookings IS NULL OR max_active_bookings > 0", name="max_active"
        ),
        Index(
            "uq_department_quotas_scope",
            "organization_id",
            "department_id",
            "resource_type",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        {"schema": "booking"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    department_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(20))
    max_hours_per_week: Mapped[int | None] = mapped_column(Integer)
    max_active_bookings: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = created_at_col()
