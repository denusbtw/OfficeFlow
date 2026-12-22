import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import audit, contracts, modules, outbox
from app.core.errors import (
    Conflict,
    Forbidden,
    InvalidState,
    NotFound,
    PreconditionFailed,
    UnprocessableEntity,
)
from app.core.models import Department, Membership, Organization
from app.core.permissions import Perm
from app.modules.booking import sync
from app.modules.booking.models import (
    ACTIVE_STATUSES,
    Booking,
    BookingWaitlist,
    CalendarConnection,
    DepartmentQuota,
    FloorPlan,
    Resource,
)
from app.modules.booking.schemas import (
    BlockCreate,
    BookingCreate,
    BookingOut,
    BookingReschedule,
    BookingSettings,
    DepartmentQuotaCreate,
    FloorPlanCreate,
    RecurringBookingCreate,
    ResourceCreate,
    ResourceUpdate,
    WaitlistCreate,
)

MODULE_ID = "booking"
EXCLUSION_VIOLATION = "23P01"
_CLOCK_SKEW = timedelta(minutes=5)
_CHECKIN_EARLY = timedelta(minutes=15)
# A room for an event that has already started is booked on its own.
_CLOSED_EVENT_STATUSES = contracts.FINISHED | {"ACTIVE"}
OUTBOX_WAITLIST_PROMOTED = "booking.waitlist_promoted"
OUTBOX_NO_SHOW = "booking.no_show_released"
OUTBOX_EVENT_RESCHEDULE = "booking.event_rescheduled_booking"
OUTBOX_RESOURCE_UNAVAILABLE = "booking.resource_unavailable"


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


# ------------------------------------------------------------------ floor plans


def list_floor_plans(db, ctx) -> list[FloorPlan]:
    return list(
        db.scalars(
            select(FloorPlan)
            .where(FloorPlan.organization_id == ctx.org_id)
            .order_by(FloorPlan.floor, FloorPlan.name)
        )
    )


def get_floor_plan(db, ctx, floor_plan_id: uuid.UUID) -> FloorPlan:
    fp = db.scalar(
        select(FloorPlan).where(
            FloorPlan.organization_id == ctx.org_id, FloorPlan.id == floor_plan_id
        )
    )
    if fp is None:
        raise NotFound("Floor plan not found")
    return fp


def create_floor_plan(db, ctx, body: FloorPlanCreate) -> FloorPlan:
    ctx.require(Perm.BOOKINGS_MANAGE_RESOURCES)
    fp = FloorPlan(organization_id=ctx.org_id, **body.model_dump())
    db.add(fp)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Floor plan name already exists", code="floor_plan_exists") from None
    _audit(db, ctx, "floor_plan.created", "floor_plan", fp.id, {"name": fp.name})
    return fp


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


def list_resources(db, ctx, resource_type=None, include_inactive=False, floor_plan_id=None):
    stmt = select(Resource).where(Resource.organization_id == ctx.org_id)
    if resource_type:
        stmt = stmt.where(Resource.resource_type == resource_type)
    if floor_plan_id:
        stmt = stmt.where(Resource.floor_plan_id == floor_plan_id)
    if not include_inactive:
        stmt = stmt.where(Resource.status == "ACTIVE")
    return db.scalars(stmt.order_by(Resource.name)).all()


def create_resource(db, ctx, body: ResourceCreate) -> Resource:
    ctx.require(Perm.BOOKINGS_MANAGE_RESOURCES)
    if body.floor_plan_id is not None:
        get_floor_plan(db, ctx, body.floor_plan_id)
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
    nullable = (
        "location",
        "capacity",
        "custom_type",
        "floor",
        "zone",
        "floor_plan_id",
        "map_x",
        "map_y",
    )
    if "floor_plan_id" in changes and body.floor_plan_id is not None:
        get_floor_plan(db, ctx, body.floor_plan_id)
    was_shared, old_capacity, old_status = r.is_shared_capacity, r.capacity, r.status
    for k, v in changes.items():
        if v is None and k not in nullable:
            raise UnprocessableEntity(f"{k} cannot be null")
        setattr(r, k, v)
    if r.is_shared_capacity and r.capacity is None:
        raise UnprocessableEntity("is_shared_capacity requires capacity to be set")
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Resource name already exists", code="resource_exists") from None
    if (r.is_shared_capacity, r.capacity) != (was_shared, old_capacity):
        _revalidate_capacity(db, r)
    # Deactivation keeps existing bookings; their owners are told to check them.
    if old_status == "ACTIVE" and r.status != "ACTIVE":
        _notify_resource_unavailable(db, ctx, r)
    _audit(db, ctx, "resource.updated", "resource", r.id, changes)
    return r


def _peak(rows, starts_at: datetime, ends_at: datetime) -> int:
    """Highest number of seats taken at any instant of [starts_at, ends_at).
    `rows` are (starts_at, ends_at, seats); back-to-back bookings do not add up."""
    edges: list[tuple[datetime, int]] = []
    for s_at, e_at, seats in rows:
        s_at, e_at = max(s_at, starts_at), min(e_at, ends_at)
        if s_at < e_at:
            edges += [(s_at, seats), (e_at, -seats)]
    used = peak = 0
    for _, delta in sorted(edges):  # at the same instant, releases sort first
        used += delta
        peak = max(peak, used)
    return peak


