"""Attendance (actual presence, separate from RSVP) and agenda sessions."""

import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.core import csvio
from app.core.errors import Conflict, Forbidden, InvalidState, NotFound, UnprocessableEntity
from app.core.models import Membership, User
from app.core.schemas import Strict
from app.modules.events import service
from app.modules.events.models import (
    Event,
    EventAttendance,
    EventGuest,
    EventParticipant,
    EventSession,
)
from app.modules.events.state import S

CHECK_IN_OPENS = timedelta(minutes=30)  # before start
LATE_AFTER = timedelta(minutes=15)  # after start


# ------------------------------------------------------------------ attendance


class AttendanceEntry(Strict):
    user_id: uuid.UUID
    status: Literal["PRESENT", "LATE", "ABSENT", "EXCUSED"]


class AttendanceIn(Strict):
    entries: list[AttendanceEntry] = Field(min_length=1, max_length=1000)


class AttendanceOut(BaseModel):
    user_id: uuid.UUID
    full_name: str
    status: str
    method: str
    recorded_at: datetime


class AttendanceReport(BaseModel):
    items: list[AttendanceOut]
    summary: dict[str, int]


def _record(db, ev: Event, user_id, status, method, actor, now) -> None:
    db.execute(
        insert(EventAttendance)
        .values(
            id=uuid.uuid4(),
            organization_id=ev.organization_id,
            event_id=ev.id,
            user_id=user_id,
            status=status,
            method=method,
            recorded_by_user_id=actor,
            recorded_at=now,
        )
        .on_conflict_do_update(
            constraint="uq_event_attendance_event_user",
            set_={
                "status": status,
                "method": method,
                "recorded_by_user_id": actor,
                "recorded_at": now,
            },
        )
    )


def check_in(db, ctx, event_id) -> str:
    """Self check-in: from 30 min before start until the end. Idempotent: a
    second check-in keeps the first record."""
    ev = service.get_visible(db, ctx, event_id, lock=True)
    now = datetime.now(UTC)
    if S(ev.status) not in (S.SCHEDULED, S.ACTIVE) or not (
        ev.starts_at - CHECK_IN_OPENS <= now < ev.ends_at
    ):
        raise InvalidState("Check-in is not open for this event", code="check_in_closed")
    p = db.scalar(
        select(EventParticipant).where(
            EventParticipant.event_id == ev.id, EventParticipant.user_id == ctx.user_id
        )
    )
    if p is not None and p.rsvp_status in ("DECLINED", "CANCELLED"):
        raise Forbidden("You declined or were removed from this event", code="not_attending")
    if p is not None and p.rsvp_status == "WAITLISTED":
        raise Conflict("You are currently on the waitlist for this event", code="waitlisted")
    if p is None and ev.visibility == "INVITE_ONLY":
        raise Forbidden("This event is invitation-only", code="not_invited")
    existing = db.scalar(
        select(EventAttendance).where(
            EventAttendance.event_id == ev.id, EventAttendance.user_id == ctx.user_id
        )
    )
    if existing is not None:
        return existing.status
    if ev.capacity is not None and (p is None or p.rsvp_status != "ACCEPTED"):
        if service._accepted_count(db, ev.id) >= ev.capacity:
            raise Conflict("Event is at capacity", code="capacity_reached")
    status = "LATE" if now > ev.starts_at + LATE_AFTER else "PRESENT"
    _record(db, ev, ctx.user_id, status, "SELF_CHECK_IN", ctx.user_id, now)
    service._audit(db, ctx, "event.check_in", ev.id, {"status": status})
    return status


def record_attendance(db, ctx, event_id, body: AttendanceIn) -> int:
    ev = service.get_visible(db, ctx, event_id, lock=True)
    if not service._can_manage(ctx, ev):
        raise Forbidden("Only the organizer can record attendance", code="permission_denied")
    if S(ev.status) not in (S.ACTIVE, S.COMPLETED):
        raise InvalidState("Attendance is recorded for active or completed events")
    ids = {e.user_id for e in body.entries}
    members = set(
        db.scalars(
            select(Membership.user_id).where(
                Membership.organization_id == ctx.org_id,
                Membership.status == "ACTIVE",
                Membership.kind == "MEMBER",
                Membership.user_id.in_(ids),
            )
        )
    )
    unknown = ids - members
    if unknown:
        raise UnprocessableEntity(
            "Some users are not members of this organization",
            code="unknown_users",
            details={"user_ids": sorted(map(str, unknown))},
        )
    now = datetime.now(UTC)
    for e in body.entries:
        _record(db, ev, e.user_id, e.status, "ORGANIZER", ctx.user_id, now)
    service._audit(db, ctx, "event.attendance_recorded", ev.id, {"entries": len(body.entries)})
    return len(body.entries)


