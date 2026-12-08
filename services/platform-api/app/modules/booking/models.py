import uuid
from datetime import datetime

from sqlalchemy import (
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
from sqlalchemy.dialects.postgresql import TSTZRANGE, ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, created_at_col, uuid_pk


class Resource(Base):
    __tablename__ = "resources"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_resources_org_id"),
        UniqueConstraint("organization_id", "name", name="uq_resources_org_name"),
        CheckConstraint("resource_type IN ('ROOM','EQUIPMENT','OTHER')", name="type"),
        CheckConstraint("status IN ('ACTIVE','INACTIVE')", name="status"),
        CheckConstraint("capacity IS NULL OR capacity > 0", name="capacity"),
        CheckConstraint("max_booking_minutes BETWEEN 5 AND 10080", name="max_minutes"),
        {"schema": "booking"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("core.organizations.id"),
                                                       nullable=False)
    resource_type: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    location: Mapped[str | None] = mapped_column(String(300))
    capacity: Mapped[int | None] = mapped_column(Integer)
    max_booking_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=480)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    created_at: Mapped[datetime] = created_at_col()


class Booking(Base):
    """CONFIRMED bookings of one resource can never overlap: enforced by a GiST
    exclusion constraint, so two concurrent requests cannot both succeed.

    Status set is the internal-calendar subset. External-calendar states
    (PENDING_EXTERNAL_CONFIRMATION, SYNC_ERROR, REJECTED) arrive with the
    calendar adapters."""

    __tablename__ = "bookings"
    __table_args__ = (
        ForeignKeyConstraint(["organization_id", "resource_id"],
                             ["booking.resources.organization_id", "booking.resources.id"],
                             name="fk_bookings_resource"),
        ForeignKeyConstraint(["organization_id", "event_id"],
                             ["events.events.organization_id", "events.events.id"],
                             name="fk_bookings_event"),
        CheckConstraint("ends_at > starts_at", name="period"),
        CheckConstraint("status IN ('CONFIRMED','CANCELLED')", name="status"),
        CheckConstraint("kind IN ('RESERVATION','BLOCK')", name="kind"),
        CheckConstraint("attendee_count IS NULL OR attendee_count > 0", name="attendees"),
        ExcludeConstraint(
            ("resource_id", "="), ("period", "&&"),
            using="gist", where="status = 'CONFIRMED'", name="ex_bookings_no_overlap",
        ),
        Index("ix_bookings_org_starts", "organization_id", "starts_at"),
        Index("ix_bookings_event", "event_id"),
        {"schema": "booking"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    resource_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), nullable=False)
    event_id: Mapped[uuid.UUID | None] = mapped_column()
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="RESERVATION")
    purpose: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    attendee_count: Mapped[int | None] = mapped_column(Integer)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period = mapped_column(TSTZRANGE, Computed("tstzrange(starts_at, ends_at, '[)')",
                                               persisted=True), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="CONFIRMED")
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("identity.users.id"))
    cancel_reason: Mapped[str | None] = mapped_column(String(300))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = created_at_col()

    __mapper_args__ = {"version_id_col": version}