def _revalidate_capacity(db: Session, r: Resource) -> None:
    """A capacity or sharing-mode change must not invalidate current bookings."""
    now = datetime.now(UTC)
    future = db.scalars(
        select(Booking)
        .where(
            Booking.resource_id == r.id,
            Booking.status.in_(ACTIVE_STATUSES),
            Booking.kind == "RESERVATION",
            Booking.ends_at > now,
        )
        .with_for_update()
    ).all()
    if r.is_shared_capacity and r.capacity is not None:
        rows = [(b.starts_at, b.ends_at, b.attendee_count or 1) for b in future]
        if rows and _peak(rows, min(x[0] for x in rows), max(x[1] for x in rows)) > r.capacity:
            raise Conflict(
                "Current bookings need more seats than the new capacity",
                code="capacity_below_booked",
            )
    for b in future:
        b.is_shared_capacity = r.is_shared_capacity
    try:
        db.flush()  # the exclusion constraint rejects overlaps on a now exclusive resource
    except IntegrityError as e:
        db.rollback()
        if getattr(e.orig, "sqlstate", None) != EXCLUSION_VIOLATION:
            raise
        raise Conflict(
            "Overlapping bookings exist; the resource cannot become exclusive",
            code="capacity_below_booked",
        ) from None


def _notify_resource_unavailable(db: Session, ctx, r: Resource) -> None:
    ids = db.scalars(
        select(Booking.id).where(
            Booking.resource_id == r.id,
            Booking.status.in_(ACTIVE_STATUSES),
            Booking.kind == "RESERVATION",
            Booking.ends_at > datetime.now(UTC),
        )
    ).all()
    for bid in ids:
        outbox.emit(
            db,
            organization_id=ctx.org_id,
            event_type=OUTBOX_RESOURCE_UNAVAILABLE,
            payload={"booking_id": str(bid)},
            correlation_id=ctx.correlation_id,
        )


def _shared_used_and_blocked(
    db: Session,
    resource_id: uuid.UUID,
    starts_at: datetime,
    ends_at: datetime,
    *,
    exclude_booking_id: uuid.UUID | None = None,
) -> tuple[int, bool]:
    """Return (booked_seats, has_block) overlapping [starts_at, ends_at)."""
    cond = [
        Booking.resource_id == resource_id,
        Booking.status.in_(ACTIVE_STATUSES),
        Booking.period.op("&&")(func.tstzrange(starts_at, ends_at, "[)")),
    ]
    if exclude_booking_id is not None:
        cond.append(Booking.id != exclude_booking_id)
    rows = db.execute(
        select(Booking.kind, Booking.attendee_count, Booking.starts_at, Booking.ends_at).where(
            *cond
        )
    ).all()
    blocked = any(row.kind == "BLOCK" for row in rows)
    used = _peak(
        [(x.starts_at, x.ends_at, x.attendee_count or 1) for x in rows if x.kind != "BLOCK"],
        starts_at,
        ends_at,
    )
    return used, blocked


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
    overlapping = db.execute(
        select(
            Booking.resource_id,
            Booking.kind,
            Booking.attendee_count,
            Booking.starts_at,
            Booking.ends_at,
        ).where(
            Booking.organization_id == ctx.org_id,
            Booking.status.in_(ACTIVE_STATUSES),
            Booking.period.op("&&")(func.tstzrange(starts_at, ends_at, "[)")),
        )
    ).all()
    busy_exclusive: set[uuid.UUID] = set()
    seats: dict[uuid.UUID, list] = {}
    blocked_shared: set[uuid.UUID] = set()
    for rid, kind, cnt, s_at, e_at in overlapping:
        busy_exclusive.add(rid)
        if kind == "BLOCK":
            blocked_shared.add(rid)
        else:
            seats.setdefault(rid, []).append((s_at, e_at, cnt or 1))
    used_shared = {rid: _peak(rows, starts_at, ends_at) for rid, rows in seats.items()}

    out = []
    for r in resources:
        if r.is_shared_capacity and r.capacity is not None:
            rem = 0 if r.id in blocked_shared else max(0, r.capacity - used_shared.get(r.id, 0))
            ok = rem >= (min_capacity or 1)
            out.append((r, ok, rem))
        else:
            ok = r.id not in busy_exclusive
            out.append((r, ok, r.capacity if ok else 0))
    return out


# ------------------------------------------------------------------ bookings


def _settings(db, org_id: uuid.UUID) -> BookingSettings:
    return modules.module_settings(db, org_id, MODULE_ID)  # type: ignore[return-value]


def _check_window(db, org_id: uuid.UUID, r: Resource, starts_at, ends_at) -> None:
    now = datetime.now(UTC)
    if starts_at < now - _CLOCK_SKEW:
        raise UnprocessableEntity("Cannot book in the past", code="booking_in_past")
    if starts_at > now + timedelta(days=_settings(db, org_id).max_days_ahead):
        raise UnprocessableEntity("Booking is too far ahead", code="booking_too_far_ahead")
    if ends_at - starts_at > timedelta(minutes=r.max_booking_minutes):
        raise UnprocessableEntity(
            "Booking exceeds the maximum duration for this resource",
            code="booking_too_long",
            details={"max_minutes": r.max_booking_minutes},
        )


def _check_quota(db, org_id: uuid.UUID, user_id: uuid.UUID, additional: int = 1) -> None:
    limit = _settings(db, org_id).max_active_bookings_per_user
    if limit is None:
        return
    now = datetime.now(UTC)
    active = db.scalar(
        select(func.count())
        .select_from(Booking)
        .where(
            Booking.organization_id == org_id,
            Booking.kind == "RESERVATION",
            Booking.status.in_(ACTIVE_STATUSES),
            Booking.ends_at > now,
            or_(Booking.user_id == user_id, Booking.booked_for_user_id == user_id),
        )
    )
    if active + additional > limit:
        raise Conflict(
            f"Active booking quota of {limit} exceeded",
            code="booking_quota_exceeded",
            details={"limit": limit, "active": active},
        )


