"""Recurring event series (ADR-0013).

Occurrences are ordinary events. The series stores a field snapshot and the
rule; occurrences are materialized up to a rolling horizon (`HORIZON`) by the
create call and by the `events.series_horizon` job. Series-level changes touch
only future occurrences that are not exceptions; ACTIVE, COMPLETED and CANCELLED
occurrences are never modified. An approved occurrence that changes goes back for
approval, like a single event that is rescheduled.
"""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, HttpUrl, model_validator
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.core import audit, modules, outbox
from app.core.context import TenantContext
from app.core.errors import (
    Conflict,
    Forbidden,
    InvalidState,
    NotFound,
    PreconditionFailed,
    UnprocessableEntity,
)
from app.core.models import Membership
from app.core.permissions import Perm
from app.core.schemas import Strict, TimeZoneName
from app.modules.events import recurrence, service
from app.modules.events.models import Event, EventParticipant, EventSeries
from app.modules.events.schemas import (
    Capability,
    EventCreate,
    EventsSettings,
    InviteIn,
    LocationMode,
    Visibility,
)
from app.modules.events.state import INVITABLE, S

HORIZON = timedelta(days=180)
MAX_OCCURRENCES = 500
CLOSED = (S.ACTIVE, S.COMPLETED, S.CANCELLED)
# What a series edit may change in each occurrence, besides its time.
CONTENT = ("title", "description", "location_mode", "location_text", "online_url", "capacity")
# Event fields copied from the first occurrence into every new one.
SNAPSHOT = (
    "department_id",
    "template_id",
    "template_version",
    "category",
    "capabilities",
    "requires_approval",
    "title",
    "description",
    "visibility",
    "location_mode",
    "location_text",
    "online_url",
    "capacity",
)


# ------------------------------------------------------------------ schemas


class RecurrenceIn(Strict):
    freq: Literal["DAILY", "WEEKLY", "MONTHLY"]
    interval: int = Field(1, ge=1, le=52)
    by_weekday: list[int] = Field(default_factory=list, max_length=7)
    count: int | None = Field(None, ge=1, le=MAX_OCCURRENCES)
    until: AwareDatetime | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.count is not None and self.until is not None:
            raise ValueError("count and until are mutually exclusive")
        if self.by_weekday and self.freq != "WEEKLY":
            raise ValueError("by_weekday is only valid for WEEKLY")
        if any(d < 0 or d > 6 for d in self.by_weekday):
            raise ValueError("by_weekday values are 0 (Monday) .. 6 (Sunday)")
        return self


class SeriesCreate(Strict):
    title: str = Field(min_length=1, max_length=200)
    template_id: uuid.UUID | None = None
    category: str | None = Field(None, pattern=r"^[a-z0-9_]{2,64}$")
    capabilities: list[Capability] | None = Field(None, max_length=10)
    requires_approval: bool | None = None
    description: str | None = Field(None, max_length=20000)
    visibility: Visibility | None = None
    department_id: uuid.UUID | None = None
    location_mode: LocationMode | None = None
    location_text: str | None = Field(None, max_length=300)
    online_url: HttpUrl | None = None
    capacity: int | None = Field(None, ge=1, le=100_000)
    # Local wall-clock start of the first occurrence, in `timezone`.
    start_local: datetime
    timezone: TimeZoneName | None = None
    duration_minutes: int | None = Field(None, ge=5, le=10080)
    recurrence: RecurrenceIn

    @model_validator(mode="after")
    def _naive(self):
        if self.start_local.tzinfo is not None:
            raise ValueError("start_local is a local time without offset; use timezone")
        return self


