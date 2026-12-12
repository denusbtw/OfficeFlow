import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import audit, modules
from app.core.errors import Conflict, Forbidden, InvalidState, NotFound, UnprocessableEntity
from app.core.permissions import Perm
from app.modules.booking import sync
from app.modules.booking.models import ACTIVE_STATUSES, Booking, CalendarConnection, Resource
from app.modules.booking.schemas import (
    BlockCreate,
    BookingCreate,
    BookingReschedule,
    BookingSettings,
    ResourceCreate,
    ResourceUpdate,
)

MODULE_ID = "booking"
EXCLUSION_VIOLATION = "23P01"
_CLOCK_SKEW = timedelta(minutes=5)
_LINKABLE_EVENT_STATUSES = {"DRAFT", "PENDING_APPROVAL", "APPROVED", "SCHEDULED"}


def _audit(db, ctx, action, entity_type, entity_id, data=None):
    audit.record(
        db,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        organization_id=ctx.org_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
        data=data,
    )


def _flush_or_conflict(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as e:
        db.rollback()
        if getattr(e.orig, "sqlstate", None) == EXCLUSION_VIOLATION:
            raise Conflict(
                "The resource is already booked for an overlapping period", code="booking_conflict"
            ) from None
        raise


# ------------------------------------------------------------------ resources


def get_resource(db, ctx, resource_id, *, lock=False) -> Resource:
    stmt = select(Resource).where(
        Resource.organization_id == ctx.org_id, Resource.id == resource_id
    )
    if lock:
        stmt = stmt.with_for_update()
    r = db.scalar(stmt)
    if r is None:
        raise NotFound("Resource not found")
    return r


def list_resources(db, ctx, resource_type=None, include_inactive=False):
    stmt = select(Resource).where(Resource.organization_id == ctx.org_id)
    if resource_type:
        stmt = stmt.where(Resource.resource_type == resource_type)
    if not include_inactive:
        stmt = stmt.where(Resource.status == "ACTIVE")
    return db.scalars(stmt.order_by(Resource.name)).all()


def create_resource(db, ctx, body: ResourceCreate) -> Resource:
    ctx.require(Perm.BOOKINGS_MANAGE_RESOURCES)
    r = Resource(organization_id=ctx.org_id, **body.model_dump(mode="json"))
    db.add(r)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Resource name already exists", code="resource_exists") from None
    _audit(db, ctx, "resource.created", "resource", r.id, {"name": r.name})
    return r


def update_resource(db, ctx, resource_id, body: ResourceUpdate) -> Resource:
    ctx.require(Perm.BOOKINGS_MANAGE_RESOURCES)
    r = get_resource(db, ctx, resource_id, lock=True)
    changes = body.model_dump(exclude_unset=True, mode="json")
    for k, v in changes.items():
        if v is None and k not in ("location", "capacity"):
            raise UnprocessableEntity(f"{k} cannot be null")
        setattr(r, k, v)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Resource name already exists", code="resource_exists") from None
    # Deactivation keeps existing bookings; they are reviewed by the office manager.
    _audit(db, ctx, "resource.updated", "resource", r.id, changes)
    return r


def availability(db, ctx, starts_at, ends_at, resource_type=None, min_capacity=None):
    if ends_at <= starts_at:
        raise UnprocessableEntity("to must be after from", code="invalid_period")
    stmt = select(Resource).where(
        Resource.organization_id == ctx.org_id, Resource.status == "ACTIVE"
    )
    if resource_type:
        stmt = stmt.where(Resource.resource_type == resource_type)
    if min_capacity:
        stmt = stmt.where(Resource.capacity >= min_capacity)
    resources = db.scalars(stmt.order_by(Resource.name)).all()
    busy = set(
        db.scalars(
            select(Booking.resource_id).where(
                Booking.organization_id == ctx.org_id,
                Booking.status.in_(ACTIVE_STATUSES),
                Booking.period.op("&&")(func.tstzrange(starts_at, ends_at, "[)")),
            )
        )
    )
    return [(r, r.id not in busy) for r in resources]


# ------------------------------------------------------------------ bookings


def _settings(db, ctx) -> BookingSettings:
    return modules.module_settings(db, ctx.org_id, MODULE_ID)  # type: ignore[return-value]


def _check_window(db, ctx, r: Resource, starts_at, ends_at) -> None:
    now = datetime.now(UTC)
    if starts_at < now - _CLOCK_SKEW:
        raise UnprocessableEntity("Cannot book in the past", code="booking_in_past")
    if starts_at > now + timedelta(days=_settings(db, ctx).max_days_ahead):
        raise UnprocessableEntity("Booking is too far ahead", code="booking_too_far_ahead")
    if ends_at - starts_at > timedelta(minutes=r.max_booking_minutes):
        raise UnprocessableEntity(
            "Booking exceeds the maximum duration for this resource",
            code="booking_too_long",
            details={"max_minutes": r.max_booking_minutes},
        )


def _check_event_link(db, ctx, event_id: uuid.UUID) -> None:
    if not modules.is_enabled(db, ctx.org_id, "events"):
        raise UnprocessableEntity("Events module is disabled", code="module_disabled")
    # Public contract of the events module; Booking never touches event internals.
    from app.modules.events import service as events

    ev = events.get_visible(db, ctx, event_id)  # 404 for foreign / invisible events
    if not events.can_link_resources(ctx, ev):
        raise Forbidden(
            "Only the event organizer can book resources for it", code="permission_denied"
        )
    if ev.status not in _LINKABLE_EVENT_STATUSES:
        raise InvalidState(f"Cannot book resources for an event in status {ev.status}")
    if "booking" not in ev.capabilities:
        raise InvalidState(
            "Event does not have the booking capability", code="booking_capability_missing"
        )


def get_booking(db, ctx, booking_id, *, lock=False) -> Booking:
    stmt = select(Booking).where(Booking.organization_id == ctx.org_id, Booking.id == booking_id)
    if lock:
        stmt = stmt.with_for_update()
    b = db.scalar(stmt)
    if b is None:
        raise NotFound("Booking not found")
    return b


def create_booking(db, ctx, body: BookingCreate) -> Booking:
    ctx.require(Perm.BOOKINGS_CREATE)
    r = get_resource(db, ctx, body.resource_id)
    if r.status != "ACTIVE":
        raise InvalidState("Resource is not available for booking", code="resource_inactive")
    _check_window(db, ctx, r, body.starts_at, body.ends_at)
    if body.attendee_count and r.capacity and body.attendee_count > r.capacity:
        raise UnprocessableEntity(
            "attendee_count exceeds resource capacity",
            code="capacity_exceeded",
            details={"capacity": r.capacity},
        )
    if body.event_id is not None:
        _check_event_link(db, ctx, body.event_id)
    _check_calendar_available(db, r)
    b = Booking(
        organization_id=ctx.org_id,
        resource_id=r.id,
        user_id=ctx.user_id,
        event_id=body.event_id,
        kind="RESERVATION",
        purpose=body.purpose,
        attendee_count=body.attendee_count,
        starts_at=body.starts_at,
        ends_at=body.ends_at,
        timezone=body.timezone or ctx.organization.timezone,
        status=_initial_status(r),
    )
    db.add(b)
    _flush_or_conflict(db)
    _after_write(db, ctx, r, b)
    _audit(
        db,
        ctx,
        "booking.created",
        "booking",
        b.id,
        {
            "resource_id": str(r.id),
            "starts_at": b.starts_at.isoformat(),
            "ends_at": b.ends_at.isoformat(),
            "status": b.status,
        },
    )
    return b


def _is_external(r: Resource) -> bool:
    return r.calendar_mode == "EXTERNAL"


def _initial_status(r: Resource) -> str:
    # A local insert does not make an external reservation real (spec 9.4).
    return "PENDING_EXTERNAL" if _is_external(r) else "CONFIRMED"


def _check_calendar_available(db, r: Resource) -> None:
    if not _is_external(r):
        return
    conn = db.get(CalendarConnection, r.calendar_connection_id)
    if conn is None or conn.status != "ACTIVE":
        raise Conflict(
            "The calendar that owns this resource is not connected; the booking "
            "cannot be confirmed now",
            code="calendar_unavailable",
            details={"connection_status": conn.status if conn else None},
        )


def _after_write(db, ctx, r: Resource, b: Booking) -> None:
    if _is_external(r):
        sync.request_sync(db, b, ctx.correlation_id)


def create_block(db, ctx, body: BlockCreate) -> Booking:
    """Administrative block (maintenance etc.). Fails on overlap with existing
    bookings: the manager must cancel those explicitly, so nobody loses a
    reservation silently."""
    ctx.require(Perm.BOOKINGS_MANAGE_RESOURCES)
    r = get_resource(db, ctx, body.resource_id)
    _check_calendar_available(db, r)
    b = Booking(
        organization_id=ctx.org_id,
        resource_id=r.id,
        user_id=ctx.user_id,
        kind="BLOCK",
        purpose=body.purpose,
        starts_at=body.starts_at,
        ends_at=body.ends_at,
        timezone=ctx.organization.timezone,
        status=_initial_status(r),
    )
    db.add(b)
    _flush_or_conflict(db)
    _after_write(db, ctx, r, b)
    _audit(db, ctx, "booking.blocked", "booking", b.id, {"resource_id": str(r.id)})
    return b


def _can_modify(ctx, b: Booking) -> bool:
    return b.user_id == ctx.user_id or ctx.has(Perm.BOOKINGS_MANAGE_RESOURCES)


def _reject_external_owned(b: Booking) -> None:
    if b.kind == "EXTERNAL":
        raise Conflict(
            "This booking comes from the external calendar; change it there", code="external_owned"
        )


def cancel_booking(db, ctx, booking_id, reason=None) -> Booking:
    b = get_booking(db, ctx, booking_id, lock=True)
    if not _can_modify(ctx, b):
        raise Forbidden(
            "Only the booking owner or an office manager can cancel it", code="permission_denied"
        )
    _reject_external_owned(b)
    if b.status not in ACTIVE_STATUSES:
        raise InvalidState(f"Booking in status {b.status} cannot be cancelled")
    b.status = "CANCELLED"
    b.cancelled_at = datetime.now(UTC)
    b.cancelled_by_user_id = ctx.user_id
    b.cancel_reason = reason
    db.flush()
    if b.external_sync is not None:  # the provider may hold the event: remove it
        sync.request_sync(db, b, ctx.correlation_id)
    _audit(db, ctx, "booking.cancelled", "booking", b.id, {"reason": reason})
    return b


def reschedule_booking(db, ctx, booking_id, body: BookingReschedule) -> Booking:
    b = get_booking(db, ctx, booking_id, lock=True)
    if not _can_modify(ctx, b):
        raise Forbidden(
            "Only the booking owner or an office manager can change it", code="permission_denied"
        )
    _reject_external_owned(b)
    if b.status not in ("CONFIRMED", "PENDING_EXTERNAL"):
        raise InvalidState(f"Booking in status {b.status} cannot be rescheduled")
    r = get_resource(db, ctx, b.resource_id)
    if b.kind == "RESERVATION":
        _check_window(db, ctx, r, body.starts_at, body.ends_at)
    _check_calendar_available(db, r)
    old = (b.starts_at.isoformat(), b.ends_at.isoformat())
    b.starts_at, b.ends_at = body.starts_at, body.ends_at
    if _is_external(r):
        b.status = "PENDING_EXTERNAL"  # the new period needs the calendar's confirmation
    _flush_or_conflict(db)
    _after_write(db, ctx, r, b)
    _audit(
        db,
        ctx,
        "booking.rescheduled",
        "booking",
        b.id,
        {"from": old, "to": (b.starts_at.isoformat(), b.ends_at.isoformat())},
    )
    return b


def retry_sync(db, ctx, booking_id) -> Booking:
    """SYNC_ERROR -> PENDING_EXTERNAL and push again; or re-push a failed delete."""
    b = get_booking(db, ctx, booking_id, lock=True)
    if not _can_modify(ctx, b):
        raise Forbidden(
            "Only the booking owner or an office manager can retry it", code="permission_denied"
        )
    if b.external_sync != "FAILED":
        raise InvalidState(
            "Booking has no failed calendar synchronization", code="nothing_to_retry"
        )
    r = get_resource(db, ctx, b.resource_id)
    if b.status == "SYNC_ERROR":
        _check_calendar_available(db, r)
        b.status = "PENDING_EXTERNAL"
    sync.request_sync(db, b, ctx.correlation_id)
    _audit(db, ctx, "booking.sync_retried", "booking", b.id)
    return b


def list_bookings(
    db,
    ctx,
    *,
    resource_id=None,
    event_id=None,
    mine=False,
    status=None,
    starts_from=None,
    starts_to=None,
    limit=50,
    offset=0,
    sync_failed=False,
):
    stmt = select(Booking).where(Booking.organization_id == ctx.org_id)
    if resource_id:
        stmt = stmt.where(Booking.resource_id == resource_id)
    if event_id:
        stmt = stmt.where(Booking.event_id == event_id)
    if mine:
        stmt = stmt.where(Booking.user_id == ctx.user_id)
    if status:
        stmt = stmt.where(Booking.status == status)
    if sync_failed:
        stmt = stmt.where(Booking.external_sync == "FAILED")
    if starts_from:
        stmt = stmt.where(Booking.ends_at > starts_from)
    if starts_to:
        stmt = stmt.where(Booking.starts_at < starts_to)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    items = db.scalars(
        stmt.order_by(Booking.starts_at, Booking.id).limit(limit).offset(offset)
    ).all()
    return items, total


# ------------------------------------------------------------------ subscriptions


def on_event_cancelled(db: Session, payload: dict) -> None:
    """Cancelling an event releases every confirmed booking made for it, in the
    same transaction as the cancellation."""
    rows = db.execute(
        update(Booking)
        .where(
            Booking.organization_id == payload["organization_id"],
            Booking.event_id == payload["event_id"],
            Booking.status.in_(ACTIVE_STATUSES),
        )
        .values(
            status="CANCELLED",
            cancelled_at=datetime.now(UTC),
            cancelled_by_user_id=payload["actor_user_id"],
            cancel_reason="event cancelled",
            version=Booking.version + 1,
        )
        .returning(Booking.id, Booking.external_sync)
        .execution_options(synchronize_session=False)
    ).all()
    for bid, ext in rows:
        if ext is not None:
            # Compensation: the external calendar event is removed asynchronously.
            b = db.get(Booking, bid, populate_existing=True)
            sync.request_sync(db, b, payload.get("correlation_id"))
        audit.record(
            db,
            action="booking.cancelled",
            entity_type="booking",
            entity_id=bid,
            organization_id=payload["organization_id"],
            actor_user_id=payload["actor_user_id"],
            correlation_id=payload.get("correlation_id"),
            data={"reason": "event cancelled", "event_id": str(payload["event_id"])},
        )