def _check_priority(r: Resource, priority: int, ctx) -> None:
    if priority < r.min_priority and not ctx.has(Perm.BOOKINGS_MANAGE_RESOURCES):
        raise Forbidden(
            f"This resource requires booking priority >= {r.min_priority}",
            code="booking_priority_required",
            details={"min_priority": r.min_priority, "priority": priority},
        )


def _check_department_quota(
    db: Session,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    r: Resource,
    periods: list[tuple[datetime, datetime]],
) -> None:
    """Enforce per-department active booking and weekly hour quotas (BK-07)."""
    dept_id = db.scalar(
        select(Membership.department_id).where(
            Membership.organization_id == org_id,
            Membership.user_id == user_id,
            Membership.status == "ACTIVE",
        )
    )
    if dept_id is None:
        return
    quotas = db.scalars(
        select(DepartmentQuota)
        .where(
            DepartmentQuota.organization_id == org_id,
            DepartmentQuota.department_id == dept_id,
            or_(
                DepartmentQuota.resource_type.is_(None),
                DepartmentQuota.resource_type == r.resource_type,
            ),
        )
        .with_for_update()
    ).all()
    if not quotas:
        return
    dept_users = select(Membership.user_id).where(
        Membership.organization_id == org_id,
        Membership.department_id == dept_id,
        Membership.status == "ACTIVE",
    )
    now = datetime.now(UTC)
    for q in quotas:
        stmt = select(Booking).where(
            Booking.organization_id == org_id,
            Booking.kind == "RESERVATION",
            Booking.status.in_(ACTIVE_STATUSES + ("PENDING_APPROVAL",)),
            or_(Booking.user_id.in_(dept_users), Booking.booked_for_user_id.in_(dept_users)),
        )
        if q.resource_type is not None:
            stmt = stmt.join(Resource, Resource.id == Booking.resource_id).where(
                Resource.resource_type == q.resource_type
            )
        if q.max_active_bookings is not None:
            active_cnt = len(db.scalars(stmt.where(Booking.ends_at > now)).all())
            if active_cnt + len(periods) > q.max_active_bookings:
                raise Conflict(
                    f"Department active booking quota ({q.max_active_bookings}) exceeded",
                    code="department_quota_exceeded",
                    details={"limit": q.max_active_bookings, "active": active_cnt},
                )
        if q.max_hours_per_week is not None:
            by_week: dict[tuple[int, int], float] = {}
            for s_at, e_at in periods:
                wk = (s_at.isocalendar().year, s_at.isocalendar().week)
                by_week[wk] = by_week.get(wk, 0.0) + (e_at - s_at).total_seconds() / 3600.0
            existing = db.scalars(stmt).all()
            for (yr, iso_wk), add_hrs in by_week.items():
                used_hrs = sum(
                    (b.ends_at - b.starts_at).total_seconds() / 3600.0
                    for b in existing
                    if (b.starts_at.isocalendar().year, b.starts_at.isocalendar().week)
                    == (yr, iso_wk)
                )
                if used_hrs + add_hrs > q.max_hours_per_week + 1e-6:
                    raise Conflict(
                        f"Department weekly booking quota ({q.max_hours_per_week}h) exceeded",
                        code="department_quota_exceeded",
                        details={
                            "limit_hours": q.max_hours_per_week,
                            "used_hours": round(used_hrs, 2),
                            "requested_hours": round(add_hrs, 2),
                        },
                    )


def _check_delegate(db, org_id: uuid.UUID, target_user_id: uuid.UUID) -> None:
    ok = db.scalar(
        select(Membership.id).where(
            Membership.organization_id == org_id,
            Membership.user_id == target_user_id,
            Membership.status == "ACTIVE",
            Membership.kind == "MEMBER",
        )
    )
    if ok is None:
        raise UnprocessableEntity(
            "Delegated user is not an active member of this organization", code="unknown_users"
        )


def _check_event_link(db, ctx, event_id: uuid.UUID) -> None:
    contracts.require_linkable_event(
        db,
        ctx,
        event_id,
        capability="booking",
        action="book resources for",
        refused_statuses=_CLOSED_EVENT_STATUSES,
    )


def _check_shared_capacity(
    db: Session,
    r: Resource,
    starts_at: datetime,
    ends_at: datetime,
    attendee_count: int | None,
    *,
    exclude_booking_id: uuid.UUID | None = None,
) -> None:
    if not r.is_shared_capacity:
        return
    used, blocked = _shared_used_and_blocked(
        db, r.id, starts_at, ends_at, exclude_booking_id=exclude_booking_id
    )
    need = attendee_count or 1
    if blocked or (r.capacity is not None and used + need > r.capacity):
        raise Conflict(
            "The resource does not have enough remaining capacity for this period",
            code="booking_conflict",
            details={"capacity": r.capacity, "used": used, "requested": need},
        )


def get_booking(db, ctx, booking_id, *, lock=False) -> Booking:
    stmt = select(Booking).where(Booking.organization_id == ctx.org_id, Booking.id == booking_id)
    if lock:
        stmt = stmt.with_for_update()
    b = db.scalar(stmt)
    if b is None:
        raise NotFound("Booking not found")
    return b


