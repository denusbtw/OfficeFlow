"""Events domain logic. Services flush but never commit; the HTTP layer owns the
transaction boundary."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from sqlalchemy import and_, delete, exists, false, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.core import audit, domain_events, modules, outbox
from app.core.context import TenantContext
from app.core.errors import (
    Conflict,
    Forbidden,
    InvalidState,
    NotFound,
    PreconditionFailed,
    UnprocessableEntity,
)
from app.core.models import Department, Membership, User
from app.core.paging import fetch_page
from app.core.permissions import Perm
from app.modules.events.models import (
    Event,
    EventAttendance,
    EventGuest,
    EventParticipant,
    EventReminder,
    EventSeries,
    EventSession,
    EventTemplate,
)
from app.modules.events.schemas import (
    EventCreate,
    EventReschedule,
    EventsSettings,
    EventUpdate,
    GuestCreate,
    InviteIn,
    RsvpChoice,
    TemplateCreate,
    TemplateUpdate,
)
from app.modules.events.state import EDITABLE, INVITABLE, PUBLIC, TERMINAL, TRANSITIONS, S, target

MODULE_ID = "events"
EVENT_CANCELLED = "events.event_cancelled"
EVENT_RESCHEDULED = "events.event_rescheduled"
OUTBOX_PUBLISHED = "events.event_published"
OUTBOX_CANCELLED = "events.event_cancelled"
OUTBOX_UPDATED = "events.event_updated"
OUTBOX_ATTENDANCE_MILESTONE = "events.public_attendance_milestone"
OUTBOX_WAITLIST_PROMOTED = "events.waitlist_promoted"
OUTBOX_INVITED = "events.participants_invited"
OUTBOX_SUBMITTED = "events.event_submitted"
OUTBOX_APPROVED = "events.event_approved"
OUTBOX_REJECTED = "events.event_rejected"


def _audit(db, ctx: TenantContext, action: str, entity_id, data=None):
    audit.record(
        db,
        action=action,
        entity_type="event",
        entity_id=entity_id,
        organization_id=ctx.org_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
        data=data,
    )


def emit(db, ctx: TenantContext, event_type: str, event_id: uuid.UUID, **data) -> None:
    outbox.emit(
        db,
        organization_id=ctx.org_id,
        event_type=event_type,
        payload={"event_id": str(event_id), **data},
        correlation_id=ctx.correlation_id,
    )


def _settings(db, ctx) -> EventsSettings:
    return modules.module_settings(db, ctx.org_id, MODULE_ID)  # type: ignore[return-value]


# ------------------------------------------------------------------ visibility


def visibility_filter(ctx: TenantContext):
    """SQL predicate for events the caller may see. Used for list AND detail, so
    an invisible event is indistinguishable from a non-existent one (404)."""
    if ctx.has_org_wide(Perm.EVENTS_VIEW_ORGANIZATION):
        return Event.organization_id == ctx.org_id
    my_dept = ctx.membership.department_id
    scoped = ctx.scoped_departments(Perm.EVENTS_VIEW_DEPARTMENT) | ctx.scoped_departments(
        Perm.EVENTS_APPROVE
    )
    is_participant = exists().where(
        EventParticipant.event_id == Event.id,
        EventParticipant.user_id == ctx.user_id,
        EventParticipant.rsvp_status != "CANCELLED",
    )
    public = and_(
        Event.status.in_([s.value for s in PUBLIC]),
        # Cancelling a draft does not publish it.
        or_(Event.status != S.CANCELLED, Event.published_at.is_not(None)),
        or_(
            Event.visibility == "ORGANIZATION",
            and_(Event.visibility == "DEPARTMENT", Event.department_id == my_dept)
            if my_dept
            else false(),
            is_participant,
        ),
    )
    return and_(
        Event.organization_id == ctx.org_id,
        or_(
            Event.organizer_user_id == ctx.user_id,
            Event.department_id.in_(scoped) if scoped else false(),
            public,
        ),
    )


def get_visible(db: Session, ctx: TenantContext, event_id: uuid.UUID, *, lock=False) -> Event:
    stmt = select(Event).where(Event.id == event_id, visibility_filter(ctx))
    if lock:
        # What another request committed while this one waited must be seen.
        stmt = stmt.with_for_update(of=Event).execution_options(populate_existing=True)
    ev = db.scalar(stmt)
    if ev is None:
        raise NotFound("Event not found")
    return ev


def _is_organizer(ctx, ev: Event) -> bool:
    return ev.organizer_user_id == ctx.user_id


def _can_manage(ctx, ev: Event) -> bool:
    return _is_organizer(ctx, ev) or ctx.has(Perm.EVENTS_UPDATE, ev.department_id)


def can_link_resources(ctx: TenantContext, ev: Event) -> bool:
    """Public contract used by the Booking module."""
    return _can_manage(ctx, ev)


# ------------------------------------------------------------------ templates


def list_templates(db, ctx, include_archived=False):
    stmt = select(EventTemplate).where(
        or_(EventTemplate.organization_id.is_(None), EventTemplate.organization_id == ctx.org_id)
    )
    if not include_archived:
        stmt = stmt.where(EventTemplate.archived.is_(False))
    return db.scalars(
        stmt.order_by(EventTemplate.organization_id.nulls_first(), EventTemplate.name)
    ).all()


def _template(db, ctx, template_id) -> EventTemplate:
    t = db.scalar(
        select(EventTemplate).where(
            EventTemplate.id == template_id,
            or_(
                EventTemplate.organization_id.is_(None), EventTemplate.organization_id == ctx.org_id
            ),
        )
    )
    if t is None:
        raise UnprocessableEntity("Unknown template", code="unknown_template")
    return t


def create_template(db, ctx, body: TemplateCreate) -> EventTemplate:
    ctx.require(Perm.EVENTS_MANAGE_TEMPLATES)
    exists_ = db.scalar(
        select(EventTemplate.id).where(
            or_(
                EventTemplate.organization_id.is_(None), EventTemplate.organization_id == ctx.org_id
            ),
            EventTemplate.key == body.key,
        )
    )
    if exists_:
        raise Conflict("Template key already exists", code="template_key_taken")
    data = body.model_dump(mode="json")
    t = EventTemplate(organization_id=ctx.org_id, **data)
    db.add(t)
    db.flush()
    audit.record(
        db,
        action="event_template.created",
        entity_type="event_template",
        entity_id=t.id,
        organization_id=ctx.org_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
        data={"key": t.key},
    )
    return t


def update_template(db, ctx, template_id, body: TemplateUpdate) -> EventTemplate:
    ctx.require(Perm.EVENTS_MANAGE_TEMPLATES)
    t = db.scalar(
        select(EventTemplate)
        .where(EventTemplate.id == template_id, EventTemplate.organization_id == ctx.org_id)
        .with_for_update()
    )
    if t is None:
        # System templates are read-only; to tenants they look like "not yours".
        raise NotFound("Template not found")
    changes = body.model_dump(exclude_unset=True, mode="json")
    for k, v in changes.items():
        if v is None:
            raise UnprocessableEntity(f"{k} cannot be null")
        setattr(t, k, v)
    t.version += 1  # existing events keep their snapshot and template_version
    audit.record(
        db,
        action="event_template.updated",
        entity_type="event_template",
        entity_id=t.id,
        organization_id=ctx.org_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
        data=changes,
    )
    db.flush()
    return t


# ------------------------------------------------------------------ events


def _check_department(db, ctx, department_id):
    if department_id is None:
        return
    if (
        db.scalar(
            select(Department.id).where(
                Department.organization_id == ctx.org_id, Department.id == department_id
            )
        )
        is None
    ):
        raise UnprocessableEntity("Unknown department", code="unknown_department")
    if department_id != ctx.membership.department_id and not ctx.has(
        Perm.EVENTS_UPDATE, department_id
    ):
        raise Forbidden(
            "Cannot create or move events for another department", code="permission_denied"
        )


def _validate(ev: Event, settings: EventsSettings) -> None:
    if ev.ends_at <= ev.starts_at:
        raise UnprocessableEntity("ends_at must be after starts_at", code="invalid_period")
    if ev.registration_deadline and ev.registration_deadline > ev.starts_at:
        raise UnprocessableEntity(
            "registration_deadline must not be after starts_at", code="invalid_deadline"
        )
    if ev.visibility == "DEPARTMENT" and ev.department_id is None:
        raise UnprocessableEntity(
            "department_id is required for DEPARTMENT visibility", code="department_required"
        )
    if ev.location_mode in ("ONLINE", "HYBRID") and not ev.online_url:
        raise UnprocessableEntity(
            "online_url is required for ONLINE/HYBRID events", code="online_url_required"
        )
    if settings.max_capacity and ev.capacity and ev.capacity > settings.max_capacity:
        raise UnprocessableEntity("capacity exceeds organization limit", code="capacity_limit")


# What an event gets when it is created without a template; never stored.
NO_TEMPLATE = EventTemplate(
    category="custom",
    capabilities=[],
    requires_approval=False,
    default_duration_minutes=60,
    default_visibility="ORGANIZATION",
    archived=False,
)


def create_event(db, ctx, body: EventCreate) -> Event:
    ctx.require(Perm.EVENTS_CREATE)
    settings = _settings(db, ctx)
    tpl = _template(db, ctx, body.template_id) if body.template_id else NO_TEMPLATE
    if tpl.archived:
        raise UnprocessableEntity("Template is archived", code="template_archived")
    caps = {*tpl.capabilities, *(c.value for c in body.capabilities or [])}
    _check_department(db, ctx, body.department_id)
    ev = Event(
        organization_id=ctx.org_id,
        organizer_user_id=ctx.user_id,
        organizer_membership_id=ctx.membership.id,
        department_id=body.department_id,
        template_id=tpl.id,
        template_version=tpl.version,
        category=body.category or tpl.category,
        capabilities=sorted(caps),
        requires_approval=tpl.requires_approval or bool(body.requires_approval),
        title=body.title,
        description=body.description or "",
        visibility=body.visibility or tpl.default_visibility,
        location_mode=body.location_mode or "ONSITE",
        location_text=body.location_text,
        online_url=str(body.online_url) if body.online_url else None,
        starts_at=body.starts_at,
        ends_at=body.ends_at or body.starts_at + timedelta(minutes=tpl.default_duration_minutes),
        timezone=body.timezone or ctx.organization.timezone,
        capacity=body.capacity,
        registration_deadline=body.registration_deadline,
        status=S.DRAFT,
    )
    _validate(ev, settings)
    db.add(ev)
    db.flush()
    _audit(
        db,
        ctx,
        "event.created",
        ev.id,
        {"title": ev.title, "template_id": str(ev.template_id) if ev.template_id else None},
    )
    return ev


def publish_rescheduled(db, ctx, ev: Event, old_starts, old_ends) -> None:
    """Tell other modules (in this transaction) that an event moved."""
    if ev.starts_at == old_starts and ev.ends_at == old_ends:
        return
    db.execute(delete(EventReminder).where(EventReminder.event_id == ev.id))
    domain_events.publish(
        db,
        EVENT_RESCHEDULED,
        {
            "organization_id": ctx.org_id,
            "event_id": ev.id,
            "actor_user_id": ctx.user_id,
            "correlation_id": ctx.correlation_id,
            "old_starts_at": old_starts,
            "old_ends_at": old_ends,
            "new_starts_at": ev.starts_at,
            "new_ends_at": ev.ends_at,
        },
    )


def _shift_agenda(db, ev: Event, old_starts) -> None:
    delta = ev.starts_at - old_starts
    sessions = db.scalars(
        select(EventSession).where(EventSession.event_id == ev.id).with_for_update()
    ).all()
    for sess in sessions:
        new_s, new_e = sess.starts_at + delta, sess.ends_at + delta
        if new_s < ev.starts_at or new_e > ev.ends_at:
            raise UnprocessableEntity(
                "Agenda sessions would fall outside the rescheduled event period",
                code="session_outside_event",
            )
        sess.starts_at, sess.ends_at = new_s, new_e


def send_back_for_approval(ev: Event, settings: EventsSettings) -> bool:
    """What was approved is no longer what will happen."""
    needed = ev.requires_approval or settings.require_approval_for_all
    if not needed or S(ev.status) not in (S.APPROVED, S.SCHEDULED):
        return False
    ev.status, ev.approved_by_user_id = S.PENDING_APPROVAL, None
    return True


def reschedule(db, ctx, event_id, body: EventReschedule, if_match_version: int) -> Event:
    """Move a published or approved event. If it needs approval it goes back to
    PENDING_APPROVAL; bookings follow in the same transaction."""
    ev = get_visible(db, ctx, event_id, lock=True)
    if not _can_manage(ctx, ev):
        raise Forbidden("Only the organizer can reschedule this event", code="permission_denied")
    if ev.version != if_match_version:
        raise PreconditionFailed(
            "Event was modified by someone else", details={"current_version": ev.version}
        )
    if S(ev.status) not in (S.APPROVED, S.SCHEDULED):
        raise InvalidState(f"Event in status {ev.status} cannot be rescheduled")
    if body.ends_at <= body.starts_at:
        raise UnprocessableEntity("Event must end after it starts", code="invalid_period")
    if body.starts_at <= datetime.now(UTC):
        raise UnprocessableEntity("Event start is in the past", code="event_in_past")
    before, old_starts, old_ends = ev.status, ev.starts_at, ev.ends_at
    ev.starts_at, ev.ends_at = body.starts_at, body.ends_at
    if ev.registration_deadline is not None:
        ev.registration_deadline += ev.starts_at - old_starts
    if ev.series_id is not None:
        ev.is_exception = True
    settings = _settings(db, ctx)
    send_back_for_approval(ev, settings)
    _validate(ev, settings)
    _shift_agenda(db, ev, old_starts)
    try:
        db.flush()
    except StaleDataError:
        raise PreconditionFailed("Event was modified by someone else") from None
    publish_rescheduled(db, ctx, ev, old_starts, old_ends)
    _audit(
        db,
        ctx,
        "event.rescheduled",
        ev.id,
        {
            "from": [old_starts.isoformat(), old_ends.isoformat()],
            "to": [ev.starts_at.isoformat(), ev.ends_at.isoformat()],
            "status": [before, ev.status],
            "reason": body.reason,
        },
    )
    emit(db, ctx, OUTBOX_UPDATED, ev.id)
    if ev.status == S.PENDING_APPROVAL:
        emit(db, ctx, OUTBOX_SUBMITTED, ev.id)
    return ev


def on_member_deactivated(db: Session, payload: dict) -> None:
    """Offboarding: free the leaver's seats (promoting the waitlist) and hand
    their upcoming events and series to the person performing the offboarding."""
    org_id, uid = payload["organization_id"], payload["user_id"]
    # The publisher is Core: there is no request context, only who did it.
    ctx: Any = SimpleNamespace(
        org_id=org_id,
        user_id=payload.get("actor_user_id"),
        correlation_id=payload.get("correlation_id"),
    )
    now = datetime.now(UTC)
    open_statuses = [s for s in S if s not in TERMINAL]
    events = db.scalars(
        select(Event)
        .join(EventParticipant, EventParticipant.event_id == Event.id)
        .where(
            Event.organization_id == org_id,
            Event.ends_at > now,
            Event.status.in_(open_statuses),
            EventParticipant.user_id == uid,
            EventParticipant.rsvp_status != "CANCELLED",
        )
        .order_by(Event.id)
        .with_for_update(of=Event)
    ).all()
    for ev in events:
        p = db.scalar(
            select(EventParticipant).where(
                EventParticipant.event_id == ev.id, EventParticipant.user_id == uid
            )
        )
        if p is None:  # joined on above, under the event lock
            continue
        was_accepted = p.rsvp_status == "ACCEPTED"
        p.rsvp_status, p.responded_at = "CANCELLED", now
        db.flush()
        _audit(db, ctx, "event.participant_removed", ev.id, {"user_id": str(uid)})
        if was_accepted:
            _promote_waitlist(db, ctx, ev)

    successor = db.scalar(
        select(Membership).where(
            Membership.organization_id == org_id,
            Membership.user_id == ctx.user_id,
            Membership.status == "ACTIVE",
        )
    )
    if successor is None or successor.user_id == uid:
        return
    owned = db.scalars(
        select(Event)
        .where(
            Event.organization_id == org_id,
            Event.organizer_user_id == uid,
            Event.ends_at > now,
            Event.status.in_(open_statuses),
        )
        .with_for_update()
    ).all()
    series = db.scalars(
        select(EventSeries)
        .where(
            EventSeries.organization_id == org_id,
            EventSeries.organizer_user_id == uid,
            EventSeries.status == "ACTIVE",
        )
        .with_for_update()
    ).all()
    for ev in owned:
        ev.organizer_user_id, ev.organizer_membership_id = successor.user_id, successor.id
    for s in series:
        s.organizer_user_id, s.organizer_membership_id = successor.user_id, successor.id
    for ev in owned:
        _audit(db, ctx, "event.organizer_reassigned", ev.id, {"from": str(uid)})
    db.flush()


NOT_NULL = (
    "title",
    "description",
    "visibility",
    "location_mode",
    "starts_at",
    "ends_at",
    "timezone",
)


def _set_fields(db, ctx, ev: Event, body: EventUpdate) -> dict:
    changes = body.model_dump(exclude_unset=True, mode="json")
    for k in NOT_NULL:
        if k in changes and changes[k] is None:
            raise UnprocessableEntity(f"{k} cannot be null")
    if "department_id" in changes and body.department_id != ev.department_id:
        _check_department(db, ctx, body.department_id)
    for k in changes:
        v = getattr(body, k)
        setattr(ev, k, str(v) if k == "online_url" and v is not None else v)
    return changes


def _check_capacity(db, ev: Event) -> None:
    if ev.capacity is None:
        return
    accepted = _accepted_count(db, ev.id)
    if ev.capacity < accepted:
        raise Conflict(
            "capacity is below the number of accepted participants",
            code="capacity_below_accepted",
            details={"accepted": accepted},
        )


def update_event(db, ctx, event_id, body: EventUpdate, if_match_version: int) -> Event:
    ev = get_visible(db, ctx, event_id, lock=True)
    if not _can_manage(ctx, ev):
        raise Forbidden("Only the organizer can edit this event", code="permission_denied")
    if ev.version != if_match_version:
        raise PreconditionFailed(
            "Event was modified by someone else", details={"current_version": ev.version}
        )
    if S(ev.status) not in EDITABLE:
        raise InvalidState(f"Event in status {ev.status} cannot be edited")
    old_starts, old_ends = ev.starts_at, ev.ends_at
    changes = _set_fields(db, ctx, ev, body)
    if ev.series_id is not None and changes:
        ev.is_exception = True  # series-level edits no longer override this occurrence
    _validate(ev, _settings(db, ctx))
    # E3: check or shift agenda items on reschedule.
    if ev.starts_at != old_starts or ev.ends_at != old_ends:
        _shift_agenda(db, ev, old_starts)
    _check_capacity(db, ev)
    try:
        db.flush()
    except StaleDataError:
        raise PreconditionFailed("Event was modified by someone else") from None
    publish_rescheduled(db, ctx, ev, old_starts, old_ends)
    if "capacity" in changes:
        fill_free_seats(db, ctx, ev)
    _audit(db, ctx, "event.updated", ev.id, changes)
    if changes:
        emit(db, ctx, OUTBOX_UPDATED, ev.id)
    return ev


def _next_status(db, ctx, ev: Event, action: str) -> S:
    to = target(action, ev.status)
    if to is None:
        raise InvalidState(
            f"Cannot {action} an event in status {ev.status}",
            details={"status": ev.status, "action": action},
        )
    approval_needed = ev.requires_approval or _settings(db, ctx).require_approval_for_all
    if action == "publish" and ev.status == S.DRAFT and approval_needed:
        raise InvalidState(
            "This event must be approved before publishing", code="approval_required"
        )
    if action == "submit" and not approval_needed:
        raise InvalidState(
            "This event does not require approval; publish it directly",
            code="approval_not_required",
        )
    if action in ("submit", "publish") and ev.starts_at <= datetime.now(UTC):
        raise UnprocessableEntity("Event start is in the past", code="event_in_past")
    return to


def transition(
    db, ctx, event_id, action: str, reason: str | None = None, *, announce: bool = True
) -> Event:
    """`announce=False`: a series asks its approvers once, not once per occurrence."""
    if action not in TRANSITIONS:
        raise NotFound("Unknown action")
    ev = get_visible(db, ctx, event_id, lock=True)
    _authorize_transition(db, ctx, ev, action)
    to = _next_status(db, ctx, ev, action)
    before = ev.status
    ev.status = to
    ev.status_reason = reason
    if ev.series_id is not None and to == S.CANCELLED:
        ev.is_exception = True
    if action == "approve":
        ev.approved_by_user_id = ctx.user_id
    if action == "revise":
        ev.approved_by_user_id = None
    if action == "publish" and ev.published_at is None:
        ev.published_at = datetime.now(UTC)
    db.flush()
    _audit(db, ctx, f"event.{action}", ev.id, {"from": before, "to": to, "reason": reason})
    # Nobody is told that something they never heard of was cancelled.
    if action in ANNOUNCED and announce and (action != "cancel" or ev.published_at):
        emit(db, ctx, ANNOUNCED[action], ev.id, reason=reason)
    if to == S.CANCELLED:
        domain_events.publish(
            db,
            EVENT_CANCELLED,
            {
                "organization_id": ctx.org_id,
                "event_id": ev.id,
                "actor_user_id": ctx.user_id,
                "correlation_id": ctx.correlation_id,
            },
        )
    return ev


ANNOUNCED = {
    "submit": OUTBOX_SUBMITTED,
    "approve": OUTBOX_APPROVED,
    "reject": OUTBOX_REJECTED,
    "publish": OUTBOX_PUBLISHED,
    "cancel": OUTBOX_CANCELLED,
}


def set_archived(db, ctx, event_id, archived: bool) -> Event:
    """Idempotent. Archived events leave the lists; links, reports and money stay."""
    ev = get_visible(db, ctx, event_id, lock=True)
    if not _can_manage(ctx, ev):
        raise Forbidden("Only the organizer can do this", code="permission_denied")
    if archived and S(ev.status) not in TERMINAL:
        raise InvalidState(
            f"Cannot archive an event in status {ev.status}", details={"status": ev.status}
        )
    if (ev.archived_at is not None) != archived:
        ev.archived_at = datetime.now(UTC) if archived else None
        db.flush()
        _audit(db, ctx, "event.archived" if archived else "event.unarchived", ev.id)
    return ev


def _authorize_transition(db, ctx, ev: Event, action: str) -> None:
    dept = ev.department_id
    organizer = _is_organizer(ctx, ev)
    if action in ("approve", "reject"):
        if not ctx.has(Perm.EVENTS_APPROVE, dept):
            raise Forbidden("Missing permission: events.approve", code="permission_denied")
        if organizer:
            raise Forbidden(
                "Organizers cannot approve their own events", code="self_approval_forbidden"
            )
    elif action == "publish":
        if not (organizer or ctx.has(Perm.EVENTS_PUBLISH, dept)):
            raise Forbidden("Missing permission: events.publish", code="permission_denied")
    elif action == "cancel":
        if not (organizer or ctx.has(Perm.EVENTS_CANCEL, dept)):
            raise Forbidden("Missing permission: events.cancel", code="permission_denied")
    elif not _can_manage(ctx, ev):
        raise Forbidden("Only the organizer can do this", code="permission_denied")


def list_events(
    db,
    ctx,
    *,
    status=None,
    starts_from=None,
    starts_to=None,
    department_id=None,
    mine=False,
    archived=False,
    limit=50,
    offset=0,
):
    stmt = select(Event).where(
        visibility_filter(ctx),
        Event.archived_at.is_not(None) if archived else Event.archived_at.is_(None),
    )
    if status:
        stmt = stmt.where(Event.status == status)
    if starts_from:
        stmt = stmt.where(Event.starts_at >= starts_from)
    if starts_to:
        stmt = stmt.where(Event.starts_at < starts_to)
    if department_id:
        stmt = stmt.where(Event.department_id == department_id)
    if mine:
        stmt = stmt.where(Event.organizer_user_id == ctx.user_id)
    rows, total = fetch_page(db, stmt.order_by(Event.starts_at, Event.id), limit, offset)
    return rows.scalars().all(), total


# ------------------------------------------------------------------ participation


def _accepted_count(db, event_id) -> int:
    return db.scalar(
        select(func.count()).where(
            EventParticipant.event_id == event_id, EventParticipant.rsvp_status == "ACCEPTED"
        )
    )


def public_attendance_bucket(db: Session, ev: Event) -> int:
    """Anonymous buckets of ten current, active organization members."""
    count = db.scalar(
        select(func.count())
        .select_from(EventParticipant)
        .where(
            EventParticipant.organization_id == ev.organization_id,
            EventParticipant.event_id == ev.id,
            EventParticipant.rsvp_status == "ACCEPTED",
            EventParticipant.user_id.in_(
                select(Membership.user_id).where(
                    Membership.organization_id == ev.organization_id,
                    Membership.status == "ACTIVE",
                    Membership.kind == "MEMBER",
                )
            ),
        )
    )
    return (count or 0) // 10 * 10


def _active_members(ctx, *conditions):
    return select(Membership.user_id).where(
        Membership.organization_id == ctx.org_id,
        Membership.status == "ACTIVE",
        Membership.kind == "MEMBER",
        *conditions,
    )


def resolve_invitees(db, ctx, body: InviteIn) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    """Who is invited by name and who as part of a department."""
    named = set(db.scalars(_active_members(ctx, Membership.user_id.in_(body.user_ids))))
    unknown = set(body.user_ids) - named
    if unknown:
        # Users of other tenants look exactly like non-existent users.
        raise UnprocessableEntity(
            "Some users are not members of this organization",
            code="unknown_users",
            details={"user_ids": sorted(map(str, unknown))},
        )
    depts = set(
        db.scalars(
            select(Department.id).where(
                Department.organization_id == ctx.org_id, Department.id.in_(body.department_ids)
            )
        )
    )
    if depts != set(body.department_ids):
        raise UnprocessableEntity("Unknown department", code="unknown_department")
    others = set(db.scalars(_active_members(ctx, Membership.department_id.in_(depts))))
    return named, others - named


def _add_participants(db, ev: Event, users: set[uuid.UUID], *, again: bool) -> set[uuid.UUID]:
    """Idempotent. `again` also brings back people who had been removed."""
    if not users:
        return set()
    stmt = insert(EventParticipant).values(
        [
            {
                "id": uuid.uuid4(),
                "organization_id": ev.organization_id,
                "event_id": ev.id,
                "user_id": u,
                "rsvp_status": "INVITED",
                "source": "INVITATION",
            }
            for u in users
        ]
    )
    key = "uq_event_participants_event_user"
    if again:
        stmt = stmt.on_conflict_do_update(
            constraint=key,
            set_={"rsvp_status": "INVITED", "source": "INVITATION", "responded_at": None},
            where=EventParticipant.rsvp_status == "CANCELLED",
        )
    else:
        stmt = stmt.on_conflict_do_nothing(constraint=key)
    return set(db.scalars(stmt.returning(EventParticipant.user_id)))


def _invitable(db, ctx, event_id) -> Event:
    ev = get_visible(db, ctx, event_id, lock=True)
    if not _can_manage(ctx, ev):
        raise Forbidden("Only the organizer can invite participants", code="permission_denied")
    if S(ev.status) not in INVITABLE:
        raise InvalidState(f"Cannot invite to an event in status {ev.status}")
    return ev


def add_invitees(
    db, ctx, event_id, named: set[uuid.UUID], others: set[uuid.UUID]
) -> set[uuid.UUID]:
    ev = _invitable(db, ctx, event_id)
    new = _add_participants(db, ev, named, again=True)
    new |= _add_participants(db, ev, others, again=False)
    if new:
        _audit(db, ctx, "event.participants_invited", ev.id, {"invited": len(new)})
    return new


def announce_invitation(db, ctx, ev: Event, users: set[uuid.UUID]) -> None:
    """Before publication there is nothing to say: publishing tells everybody."""
    if users and ev.status == S.SCHEDULED:
        emit(db, ctx, OUTBOX_INVITED, ev.id, user_ids=sorted(map(str, users)))


def invite(db, ctx, event_id, body: InviteIn) -> tuple[int, int]:
    ev = _invitable(db, ctx, event_id)
    named, others = resolve_invitees(db, ctx, body)
    new = add_invitees(db, ctx, event_id, named, others)
    announce_invitation(db, ctx, ev, new)
    return len(new), len(named | others) - len(new)


def _seats_taken(db, event_id, *, besides: uuid.UUID | None = None) -> int:
    """People who accepted and people who came without an answer."""
    accepted = select(EventParticipant.user_id).where(
        EventParticipant.event_id == event_id, EventParticipant.rsvp_status == "ACCEPTED"
    )
    came = select(EventAttendance.user_id).where(
        EventAttendance.event_id == event_id, EventAttendance.status.in_(("PRESENT", "LATE"))
    )
    users = set(db.scalars(accepted.union(came)))
    return len(users - {besides})


def has_free_seat(db, ev: Event, user_id: uuid.UUID | None = None) -> bool:
    return ev.capacity is None or _seats_taken(db, ev.id, besides=user_id) < ev.capacity


def require_free_seat(db, ev: Event, user_id: uuid.UUID) -> None:
    if not has_free_seat(db, ev, user_id):
        raise Conflict("Event is at capacity", code="capacity_reached")


def fill_free_seats(db, ctx, ev: Event) -> None:
    while _promote_waitlist(db, ctx, ev) is not None:
        pass


def _promote_waitlist(db: Session, ctx: TenantContext, ev: Event) -> EventParticipant | None:
    """Promote the earliest WAITLISTED participant if capacity allows."""
    if S(ev.status) in TERMINAL or not has_free_seat(db, ev):
        return None
    nxt = db.scalar(
        select(EventParticipant)
        .where(EventParticipant.event_id == ev.id, EventParticipant.rsvp_status == "WAITLISTED")
        .order_by(
            EventParticipant.responded_at.asc().nulls_last(),
            EventParticipant.created_at.asc(),
            EventParticipant.id.asc(),
        )
        .limit(1)
        .with_for_update()
    )
    if nxt is None:
        return None
    nxt.rsvp_status = "ACCEPTED"
    nxt.responded_at = datetime.now(UTC)
    db.flush()
    _audit(db, ctx, "event.waitlist_promoted", ev.id, {"user_id": str(nxt.user_id)})
    emit(db, ctx, OUTBOX_WAITLIST_PROMOTED, ev.id, user_id=str(nxt.user_id))
    return nxt


def _require_open_registration(ev: Event, now: datetime) -> None:
    if "rsvp" not in ev.capabilities:
        raise InvalidState("This event does not collect RSVPs", code="rsvp_disabled")
    if ev.status != S.SCHEDULED:
        raise InvalidState(f"RSVP is closed for an event in status {ev.status}", code="rsvp_closed")
    if now >= (ev.registration_deadline or ev.starts_at):
        raise InvalidState("Registration deadline has passed", code="registration_closed")


def _seat_status(db, ev: Event, user_id: uuid.UUID, waitlist: bool) -> str:
    """What accepting leads to: a seat, a place in the queue, or a refusal."""
    if waitlist and not has_free_seat(db, ev, user_id):
        return "WAITLISTED"
    require_free_seat(db, ev, user_id)
    return "ACCEPTED"


def _announces_attendance(ev: Event) -> bool:
    return ev.visibility == "ORGANIZATION" and ev.published_at is not None and not ev.archived_at


def rsvp(db, ctx, event_id, choice: RsvpChoice, *, waitlist: bool = False) -> EventParticipant:
    # Row lock on the event serialises concurrent RSVPs, so capacity cannot be oversold.
    ev = get_visible(db, ctx, event_id, lock=True)
    now = datetime.now(UTC)
    _require_open_registration(ev, now)
    p = db.scalar(
        select(EventParticipant).where(
            EventParticipant.event_id == ev.id, EventParticipant.user_id == ctx.user_id
        )
    )
    if p is None and ev.visibility == "INVITE_ONLY":
        raise Forbidden("This event is invitation-only", code="not_invited")
    if p is not None and p.rsvp_status == "CANCELLED":
        raise Forbidden(
            "Your participation was cancelled by the organizer", code="participation_cancelled"
        )
    was_accepted = p is not None and p.rsvp_status == "ACCEPTED"
    status = choice.value
    if choice == RsvpChoice.ACCEPTED and not was_accepted:
        status = _seat_status(db, ev, ctx.user_id, waitlist)
        if status == "WAITLISTED" and p is not None and p.rsvp_status == "WAITLISTED":
            return p  # asking again does not cost the place in the queue
    grows = status == "ACCEPTED" and not was_accepted and _announces_attendance(ev)
    before = public_attendance_bucket(db, ev) if grows else 0
    if p is None:
        p = EventParticipant(
            organization_id=ctx.org_id,
            event_id=ev.id,
            user_id=ctx.user_id,
            source="SELF_REGISTRATION",
        )
        db.add(p)
    p.rsvp_status = status
    p.responded_at = now
    db.flush()
    _audit(db, ctx, "event.rsvp", ev.id, {"status": status})
    if was_accepted and status != "ACCEPTED":
        _promote_waitlist(db, ctx, ev)
    # Only growth is news: a post after somebody left would say that they did.
    if grows and (after := public_attendance_bucket(db, ev)) > before:
        emit(db, ctx, OUTBOX_ATTENDANCE_MILESTONE, ev.id, bucket=after)
    return p


def join_waitlist(db, ctx, event_id) -> EventParticipant:
    return rsvp(db, ctx, event_id, RsvpChoice.ACCEPTED, waitlist=True)


def remove_participant(db, ctx, event_id, user_id: uuid.UUID) -> EventParticipant:
    ev = get_visible(db, ctx, event_id, lock=True)
    if not _can_manage(ctx, ev):
        raise Forbidden("Only the organizer can remove participants", code="permission_denied")
    p = db.scalar(
        select(EventParticipant).where(
            EventParticipant.event_id == ev.id, EventParticipant.user_id == user_id
        )
    )
    if p is None:
        raise NotFound("Participant not found")
    was_accepted = p.rsvp_status == "ACCEPTED"
    p.rsvp_status = "CANCELLED"
    p.responded_at = datetime.now(UTC)
    db.flush()
    _audit(db, ctx, "event.participant_removed", ev.id, {"user_id": str(user_id)})
    if was_accepted:
        _promote_waitlist(db, ctx, ev)
    return p


def list_guests(db, ctx, event_id) -> list[EventGuest]:
    ev = get_visible(db, ctx, event_id)
    return list(
        db.scalars(
            select(EventGuest)
            .where(EventGuest.event_id == ev.id)
            .order_by(EventGuest.created_at, EventGuest.id)
        )
    )


def add_guest(db, ctx, event_id, body: GuestCreate) -> EventGuest:
    ev = get_visible(db, ctx, event_id, lock=True)
    if not _can_manage(ctx, ev):
        raise Forbidden("Only the organizer can invite external guests", code="permission_denied")
    if S(ev.status) not in INVITABLE:
        raise InvalidState(f"Cannot invite guests to an event in status {ev.status}")
    g = EventGuest(
        organization_id=ctx.org_id,
        event_id=ev.id,
        full_name=body.full_name,
        email=str(body.email) if body.email else None,
        company=body.company,
        status="INVITED",
        invited_by_user_id=ctx.user_id,
    )
    db.add(g)
    db.flush()
    _audit(db, ctx, "event.guest_added", ev.id, {"guest_id": str(g.id), "full_name": g.full_name})
    return g


def check_in_guest(db, ctx, event_id, guest_id: uuid.UUID) -> EventGuest:
    ev = get_visible(db, ctx, event_id, lock=True)
    if not _can_manage(ctx, ev):
        raise Forbidden("Only the organizer can check in external guests", code="permission_denied")
    if S(ev.status) not in (S.SCHEDULED, S.ACTIVE):
        raise InvalidState("Guest check-in is only allowed for scheduled or active events")
    g = db.scalar(
        select(EventGuest)
        .where(EventGuest.event_id == ev.id, EventGuest.id == guest_id)
        .with_for_update()
    )
    if g is None:
        raise NotFound("Guest not found")
    if g.status == "CANCELLED":
        raise InvalidState("Guest invitation was cancelled")
    if g.status != "CHECKED_IN":
        g.status = "CHECKED_IN"
        g.checked_in_at = datetime.now(UTC)
        db.flush()
        _audit(db, ctx, "event.guest_checked_in", ev.id, {"guest_id": str(g.id)})
    return g


def participants(db, ctx, event_id, *, rsvp_status=None, limit=50, offset=0):
    ev = get_visible(db, ctx, event_id)
    base = (
        select(EventParticipant, User.full_name)
        .join(User, User.id == EventParticipant.user_id)
        .where(EventParticipant.event_id == ev.id)
    )
    if rsvp_status:
        base = base.where(EventParticipant.rsvp_status == rsvp_status)
    result, total = fetch_page(
        db, base.order_by(User.full_name, EventParticipant.id), limit, offset
    )
    rows = result.all()
    summary = dict(
        db.execute(
            select(EventParticipant.rsvp_status, func.count())
            .where(EventParticipant.event_id == ev.id)
            .group_by(EventParticipant.rsvp_status)
        ).all()
    )
    return rows, total, summary