def report(db, ctx, event_id) -> AttendanceReport:
    ev = service.get_visible(db, ctx, event_id)
    if not service._can_manage(ctx, ev):
        raise Forbidden("Only the organizer can see attendance", code="permission_denied")
    rows = db.execute(
        select(EventAttendance, User.full_name)
        .join(User, User.id == EventAttendance.user_id)
        .where(EventAttendance.event_id == ev.id)
        .order_by(User.full_name)
    ).all()
    summary = {k: 0 for k in ("PRESENT", "LATE", "ABSENT", "EXCUSED")}
    for a, _ in rows:
        summary[a.status] += 1
    rsvp = dict(
        db.execute(
            select(EventParticipant.rsvp_status, func.count())
            .where(EventParticipant.event_id == ev.id)
            .group_by(EventParticipant.rsvp_status)
        ).all()
    )
    summary.update({f"rsvp_{k.lower()}": v for k, v in rsvp.items()})
    if ev.status == S.COMPLETED:
        # Said yes, no attendance record at all: the number organizers care about.
        present = select(EventAttendance.user_id).where(EventAttendance.event_id == ev.id)
        summary["no_show"] = db.scalar(
            select(func.count())
            .select_from(EventParticipant)
            .where(
                EventParticipant.event_id == ev.id,
                EventParticipant.rsvp_status == "ACCEPTED",
                EventParticipant.user_id.not_in(present),
            )
        )
    return AttendanceReport(
        items=[
            AttendanceOut(
                user_id=a.user_id,
                full_name=n,
                status=a.status,
                method=a.method,
                recorded_at=a.recorded_at,
            )
            for a, n in rows
        ],
        summary=summary,
    )


class EventReport(BaseModel):
    """Registration against turnout. Rates are whole percents, null when there is
    nothing to divide by."""

    event_id: uuid.UUID
    status: str
    capacity: int | None
    invited: int
    accepted: int
    tentative: int
    declined: int
    waitlisted: int
    no_answer: int
    present: int
    late: int
    absent: int
    excused: int
    # Accepted, but neither present nor excused. Null until the event is completed.
    no_show: int | None
    response_rate: int | None
    turnout_rate: int | None
    guests: int
    guests_checked_in: int


def _managed(db, ctx, event_id) -> Event:
    ev = service.get_visible(db, ctx, event_id)
    if not service._can_manage(ctx, ev):
        raise Forbidden("Only the organizer can see the report", code="permission_denied")
    return ev


def _percent(part: int, whole: int) -> int | None:
    return (part * 200 + whole) // (whole * 2) if whole else None


def event_report(db, ctx, event_id) -> EventReport:
    ev = _managed(db, ctx, event_id)
    rows = db.execute(_people(ev)).all()
    rsvp = Counter(r.rsvp_status for r in rows)
    came = Counter(r.attendance for r in rows)
    # People who withdrew are not part of the audience.
    invited = sum(n for s, n in rsvp.items() if s is not None and s != "CANCELLED")
    accepted = [r for r in rows if r.rsvp_status == "ACCEPTED"]
    kept = sum(r.attendance in ("PRESENT", "LATE") for r in accepted)
    missed = sum(r.attendance in (None, "ABSENT") for r in accepted)
    completed = ev.status == S.COMPLETED
    guests = dict(
        db.execute(
            select(EventGuest.status, func.count())
            .where(EventGuest.event_id == ev.id, EventGuest.status != "CANCELLED")
            .group_by(EventGuest.status)
        ).all()
    )
    return EventReport(
        event_id=ev.id,
        status=ev.status,
        capacity=ev.capacity,
        invited=invited,
        accepted=rsvp["ACCEPTED"],
        tentative=rsvp["TENTATIVE"],
        declined=rsvp["DECLINED"],
        waitlisted=rsvp["WAITLISTED"],
        no_answer=rsvp["INVITED"],
        present=came["PRESENT"],
        late=came["LATE"],
        absent=came["ABSENT"],
        excused=came["EXCUSED"],
        no_show=missed if completed else None,
        response_rate=_percent(invited - rsvp["INVITED"], invited),
        turnout_rate=_percent(kept, len(accepted)) if completed else None,
        guests=sum(guests.values()),
        guests_checked_in=guests.get("CHECKED_IN", 0),
    )