def mask_bookings(db: Session, ctx, items: list[Booking]) -> list[BookingOut]:
    """B9: mask purpose and event_id for INVITE_ONLY events when caller is not invited/admin."""
    if not items:
        return []
    event_ids = {b.event_id for b in items if b.event_id is not None}
    private_hidden = (
        set()
        if ctx.has(Perm.BOOKINGS_MANAGE_RESOURCES)
        else contracts.events().hidden(db, ctx, event_ids)
    )

    out: list[BookingOut] = []
    for b in items:
        dto = BookingOut.model_validate(b)
        if (
            b.event_id in private_hidden
            and b.user_id != ctx.user_id
            and b.booked_for_user_id != ctx.user_id
        ):
            dto = dto.model_copy(update={"purpose": "Private event", "event_id": None})
        out.append(dto)
    return out


def create_booking(db, ctx, body: BookingCreate) -> Booking:
    ctx.require(Perm.BOOKINGS_CREATE)
    # B1: lock Resource to serialize status/capacity/block checks.
    r = get_resource(db, ctx, body.resource_id, lock=True)
    if r.status != "ACTIVE":
        raise InvalidState("Resource is not available for booking", code="resource_inactive")
    _check_window(db, ctx.org_id, r, body.starts_at, body.ends_at)
    if body.attendee_count and r.capacity and body.attendee_count > r.capacity:
        raise UnprocessableEntity(
            "attendee_count exceeds resource capacity",
            code="capacity_exceeded",
            details={"capacity": r.capacity},
        )
    if body.booked_for_user_id is not None:
        _check_delegate(db, ctx.org_id, body.booked_for_user_id)
    _check_priority(r, body.priority, ctx)
    _check_quota(db, ctx.org_id, body.booked_for_user_id or ctx.user_id)
    _check_department_quota(
        db, ctx.org_id, body.booked_for_user_id or ctx.user_id, r, [(body.starts_at, body.ends_at)]
    )
    if body.event_id is not None:
        _check_event_link(db, ctx, body.event_id)
    _check_calendar_available(db, r)
    initial_status = _initial_status_for(r, ctx)
    if initial_status != "PENDING_APPROVAL":
        _check_shared_capacity(db, r, body.starts_at, body.ends_at, body.attendee_count)
    b = Booking(
        organization_id=ctx.org_id,
        resource_id=r.id,
        user_id=ctx.user_id,
        booked_for_user_id=body.booked_for_user_id,
        event_id=body.event_id,
        kind="RESERVATION",
        purpose=body.purpose,
        attendee_count=body.attendee_count,
        is_shared_capacity=r.is_shared_capacity,
        starts_at=body.starts_at,
        ends_at=body.ends_at,
        timezone=body.timezone or ctx.organization.timezone,
        status=initial_status,
        priority=body.priority,
    )
    db.add(b)
    _flush_or_conflict(db)
    if b.status != "PENDING_APPROVAL":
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
            "booked_for_user_id": str(b.booked_for_user_id) if b.booked_for_user_id else None,
        },
    )
    return b


def create_recurring_bookings(db, ctx, body: RecurringBookingCreate) -> list[Booking]:
    ctx.require(Perm.BOOKINGS_CREATE)
    r = get_resource(db, ctx, body.resource_id, lock=True)
    if r.status != "ACTIVE":
        raise InvalidState("Resource is not available for booking", code="resource_inactive")
    if body.attendee_count and r.capacity and body.attendee_count > r.capacity:
        raise UnprocessableEntity(
            "attendee_count exceeds resource capacity",
            code="capacity_exceeded",
            details={"capacity": r.capacity},
        )
    if body.booked_for_user_id is not None:
        _check_delegate(db, ctx.org_id, body.booked_for_user_id)
    _check_quota(db, ctx.org_id, body.booked_for_user_id or ctx.user_id, additional=body.count)
    _check_calendar_available(db, r)
    step_days = body.interval if body.freq == "DAILY" else body.interval * 7
    # Repeat the local wall-clock time, so 10:00 stays 10:00 across DST changes.
    zone = ZoneInfo(body.timezone or ctx.organization.timezone)
    local_start = body.starts_at.astimezone(zone)
    duration = body.ends_at - body.starts_at
    group_id = uuid.uuid4()
    created: list[Booking] = []
    for i in range(body.count):
        s_at = (local_start + timedelta(days=step_days * i)).astimezone(UTC)
        e_at = s_at + duration
        _check_window(db, ctx.org_id, r, s_at, e_at)
        _check_shared_capacity(db, r, s_at, e_at, body.attendee_count)
        b = Booking(
            organization_id=ctx.org_id,
            resource_id=r.id,
            user_id=ctx.user_id,
            booked_for_user_id=body.booked_for_user_id,
            recurrence_group_id=group_id,
            kind="RESERVATION",
            purpose=body.purpose,
            attendee_count=body.attendee_count,
            is_shared_capacity=r.is_shared_capacity,
            starts_at=s_at,
            ends_at=e_at,
            timezone=body.timezone or ctx.organization.timezone,
            status=_initial_status(r),
        )
        db.add(b)
        _flush_or_conflict(db)
        _after_write(db, ctx, r, b)
        created.append(b)
    _audit(
        db,
        ctx,
        "booking.recurring_created",
        "booking",
        group_id,
        {"resource_id": str(r.id), "count": len(created), "freq": body.freq},
    )
    return created


def _is_external(r: Resource) -> bool:
    return r.calendar_mode == "EXTERNAL"


def _initial_status(r: Resource) -> str:
    # A local insert does not make an external reservation real (spec 9.4).
    return "PENDING_EXTERNAL" if _is_external(r) else "CONFIRMED"