class SeriesUpdate(Strict):
    title: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = Field(None, max_length=20000)
    location_mode: LocationMode | None = None
    location_text: str | None = Field(None, max_length=300)
    online_url: HttpUrl | None = None
    capacity: int | None = Field(None, ge=1, le=100_000)
    start_time: time | None = None  # new local time of day
    duration_minutes: int | None = Field(None, ge=5, le=10080)
    count: int | None = Field(None, ge=1, le=MAX_OCCURRENCES)
    until: AwareDatetime | None = None
    # "This and following": leave occurrences before this local date untouched.
    from_date: date | None = None

    @model_validator(mode="after")
    def _local(self):
        if self.start_time is not None and self.start_time.tzinfo is not None:
            raise ValueError("start_time is a local time without offset")
        return self


class OccurrenceOut(BaseModel):
    id: uuid.UUID
    occurrence_key: str
    starts_at: datetime
    ends_at: datetime
    status: str
    is_exception: bool


class SeriesOut(BaseModel):
    id: uuid.UUID
    title: str
    organizer_user_id: uuid.UUID
    freq: str
    interval: int
    by_weekday: list[int]
    count: int | None
    until: datetime | None
    start_local: datetime
    timezone: str
    duration_minutes: int
    published: bool
    status: str
    invitees: dict
    generated_until: datetime | None
    version: int
    occurrences: list[OccurrenceOut]


# ------------------------------------------------------------------ helpers


def _rule(s: EventSeries) -> recurrence.Rule:
    return recurrence.Rule(
        freq=s.freq,
        interval=s.interval,
        by_weekday=tuple(s.by_weekday),
        count=s.count,
        until=s.until,
    )