def _people(ev: Event):
    """Everyone invited or seen: attendance can exist without an invitation."""
    ids = (
        select(EventParticipant.user_id)
        .where(EventParticipant.event_id == ev.id)
        .union(select(EventAttendance.user_id).where(EventAttendance.event_id == ev.id))
        .subquery()
    )
    return (
        select(
            User.full_name,
            EventParticipant.rsvp_status,
            EventParticipant.responded_at,
            EventAttendance.status.label("attendance"),
            EventAttendance.recorded_at,
        )
        .select_from(ids)
        .join(User, User.id == ids.c.user_id)
        .outerjoin(
            EventParticipant,
            (EventParticipant.event_id == ev.id) & (EventParticipant.user_id == ids.c.user_id),
        )
        .outerjoin(
            EventAttendance,
            (EventAttendance.event_id == ev.id) & (EventAttendance.user_id == ids.c.user_id),
        )
        .order_by(User.full_name, User.id)
    )


def event_report_csv(db, ctx, event_id) -> str:
    ev = _managed(db, ctx, event_id)

    def iso(v: datetime | None) -> str:
        return v.isoformat() if v else ""

    rows = [
        (
            "MEMBER",
            r.full_name,
            r.rsvp_status,
            iso(r.responded_at),
            r.attendance,
            iso(r.recorded_at),
        )
        for r in db.execute(_people(ev))
    ]
    rows += [
        ("GUEST", g.full_name, g.status, "", None, iso(g.checked_in_at))
        for g in db.scalars(
            select(EventGuest)
            .where(EventGuest.event_id == ev.id)
            .order_by(EventGuest.full_name, EventGuest.id)
        )
    ]
    service._audit(db, ctx, "event.report_exported", ev.id, {"rows": len(rows)})
    db.commit()
    return csvio.dump(
        ["kind", "name", "registration", "responded_at", "attendance", "recorded_at"], rows
    )


# ------------------------------------------------------------------ agenda sessions


class SessionIn(Strict):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field("", max_length=5000)
    speaker: str | None = Field(None, max_length=200)
    location_text: str | None = Field(None, max_length=300)
    starts_at: AwareDatetime
    ends_at: AwareDatetime

    @model_validator(mode="after")
    def _period(self):
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        return self


class SessionOut(BaseModel):
    id: uuid.UUID
    title: str
    description: str
    speaker: str | None
    location_text: str | None
    starts_at: datetime
    ends_at: datetime


def _editable_event(db, ctx, event_id) -> Event:
    ev = service.get_visible(db, ctx, event_id, lock=True)
    if not service._can_manage(ctx, ev):
        raise Forbidden("Only the organizer can edit the agenda", code="permission_denied")
    if S(ev.status) in (S.COMPLETED, S.CANCELLED):
        raise InvalidState(f"Agenda of a {ev.status} event cannot change")
    return ev


def _within(ev: Event, body: SessionIn) -> None:
    if body.starts_at < ev.starts_at or body.ends_at > ev.ends_at:
        raise UnprocessableEntity(
            "Session must lie within the event period", code="session_outside_event"
        )


def list_sessions(db, ctx, event_id) -> list[EventSession]:
    ev = service.get_visible(db, ctx, event_id)
    return list(
        db.scalars(
            select(EventSession)
            .where(EventSession.event_id == ev.id)
            .order_by(EventSession.starts_at, EventSession.id)
        )
    )


def add_session(db, ctx, event_id, body: SessionIn) -> EventSession:
    ev = _editable_event(db, ctx, event_id)
    _within(ev, body)
    s = EventSession(organization_id=ctx.org_id, event_id=ev.id, **body.model_dump())
    db.add(s)
    db.flush()
    service._audit(db, ctx, "event.session_added", ev.id, {"session_id": str(s.id)})
    return s


def _session(db, ctx, event_id, session_id) -> tuple[Event, EventSession]:
    ev = _editable_event(db, ctx, event_id)
    s = db.scalar(
        select(EventSession).where(EventSession.event_id == ev.id, EventSession.id == session_id)
    )
    if s is None:
        raise NotFound("Session not found")
    return ev, s


def replace_session(db, ctx, event_id, session_id, body: SessionIn) -> EventSession:
    ev, s = _session(db, ctx, event_id, session_id)
    _within(ev, body)
    for k, v in body.model_dump().items():
        setattr(s, k, v)
    db.flush()
    service._audit(db, ctx, "event.session_updated", ev.id, {"session_id": str(s.id)})
    return s


def delete_session(db, ctx, event_id, session_id) -> None:
    ev, s = _session(db, ctx, event_id, session_id)
    db.delete(s)
    db.flush()
    service._audit(db, ctx, "event.session_removed", ev.id, {"session_id": str(session_id)})