def _initial_status_for(r: Resource, ctx) -> str:
    if r.requires_approval and not ctx.has(Perm.BOOKINGS_MANAGE_RESOURCES):
        return "PENDING_APPROVAL"
    return _initial_status(r)


def approve_booking(db: Session, ctx, booking_id: uuid.UUID, comment: str | None = None) -> Booking:
    ctx.require(Perm.BOOKINGS_MANAGE_RESOURCES)
    b = get_booking(db, ctx, booking_id, lock=True)
    if b.status != "PENDING_APPROVAL":
        raise InvalidState(f"Booking in status {b.status} is not awaiting approval")
    if b.user_id == ctx.user_id:
        raise Forbidden("Cannot approve your own booking request", code="self_approval_forbidden")
    r = get_resource(db, ctx, b.resource_id, lock=True)
    if r.status != "ACTIVE":
        raise InvalidState("Resource is not active", code="resource_inactive")
    _check_calendar_available(db, r)
    _check_shared_capacity(db, r, b.starts_at, b.ends_at, b.attendee_count, exclude_booking_id=b.id)
    b.status = _initial_status(r)
    b.approved_by_user_id = ctx.user_id
    b.approved_at = datetime.now(UTC)
    b.approval_comment = comment
    _flush_or_conflict(db)
    _after_write(db, ctx, r, b)
    _audit(db, ctx, "booking.approved", "booking", b.id, {"comment": comment})
    outbox.emit(
        db,
        organization_id=ctx.org_id,
        event_type="booking.approved",
        payload={"booking_id": str(b.id), "user_id": str(b.user_id)},
        correlation_id=ctx.correlation_id,
    )
    return b


def reject_booking(db: Session, ctx, booking_id: uuid.UUID, comment: str | None = None) -> Booking:
    ctx.require(Perm.BOOKINGS_MANAGE_RESOURCES)
    b = get_booking(db, ctx, booking_id, lock=True)
    if b.status != "PENDING_APPROVAL":
        raise InvalidState(f"Booking in status {b.status} is not awaiting approval")
    b.status = "REJECTED"
    b.approved_by_user_id = ctx.user_id
    b.approved_at = datetime.now(UTC)
    b.approval_comment = comment
    db.flush()
    _audit(db, ctx, "booking.rejected", "booking", b.id, {"comment": comment})
    outbox.emit(
        db,
        organization_id=ctx.org_id,
        event_type="booking.rejected",
        payload={"booking_id": str(b.id), "user_id": str(b.user_id), "reason": comment or ""},
        correlation_id=ctx.correlation_id,
    )
    return b


def list_department_quotas(db: Session, ctx) -> list[DepartmentQuota]:
    return list(
        db.scalars(
            select(DepartmentQuota)
            .where(DepartmentQuota.organization_id == ctx.org_id)
            .order_by(DepartmentQuota.created_at)
        )
    )


def upsert_department_quota(db: Session, ctx, body: DepartmentQuotaCreate) -> DepartmentQuota:
    ctx.require(Perm.BOOKINGS_MANAGE_RESOURCES)
    dept = db.scalar(
        select(Department).where(
            Department.organization_id == ctx.org_id, Department.id == body.department_id
        )
    )
    if dept is None:
        raise NotFound("Department not found")
    rt = body.resource_type.value if body.resource_type else None
    existing = db.scalar(
        select(DepartmentQuota).where(
            DepartmentQuota.organization_id == ctx.org_id,
            DepartmentQuota.department_id == body.department_id,
            DepartmentQuota.resource_type.is_(None)
            if rt is None
            else DepartmentQuota.resource_type == rt,
        )
    )
    if existing is None:
        q = DepartmentQuota(
            organization_id=ctx.org_id,
            department_id=body.department_id,
            resource_type=rt,
            max_hours_per_week=body.max_hours_per_week,
            max_active_bookings=body.max_active_bookings,
        )
        db.add(q)
    else:
        existing.max_hours_per_week = body.max_hours_per_week
        existing.max_active_bookings = body.max_active_bookings
        q = existing
    db.flush()
    _audit(
        db,
        ctx,
        "booking.department_quota_set",
        "department_quota",
        q.id,
        {
            "department_id": str(body.department_id),
            "resource_type": rt,
            "max_hours_per_week": body.max_hours_per_week,
            "max_active_bookings": body.max_active_bookings,
        },
    )
    return q