def _open_occurrences(db, s: EventSeries, now: datetime) -> list[Event]:
    """Future occurrences a series operation may touch, locked until it commits."""
    rows = db.scalars(
        select(Event)
        .where(Event.series_id == s.id, Event.starts_at > now, Event.status.not_in(CLOSED))
        .order_by(Event.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return sorted(rows, key=lambda e: e.starts_at)


def out(db, s: EventSeries) -> SeriesOut:
    return out_many(db, [s])[0]


def out_many(db: Session, rows: list[EventSeries]) -> list[SeriesOut]:
    occurrences: dict[uuid.UUID, list[Event]] = {s.id: [] for s in rows}
    for e in db.scalars(
        select(Event).where(Event.series_id.in_(occurrences)).order_by(Event.starts_at)
    ):
        if e.series_id is not None:
            occurrences[e.series_id].append(e)
    return [_series_out(s, occurrences[s.id]) for s in rows]


def _series_out(s: EventSeries, occurrences: list[Event]) -> SeriesOut:
    return SeriesOut(
        id=s.id,
        title=s.template.get("title", ""),
        organizer_user_id=s.organizer_user_id,
        freq=s.freq,
        interval=s.interval,
        by_weekday=s.by_weekday,
        count=s.count,
        until=s.until,
        start_local=s.dtstart_local,
        timezone=s.timezone,
        duration_minutes=s.duration_minutes,
        published=s.published,
        status=s.status,
        invitees=s.invitees,
        generated_until=s.generated_until,
        version=s.version,
        occurrences=[
            OccurrenceOut(
                id=e.id,
                occurrence_key=e.occurrence_key or "",
                starts_at=e.starts_at,
                ends_at=e.ends_at,
                status=e.status,
                is_exception=e.is_exception,
            )
            for e in occurrences
        ],
    )


def get_series(db, ctx: TenantContext, series_id, *, lock=False) -> EventSeries:
    stmt = select(EventSeries).where(
        EventSeries.organization_id == ctx.org_id, EventSeries.id == series_id
    )
    s = db.scalar(stmt.with_for_update() if lock else stmt)
    if s is None or not _can_manage(ctx, s):
        # Series are management objects; occurrences are visible as events.
        raise NotFound("Series not found")
    return s


def _can_manage(ctx, s: EventSeries) -> bool:
    return s.organizer_user_id == ctx.user_id or ctx.has(
        Perm.EVENTS_UPDATE,
        s.template.get("department_id") and uuid.UUID(s.template["department_id"]),
    )


def _audit(db, s, action, actor, corr, data=None):
    audit.record(
        db,
        action=action,
        entity_type="event_series",
        entity_id=s.id,
        organization_id=s.organization_id,
        actor_user_id=actor,
        correlation_id=corr,
        data=data,
    )


def _snapshot(ev: Event) -> dict:
    d = {}
    for k in SNAPSHOT:
        v = getattr(ev, k)
        d[k] = str(v) if isinstance(v, uuid.UUID) else v
    return d


def _invite_users(db, s: EventSeries, ev: Event) -> int:
    inv = s.invitees or {}
    user_ids = {uuid.UUID(u) for u in inv.get("user_ids", [])}
    dept_ids = [uuid.UUID(d) for d in inv.get("department_ids", [])]
    if not user_ids and not dept_ids:
        return 0
    conds = []
    if user_ids:
        conds.append(Membership.user_id.in_(user_ids))
    if dept_ids:
        conds.append(Membership.department_id.in_(dept_ids))
    users = set(
        db.scalars(
            select(Membership.user_id).where(
                Membership.organization_id == s.organization_id,
                Membership.status == "ACTIVE",
                Membership.kind == "MEMBER",
                or_(*conds),
            )
        )
    )
    if not users:
        return 0
    res = db.execute(
        insert(EventParticipant)
        .values(
            [
                {
                    "id": uuid.uuid4(),
                    "organization_id": s.organization_id,
                    "event_id": ev.id,
                    "user_id": u,
                    "rsvp_status": "INVITED",
                    "source": "INVITATION",
                }
                for u in users
            ]
        )
        .on_conflict_do_nothing(constraint="uq_event_participants_event_user")
    )
    return res.rowcount


def materialize(
    db: Session, s: EventSeries, *, now: datetime, actor_user_id, correlation_id
) -> list[Event]:
    """Create missing future occurrences up to now + HORIZON. Used by the API and
    by the horizon job (actor None)."""
    if s.status != "ACTIVE":
        return []
    horizon = now + HORIZON
    occs = recurrence.expand(
        _rule(s), s.dtstart_local, s.timezone, since=now, until=horizon, limit=MAX_OCCURRENCES
    )
    existing = set(db.scalars(select(Event.occurrence_key).where(Event.series_id == s.id)))
    settings = EventsSettings.model_validate(
        modules.module_settings(db, s.organization_id, "events").model_dump()
    )
    t = s.template
    created: list[Event] = []
    for o in occs:
        if o.key in existing or o.start <= now:
            continue
        ev = Event(
            organization_id=s.organization_id,
            organizer_user_id=s.organizer_user_id,
            organizer_membership_id=s.organizer_membership_id,
            department_id=uuid.UUID(t["department_id"]) if t.get("department_id") else None,
            template_id=uuid.UUID(t["template_id"]) if t.get("template_id") else None,
            template_version=t.get("template_version"),
            category=t["category"],
            capabilities=t["capabilities"],
            requires_approval=t["requires_approval"],
            title=t["title"],
            description=t.get("description") or "",
            visibility=t["visibility"],
            location_mode=t["location_mode"],
            location_text=t.get("location_text"),
            online_url=t.get("online_url"),
            capacity=t.get("capacity"),
            starts_at=o.start,
            ends_at=o.start + timedelta(minutes=s.duration_minutes),
            timezone=s.timezone,
            status=S.DRAFT,
            series_id=s.id,
            occurrence_key=o.key,
        )
        db.add(ev)
        created.append(ev)
    db.flush()
    auto_publish = s.published and not (t["requires_approval"] or settings.require_approval_for_all)
    for ev in created:
        _invite_users(db, s, ev)
        if auto_publish:
            ev.status, ev.published_at = S.SCHEDULED, now
            outbox.emit(
                db,
                organization_id=s.organization_id,
                event_type=service.OUTBOX_PUBLISHED,
                payload={"event_id": str(ev.id), "reason": None},
                correlation_id=correlation_id,
            )
    s.generated_until = horizon
    if created:
        db.flush()
        _audit(
            db,
            s,
            "event_series.materialized",
            actor_user_id,
            correlation_id,
            {"created": len(created), "published": auto_publish},
        )
    return created


# ------------------------------------------------------------------ API operations


def create_series(db, ctx: TenantContext, body: SeriesCreate) -> EventSeries:
    ctx.require(Perm.EVENTS_CREATE)
    tz = body.timezone or ctx.organization.timezone
    rule = recurrence.Rule(
        freq=body.recurrence.freq,
        interval=body.recurrence.interval,
        by_weekday=tuple(body.recurrence.by_weekday),
        count=body.recurrence.count,
        until=body.recurrence.until,
    )
    first = recurrence.expand(rule, body.start_local, tz, limit=1)
    if not first:
        raise UnprocessableEntity("The rule produces no occurrences", code="empty_series")
    now = datetime.now(UTC)
    if first[0].start <= now:
        raise UnprocessableEntity("The first occurrence is in the past", code="event_in_past")
    s = EventSeries(
        id=uuid.uuid4(),
        organization_id=ctx.org_id,
        organizer_user_id=ctx.user_id,
        organizer_membership_id=ctx.membership.id,
        template={},
        freq=rule.freq,
        interval=rule.interval,
        by_weekday=list(rule.by_weekday),
        count=rule.count,
        until=rule.until,
        dtstart_local=body.start_local,
        timezone=tz,
        duration_minutes=body.duration_minutes or 60,
        invitees={},
        status="ACTIVE",
        published=False,
    )
    db.add(s)
    db.flush()
    # The first occurrence goes through the normal create path (template rules,
    # validation, audit); its resolved fields become the series snapshot.
    ec = EventCreate(
        **body.model_dump(
            exclude={"start_local", "timezone", "duration_minutes", "recurrence"},
            exclude_unset=True,
        ),
        starts_at=first[0].start,
        timezone=tz,
        ends_at=(first[0].start + timedelta(minutes=body.duration_minutes))
        if body.duration_minutes
        else None,
    )
    ev0 = service.create_event(db, ctx, ec)
    ev0.series_id, ev0.occurrence_key = s.id, first[0].key
    s.duration_minutes = int((ev0.ends_at - ev0.starts_at).total_seconds() // 60)
    s.template = _snapshot(ev0)
    db.flush()
    materialize(db, s, now=now, actor_user_id=ctx.user_id, correlation_id=ctx.correlation_id)
    _audit(
        db,
        s,
        "event_series.created",
        ctx.user_id,
        ctx.correlation_id,
        {
            "freq": s.freq,
            "interval": s.interval,
            "count": s.count,
            "until": s.until.isoformat() if s.until else None,
        },
    )
    return s


def publish_series(db, ctx, series_id) -> EventSeries:
    s = get_series(db, ctx, series_id, lock=True)
    if s.status != "ACTIVE":
        raise InvalidState("Series has ended")
    occurrences = _open_occurrences(db, s, datetime.now(UTC))
    ready = [e for e in occurrences if S(e.status) in (S.DRAFT, S.APPROVED)]
    if not ready and any(e.status == S.PENDING_APPROVAL for e in occurrences):
        raise InvalidState(
            "The occurrences are still waiting for approval", code="approval_required"
        )
    for ev in ready:
        service.transition(db, ctx, ev.id, "publish")
    s.published = True
    _audit(db, s, "event_series.published", ctx.user_id, ctx.correlation_id)
    db.flush()
    return s


def submit_series(db, ctx, series_id) -> EventSeries:
    s = get_series(db, ctx, series_id, lock=True)
    if s.status != "ACTIVE":
        raise InvalidState("Series has ended")
    drafts = [e for e in _open_occurrences(db, s, datetime.now(UTC)) if e.status == S.DRAFT]
    for i, ev in enumerate(drafts):
        service.transition(db, ctx, ev.id, "submit", announce=i == 0)
    _audit(
        db,
        s,
        "event_series.submitted",
        ctx.user_id,
        ctx.correlation_id,
        {"submitted": len(drafts)},
    )
    db.flush()
    return s


def invite_series(db, ctx, series_id, body: InviteIn) -> tuple[int, int]:
    s = get_series(db, ctx, series_id, lock=True)
    # Validated even when no occurrence is left to invite to.
    named, others = service.resolve_invitees(db, ctx, body)
    targets = [e for e in _open_occurrences(db, s, datetime.now(UTC)) if S(e.status) in INVITABLE]
    invited = 0
    told: set[uuid.UUID] = set()
    for ev in targets:
        new = service.add_invitees(db, ctx, ev.id, named, others)
        invited += len(new)
        if ev.status == S.SCHEDULED:  # one message a person, about the nearest occurrence
            service.announce_invitation(db, ctx, ev, new - told)
            told |= new
    inv = dict(s.invitees or {})
    inv["user_ids"] = sorted(set(inv.get("user_ids", [])) | {str(u) for u in body.user_ids})
    inv["department_ids"] = sorted(
        set(inv.get("department_ids", [])) | {str(d) for d in body.department_ids}
    )
    s.invitees = inv
    db.flush()
    return invited, len(targets) * len(named | others) - invited


def _apply_rule_changes(s: EventSeries, body: SeriesUpdate, changes: dict) -> None:
    if body.start_time is not None:
        s.dtstart_local = datetime.combine(s.dtstart_local.date(), body.start_time)
    if body.duration_minutes is not None:
        s.duration_minutes = body.duration_minutes
    if "count" in changes:
        s.count, s.until = body.count, None if body.count else s.until
    if "until" in changes:
        s.until, s.count = body.until, None if body.until else s.count


def _expected_keys(s: EventSeries, occurrences: list[Event]) -> set[str]:
    """Which of the existing occurrences the rule still produces. The range follows the
    occurrences, not the horizon: one may lie beyond it, and its hour may have moved."""
    if not occurrences:
        return set()
    days = [date.fromisoformat(e.occurrence_key or "") for e in occurrences]
    first, last = (datetime.combine(d, time(), UTC) for d in (min(days), max(days)))
    return {
        o.key
        for o in recurrence.expand(
            _rule(s),
            s.dtstart_local,
            s.timezone,
            since=first - timedelta(days=2),
            until=last + timedelta(days=2),
        )
    }


def _state(ev: Event) -> tuple:
    return (ev.starts_at, ev.ends_at, *(getattr(ev, k) for k in CONTENT))


def _update_occurrence(db, ctx, s, ev: Event, content: dict, now, settings) -> bool:
    """True if the occurrence changed."""
    before = _state(ev)
    old_starts, old_ends = ev.starts_at, ev.ends_at
    for k, v in content.items():
        setattr(ev, k, v)
    ev.starts_at = recurrence.to_utc(
        datetime.combine(date.fromisoformat(ev.occurrence_key or ""), s.dtstart_local.time()),
        s.timezone,
    )
    ev.ends_at = ev.starts_at + timedelta(minutes=s.duration_minutes)
    if _state(ev) == before:
        return False
    if ev.starts_at <= now:
        raise UnprocessableEntity(
            "The change would move an occurrence into the past", code="event_in_past"
        )
    service._validate(ev, settings)
    if (ev.starts_at, ev.ends_at) != (old_starts, old_ends):
        service._shift_agenda(db, ev, old_starts)
    if ev.capacity is not None and ev.capacity < service._accepted_count(db, ev.id):
        raise Conflict(
            "capacity is below accepted participants of an occurrence",
            code="capacity_below_accepted",
            details={"event_id": str(ev.id)},
        )
    service.publish_rescheduled(db, ctx, ev, old_starts, old_ends)
    if "capacity" in content:
        service.fill_free_seats(db, ctx, ev)
    return True


def _checked_changes(body: SeriesUpdate) -> dict:
    changes = body.model_dump(exclude_unset=True, mode="json")
    for non_null in ("title", "description", "location_mode", "duration_minutes", "start_time"):
        if non_null in changes and changes[non_null] is None:
            raise UnprocessableEntity(f"{non_null} cannot be null")
    if body.count and body.until:
        raise UnprocessableEntity("count and until are mutually exclusive")
    return changes


def _update_occurrences(
    db, ctx, s: EventSeries, content: dict, now: datetime, from_key: str
) -> tuple[int, int]:
    """Bring the future occurrences in line with the series: (updated, cancelled)."""
    settings = service._settings(db, ctx)
    occurrences = [e for e in _open_occurrences(db, s, now) if (e.occurrence_key or "") >= from_key]
    expected = _expected_keys(s, occurrences)
    updated = cancelled = sent_back = 0
    for ev in occurrences:
        if ev.occurrence_key not in expected:
            service.transition(db, ctx, ev.id, "cancel", "removed from series")
            cancelled += 1
            continue
        if ev.is_exception or not _update_occurrence(db, ctx, s, ev, content, now, settings):
            continue
        updated += 1
        if ev.published_at is not None:
            service.emit(db, ctx, service.OUTBOX_UPDATED, ev.id)
        if service.send_back_for_approval(ev, settings):
            sent_back += 1
            if sent_back == 1:
                service.emit(db, ctx, service.OUTBOX_SUBMITTED, ev.id)
    return updated, cancelled


def update_series(db, ctx, series_id, body: SeriesUpdate, if_match_version: int) -> EventSeries:
    s = get_series(db, ctx, series_id, lock=True)
    if s.version != if_match_version:
        raise PreconditionFailed(
            "Series was modified by someone else", details={"current_version": s.version}
        )
    if s.status != "ACTIVE":
        raise InvalidState("Series has ended")
    changes = _checked_changes(body)
    now = datetime.now(UTC)
    content = {k: changes[k] for k in CONTENT if k in changes}
    s.template = {**s.template, **content}
    _apply_rule_changes(s, body, changes)
    from_key = body.from_date.isoformat() if body.from_date else ""
    updated, cancelled = _update_occurrences(db, ctx, s, content, now, from_key)
    try:
        db.flush()
    except StaleDataError:
        raise PreconditionFailed("Series was modified by someone else") from None
    materialize(db, s, now=now, actor_user_id=ctx.user_id, correlation_id=ctx.correlation_id)
    _audit(
        db,
        s,
        "event_series.updated",
        ctx.user_id,
        ctx.correlation_id,
        {**changes, "occurrences_updated": updated, "occurrences_cancelled": cancelled},
    )
    return s


def end_series(db, ctx, series_id) -> EventSeries:
    """Stop the series now: every future occurrence that has not started is cancelled."""
    s = get_series(db, ctx, series_id, lock=True)
    if s.status == "ENDED":
        return s
    now = datetime.now(UTC)
    n = 0
    for ev in _open_occurrences(db, s, now):
        service.transition(db, ctx, ev.id, "cancel", "series ended")
        n += 1
    s.status, s.until, s.count = "ENDED", now, None
    _audit(db, s, "event_series.ended", ctx.user_id, ctx.correlation_id, {"cancelled": n})
    db.flush()
    return s


def list_series(db, ctx) -> list[EventSeries]:
    stmt = select(EventSeries).where(EventSeries.organization_id == ctx.org_id)
    if not ctx.has_any_scope(Perm.EVENTS_UPDATE):
        # Before the limit: other people's newer series must not push out one's own.
        stmt = stmt.where(EventSeries.organizer_user_id == ctx.user_id)
    rows = db.scalars(stmt.order_by(EventSeries.created_at.desc()).limit(200))
    return [s for s in rows if _can_manage(ctx, s)]


def require_manage(ctx, s):
    if not _can_manage(ctx, s):
        raise Forbidden("Only the organizer can manage this series", code="permission_denied")