def delete_department_quota(db: Session, ctx, quota_id: uuid.UUID) -> None:
    ctx.require(Perm.BOOKINGS_MANAGE_RESOURCES)
    q = db.scalar(
        select(DepartmentQuota).where(
            DepartmentQuota.organization_id == ctx.org_id, DepartmentQuota.id == quota_id
        )
    )
    if q is None:
        raise NotFound("Department quota not found")
    db.delete(q)
    _audit(db, ctx, "booking.department_quota_deleted", "department_quota", quota_id, {})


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
    # B1 + B2: lock resource, require ACTIVE, reject past blocks.
    r = get_resource(db, ctx, body.resource_id, lock=True)
    if r.status != "ACTIVE":
        raise InvalidState("Resource is not available for blocking", code="resource_inactive")
    if body.starts_at < datetime.now(UTC) - _CLOCK_SKEW:
        raise UnprocessableEntity("Cannot block in the past", code="booking_in_past")
    _check_calendar_available(db, r)
    if r.is_shared_capacity:
        used, blocked = _shared_used_and_blocked(db, r.id, body.starts_at, body.ends_at)
        if used > 0 or blocked:
            raise Conflict(
                "The resource is already booked for an overlapping period", code="booking_conflict"
            )
    b = Booking(
        organization_id=ctx.org_id,
        resource_id=r.id,
        user_id=ctx.user_id,
        kind="BLOCK",
        purpose=body.purpose,
        is_shared_capacity=False,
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
    return (
        b.user_id == ctx.user_id
        or b.booked_for_user_id == ctx.user_id
        or ctx.has(Perm.BOOKINGS_MANAGE_RESOURCES)
    )


def _reject_external_owned(b: Booking) -> None:
    if b.kind == "EXTERNAL":
        raise Conflict(
            "This booking comes from the external calendar; change it there", code="external_owned"
        )


def _promote_waitlist(
    db: Session,
    resource_id: uuid.UUID,
    freed_start: datetime,
    freed_end: datetime,
    correlation_id: str | None,
) -> list[Booking]:
    """Try to promote FIFO waitlist entries overlapping the freed slot."""
    r = db.scalar(select(Resource).where(Resource.id == resource_id).with_for_update())
    if r is None or r.status != "ACTIVE":
        return []
    now = datetime.now(UTC)
    entries = db.scalars(
        select(BookingWaitlist)
        .where(
            BookingWaitlist.resource_id == resource_id,
            BookingWaitlist.status == "WAITING",
            BookingWaitlist.starts_at < freed_end,
            BookingWaitlist.ends_at > freed_start,
            BookingWaitlist.ends_at > now,
        )
        .order_by(BookingWaitlist.created_at.asc(), BookingWaitlist.id.asc())
        .with_for_update()
    ).all()
    if not entries:
        return []
    org = db.get(Organization, r.organization_id)
    tz = org.timezone if org else "UTC"
    promoted: list[Booking] = []
    for entry in entries:
        # Verify user is still an active member
        active_member = db.scalar(
            select(Membership.id).where(
                Membership.organization_id == r.organization_id,
                Membership.user_id == entry.user_id,
                Membership.status == "ACTIVE",
                Membership.kind == "MEMBER",
            )
        )
        if active_member is None:
            entry.status = "CANCELLED"
            continue
        if r.is_shared_capacity:
            used, blocked = _shared_used_and_blocked(db, r.id, entry.starts_at, entry.ends_at)
            if blocked or (
                r.capacity is not None and used + (entry.attendee_count or 1) > r.capacity
            ):
                continue
        b = Booking(
            organization_id=r.organization_id,
            resource_id=r.id,
            user_id=entry.user_id,
            kind="RESERVATION",
            purpose=entry.purpose,
            attendee_count=entry.attendee_count,
            is_shared_capacity=r.is_shared_capacity,
            starts_at=entry.starts_at,
            ends_at=entry.ends_at,
            timezone=tz,
            status=_initial_status(r),
        )
        try:
            with db.begin_nested():
                db.add(b)
                db.flush()
        except IntegrityError as e:
            if getattr(e.orig, "sqlstate", None) == EXCLUSION_VIOLATION:
                continue
            raise
        entry.status = "PROMOTED"
        entry.promoted_booking_id = b.id
        if _is_external(r):
            sync.request_sync(db, b, correlation_id)
        outbox.emit(
            db,
            organization_id=r.organization_id,
            event_type=OUTBOX_WAITLIST_PROMOTED,
            payload={"booking_id": str(b.id), "resource_id": str(r.id), "user_id": str(b.user_id)},
            correlation_id=correlation_id,
        )
        audit.record(
            db,
            action="booking.waitlist_promoted",
            entity_type="booking",
            entity_id=b.id,
            organization_id=r.organization_id,
            actor_user_id=None,
            correlation_id=correlation_id,
            data={"waitlist_id": str(entry.id), "user_id": str(entry.user_id)},
        )
        promoted.append(b)
    return promoted


def cancel_booking(
    db, ctx, booking_id, reason=None, *, if_match_version: int | None = None
) -> Booking:
    b = get_booking(db, ctx, booking_id, lock=True)
    if not _can_modify(ctx, b):
        raise Forbidden(
            "Only the booking owner or an office manager can cancel it", code="permission_denied"
        )
    if if_match_version is not None and b.version != if_match_version:
        raise PreconditionFailed(
            "Booking was modified by someone else", details={"current_version": b.version}
        )
    _reject_external_owned(b)
    if b.status not in ACTIVE_STATUSES and b.status != "PENDING_APPROVAL":
        raise InvalidState(f"Booking in status {b.status} cannot be cancelled")
    b.status = "CANCELLED"
    b.cancelled_at = datetime.now(UTC)
    b.cancelled_by_user_id = ctx.user_id
    b.cancel_reason = reason
    db.flush()
    if b.external_sync is not None:  # the provider may hold the event: remove it
        sync.request_sync(db, b, ctx.correlation_id)
    _audit(db, ctx, "booking.cancelled", "booking", b.id, {"reason": reason})
    _promote_waitlist(db, b.resource_id, b.starts_at, b.ends_at, ctx.correlation_id)
    return b


def reschedule_booking(
    db, ctx, booking_id, body: BookingReschedule, *, if_match_version: int | None = None
) -> Booking:
    b = get_booking(db, ctx, booking_id, lock=True)
    if not _can_modify(ctx, b):
        raise Forbidden(
            "Only the booking owner or an office manager can change it", code="permission_denied"
        )
    if if_match_version is not None and b.version != if_match_version:
        raise PreconditionFailed(
            "Booking was modified by someone else", details={"current_version": b.version}
        )
    _reject_external_owned(b)
    if b.status not in ("CONFIRMED", "PENDING_EXTERNAL"):
        raise InvalidState(f"Booking in status {b.status} cannot be rescheduled")
    # B1 + B2: lock resource and enforce ACTIVE status on reschedule.
    r = get_resource(db, ctx, b.resource_id, lock=True)
    if r.status != "ACTIVE":
        raise InvalidState("Resource is not available for booking", code="resource_inactive")
    if b.kind == "RESERVATION":
        _check_window(db, ctx.org_id, r, body.starts_at, body.ends_at)
    _check_calendar_available(db, r)
    _check_shared_capacity(
        db, r, body.starts_at, body.ends_at, b.attendee_count, exclude_booking_id=b.id
    )
    old = (b.starts_at.isoformat(), b.ends_at.isoformat())
    old_start, old_end = b.starts_at, b.ends_at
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
    _promote_waitlist(db, b.resource_id, old_start, old_end, ctx.correlation_id)
    return b


def check_in_booking(db, ctx, booking_id) -> Booking:
    b = get_booking(db, ctx, booking_id, lock=True)
    if not _can_modify(ctx, b):
        raise Forbidden(
            "Only the booking owner or an office manager can check in", code="permission_denied"
        )
    if b.status != "CONFIRMED":
        raise InvalidState(f"Cannot check in to a booking in status {b.status}")
    now = datetime.now(UTC)
    if not (b.starts_at - _CHECKIN_EARLY <= now < b.ends_at):
        raise InvalidState("Check-in is not open for this booking", code="check_in_closed")
    if b.checked_in_at is None:
        b.checked_in_at = now
        db.flush()
        _audit(db, ctx, "booking.checked_in", "booking", b.id)
    return b


def _slot_is_free(db, r: Resource, starts_at, ends_at, attendee_count) -> bool:
    used, blocked = _shared_used_and_blocked(db, r.id, starts_at, ends_at)
    if blocked:
        return False
    if r.is_shared_capacity and r.capacity is not None:
        return used + (attendee_count or 1) <= r.capacity
    return used == 0


def join_waitlist(db, ctx, resource_id: uuid.UUID, body: WaitlistCreate) -> BookingWaitlist:
    ctx.require(Perm.BOOKINGS_CREATE)
    r = get_resource(db, ctx, resource_id)
    if r.status != "ACTIVE":
        raise InvalidState("Resource is not available for booking", code="resource_inactive")
    _check_window(db, ctx.org_id, r, body.starts_at, body.ends_at)
    if body.attendee_count and r.capacity and body.attendee_count > r.capacity:
        raise UnprocessableEntity(
            "attendee_count exceeds resource capacity", code="capacity_exceeded"
        )
    if _slot_is_free(db, r, body.starts_at, body.ends_at, body.attendee_count):
        raise Conflict("The slot is free; book it directly", code="slot_available")
    entry = BookingWaitlist(
        organization_id=ctx.org_id,
        resource_id=r.id,
        user_id=ctx.user_id,
        starts_at=body.starts_at,
        ends_at=body.ends_at,
        purpose=body.purpose,
        attendee_count=body.attendee_count,
        status="WAITING",
    )
    db.add(entry)
    db.flush()
    _audit(
        db,
        ctx,
        "booking.waitlist_joined",
        "booking_waitlist",
        entry.id,
        {"resource_id": str(r.id)},
    )
    return entry


def list_waitlist(db, ctx, resource_id: uuid.UUID) -> list[BookingWaitlist]:
    get_resource(db, ctx, resource_id)
    stmt = select(BookingWaitlist).where(
        BookingWaitlist.organization_id == ctx.org_id,
        BookingWaitlist.resource_id == resource_id,
        BookingWaitlist.status == "WAITING",
    )
    if not ctx.has(Perm.BOOKINGS_MANAGE_RESOURCES):
        stmt = stmt.where(BookingWaitlist.user_id == ctx.user_id)
    return list(db.scalars(stmt.order_by(BookingWaitlist.created_at.asc())))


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
        stmt = stmt.where(
            or_(Booking.user_id == ctx.user_id, Booking.booked_for_user_id == ctx.user_id)
        )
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


# ------------------------------------------------------------------ jobs & subscriptions


def noshow_release_job(db: Session, ctx) -> dict:
    """Release un-checked-in CONFIRMED reservations past the organization's grace window."""
    now = ctx.now
    candidates = db.scalars(
        select(Booking)
        .where(
            Booking.status == "CONFIRMED",
            Booking.kind == "RESERVATION",
            Booking.checked_in_at.is_(None),
            Booking.starts_at <= now,
            Booking.ends_at > now,
        )
        .order_by(Booking.starts_at)
        .limit(500)
        .with_for_update(skip_locked=True)
    ).all()
    released = 0
    for b in candidates:
        if not modules.is_enabled(db, b.organization_id, MODULE_ID):
            continue
        cfg = _settings(db, b.organization_id)
        if not cfg.require_checkin:
            continue
        if b.starts_at + timedelta(minutes=cfg.checkin_grace_minutes) > now:
            continue
        b.status = "NO_SHOW"
        b.cancelled_at = now
        b.cancel_reason = "no_show"
        db.flush()
        if b.external_sync is not None:
            sync.request_sync(db, b, ctx.correlation_id)
        outbox.emit(
            db,
            organization_id=b.organization_id,
            event_type=OUTBOX_NO_SHOW,
            payload={"booking_id": str(b.id), "resource_id": str(b.resource_id)},
            correlation_id=ctx.correlation_id,
        )
        audit.record(
            db,
            action="booking.no_show_released",
            entity_type="booking",
            entity_id=b.id,
            organization_id=b.organization_id,
            actor_user_id=None,
            correlation_id=ctx.correlation_id,
        )
        _promote_waitlist(db, b.resource_id, b.starts_at, b.ends_at, ctx.correlation_id)
        released += 1
    return {"released": released}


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
        .returning(
            Booking.id,
            Booking.external_sync,
            Booking.resource_id,
            Booking.starts_at,
            Booking.ends_at,
        )
        .execution_options(synchronize_session=False)
    ).all()
    for bid, ext, rid, s_at, e_at in rows:
        if ext is not None:
            # Compensation: the external calendar event is removed asynchronously.
            b = db.get(Booking, bid, populate_existing=True)
            if b is not None:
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
        _promote_waitlist(db, rid, s_at, e_at, payload.get("correlation_id"))


def on_event_rescheduled(db: Session, payload: dict) -> None:
    """Move the event's bookings with it. A booking that no longer fits is
    cancelled and its owner is told, never left at the old time silently."""
    d_start = payload["new_starts_at"] - payload["old_starts_at"]
    d_end = payload["new_ends_at"] - payload["old_ends_at"]
    if not d_start and not d_end:
        return
    rows = db.scalars(
        select(Booking)
        .where(
            Booking.organization_id == payload["organization_id"],
            Booking.event_id == payload["event_id"],
            Booking.status.in_(ACTIVE_STATUSES),
            Booking.kind == "RESERVATION",
        )
        .order_by(Booking.resource_id, Booking.starts_at)
        .with_for_update()
    ).all()
    # Moving later: move the last booking first (and the reverse), so the event's own
    # back-to-back bookings never collide with each other half-way through.
    if d_start.total_seconds() > 0:
        rows = list(reversed(rows))
    correlation_id = payload.get("correlation_id")
    for b in rows:
        r = db.scalar(select(Resource).where(Resource.id == b.resource_id).with_for_update())
        old_start, old_end = b.starts_at, b.ends_at
        new_start = old_start + d_start
        # Only a booking that ended with the event follows its new length.
        new_end = old_end + (d_end if old_end == payload["old_ends_at"] else d_start)
        if new_end <= new_start:
            new_end = new_start + (old_end - old_start)
        moved = False
        fits = r is not None and r.status == "ACTIVE"
        if r is not None and fits and r.is_shared_capacity and r.capacity is not None:
            used, blocked = _shared_used_and_blocked(
                db, r.id, new_start, new_end, exclude_booking_id=b.id
            )
            fits = not blocked and used + (b.attendee_count or 1) <= r.capacity
        if fits and r is not None:
            try:
                with db.begin_nested():
                    b.starts_at, b.ends_at = new_start, new_end
                    if _is_external(r):
                        b.status = "PENDING_EXTERNAL"
                    db.flush()
                moved = True
            except IntegrityError as e:
                if getattr(e.orig, "sqlstate", None) != EXCLUSION_VIOLATION:
                    raise
                db.refresh(b)
        if not moved:
            b.status = "CANCELLED"
            b.cancelled_at = datetime.now(UTC)
            b.cancelled_by_user_id = payload.get("actor_user_id")
            b.cancel_reason = "event rescheduled: slot unavailable"
            db.flush()
        if b.external_sync is not None or (moved and r is not None and _is_external(r)):
            sync.request_sync(db, b, correlation_id)
        audit.record(
            db,
            action="booking.rescheduled" if moved else "booking.cancelled",
            entity_type="booking",
            entity_id=b.id,
            organization_id=b.organization_id,
            actor_user_id=payload.get("actor_user_id"),
            correlation_id=correlation_id,
            data={"reason": "event rescheduled", "event_id": str(payload["event_id"])},
        )
        outbox.emit(
            db,
            organization_id=b.organization_id,
            event_type=OUTBOX_EVENT_RESCHEDULE,
            payload={"booking_id": str(b.id), "moved": moved},
            correlation_id=correlation_id,
        )
        _promote_waitlist(db, b.resource_id, old_start, old_end, correlation_id)


def on_member_deactivated(db: Session, payload: dict) -> None:
    """Offboarding: cancel future CONFIRMED/PENDING_EXTERNAL bookings for the member."""
    now = datetime.now(UTC)
    uid = payload["user_id"]
    org_id = payload["organization_id"]
    rows = db.execute(
        update(Booking)
        .where(
            Booking.organization_id == org_id,
            or_(Booking.user_id == uid, Booking.booked_for_user_id == uid),
            Booking.kind == "RESERVATION",
            Booking.status.in_(("CONFIRMED", "PENDING_EXTERNAL")),
            Booking.ends_at > now,
        )
        .values(
            status="CANCELLED",
            cancelled_at=now,
            cancelled_by_user_id=payload.get("actor_user_id"),
            cancel_reason="member deactivated",
            version=Booking.version + 1,
        )
        .returning(
            Booking.id,
            Booking.external_sync,
            Booking.resource_id,
            Booking.starts_at,
            Booking.ends_at,
        )
        .execution_options(synchronize_session=False)
    ).all()
    for bid, ext, rid, s_at, e_at in rows:
        if ext is not None:
            b = db.get(Booking, bid, populate_existing=True)
            if b is not None:
                sync.request_sync(db, b, payload.get("correlation_id"))
        audit.record(
            db,
            action="booking.cancelled",
            entity_type="booking",
            entity_id=bid,
            organization_id=org_id,
            actor_user_id=payload.get("actor_user_id"),
            correlation_id=payload.get("correlation_id"),
            data={"reason": "member deactivated", "user_id": str(uid)},
        )
        _promote_waitlist(db, rid, s_at, e_at, payload.get("correlation_id"))
