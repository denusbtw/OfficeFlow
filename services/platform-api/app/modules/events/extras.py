"""Attendance (actual presence, separate from RSVP) and agenda sessions."""

import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.core import csvio
from app.core.config import get_settings
from app.core.errors import Conflict, Forbidden, InvalidState, NotFound, UnprocessableEntity
from app.core.models import Membership, User
from app.core.schemas import Strict
from app.core.security import new_token, token_digest
from app.modules.events import service
from app.modules.events.models import (
    Event,
    EventAttendance,
    EventCheckInToken,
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
    if p is None or p.rsvp_status != "ACCEPTED":
        service.require_free_seat(db, ev, ctx.user_id)
    status = "LATE" if now > ev.starts_at + LATE_AFTER else "PRESENT"
    _record(db, ev, ctx.user_id, status, "SELF_CHECK_IN", ctx.user_id, now)
    service._audit(db, ctx, "event.check_in", ev.id, {"status": status})
    return status


class QrCheckInCodeIn(Strict):
    ttl_minutes: int = Field(120, ge=5, le=1440)


class QrCheckInCodeOut(BaseModel):
    event_id: uuid.UUID
    token: str
    check_in_url: str
    expires_at: datetime


class QrCheckInIn(Strict):
    token: str = Field(min_length=16, max_length=200)
    user_id: uuid.UUID | None = None


class QrCheckInOut(BaseModel):
    event_id: uuid.UUID
    user_id: uuid.UUID
    status: str
    method: str
    already_checked_in: bool


def issue_qr_code(db, ctx, event_id, body: QrCheckInCodeIn | None = None) -> QrCheckInCodeOut:
    """Issue a time-bounded QR check-in token for the event, revoking older active codes."""
    ev = service.get_visible(db, ctx, event_id, lock=True)
    if not service._can_manage(ctx, ev):
        raise Forbidden("Only the organizer can issue QR check-in codes", code="permission_denied")
    if S(ev.status) not in (S.APPROVED, S.SCHEDULED, S.ACTIVE):
        raise InvalidState(f"Cannot issue check-in code for an event in status {ev.status}")
    now = datetime.now(UTC)
    ttl = body.ttl_minutes if body else 120
    # Cap expiry at event end + 15m or now + ttl, whichever is later than now.
    expires_at = min(now + timedelta(minutes=ttl), max(ev.ends_at, now + timedelta(minutes=5)))
    active_tokens = db.scalars(
        select(EventCheckInToken).where(
            EventCheckInToken.event_id == ev.id,
            EventCheckInToken.revoked_at.is_(None),
        )
    ).all()
    for t in active_tokens:
        t.revoked_at = now
    raw = new_token()
    tok = EventCheckInToken(
        organization_id=ev.organization_id,
        event_id=ev.id,
        token_hash=token_digest(raw),
        expires_at=expires_at,
        created_by_user_id=ctx.user_id,
    )
    db.add(tok)
    db.flush()
    service._audit(
        db,
        ctx,
        "event.qr_code_issued",
        ev.id,
        {"token_id": str(tok.id), "expires_at": expires_at.isoformat()},
    )
    base = get_settings().public_web_url.rstrip("/")
    return QrCheckInCodeOut(
        event_id=ev.id,
        token=raw,
        check_in_url=f"{base}/events/{ev.id}?checkin={raw}",
        expires_at=expires_at,
    )


def _require_can_check_in(db, ctx, ev: Event, user_id: uuid.UUID) -> None:
    """The organizer may check in another member of the organization."""
    if not service._can_manage(ctx, ev):
        raise Forbidden("Only the organizer can check in another user", code="permission_denied")
    member = db.scalar(
        select(Membership.id).where(
            Membership.organization_id == ctx.org_id,
            Membership.user_id == user_id,
            Membership.status == "ACTIVE",
            Membership.kind == "MEMBER",
        )
    )
    if member is None:
        raise NotFound("User not found in organization")


def qr_check_in(db, ctx, event_id, body: QrCheckInIn) -> QrCheckInOut:
    """Server-validated QR check-in with expiry, duplicate prevention, and capacity check."""
    ev = service.get_visible(db, ctx, event_id, lock=True)
    now = datetime.now(UTC)
    if S(ev.status) not in (S.SCHEDULED, S.ACTIVE) or not (
        ev.starts_at - CHECK_IN_OPENS <= now < ev.ends_at
    ):
        raise InvalidState("Check-in is not open for this event", code="check_in_closed")
    tok = db.scalar(
        select(EventCheckInToken).where(
            EventCheckInToken.organization_id == ev.organization_id,
            EventCheckInToken.event_id == ev.id,
            EventCheckInToken.token_hash == token_digest(body.token),
        )
    )
    if tok is None or tok.revoked_at is not None or tok.expires_at <= now:
        raise UnprocessableEntity("Invalid or expired QR check-in code", code="invalid_qr_token")
    target_user_id = body.user_id or ctx.user_id
    if target_user_id != ctx.user_id:
        _require_can_check_in(db, ctx, ev, target_user_id)
    p = db.scalar(
        select(EventParticipant).where(
            EventParticipant.event_id == ev.id, EventParticipant.user_id == target_user_id
        )
    )
    if p is not None and p.rsvp_status in ("DECLINED", "CANCELLED"):
        raise Forbidden("Participant declined or was removed from this event", code="not_attending")
    if p is not None and p.rsvp_status == "WAITLISTED":
        raise Conflict("Participant is currently on the waitlist", code="waitlisted")
    if p is None and ev.visibility == "INVITE_ONLY":
        raise Forbidden("This event is invitation-only", code="not_invited")
    existing = db.scalar(
        select(EventAttendance).where(
            EventAttendance.event_id == ev.id, EventAttendance.user_id == target_user_id
        )
    )
    if existing is not None:
        return QrCheckInOut(
            event_id=ev.id,
            user_id=target_user_id,
            status=existing.status,
            method=existing.method,
            already_checked_in=True,
        )
    if p is None or p.rsvp_status != "ACCEPTED":
        service.require_free_seat(db, ev, target_user_id)
    status = "LATE" if now > ev.starts_at + LATE_AFTER else "PRESENT"
    _record(db, ev, target_user_id, status, "QR_CODE", ctx.user_id, now)
    service._audit(
        db,
        ctx,
        "event.qr_check_in",
        ev.id,
        {"user_id": str(target_user_id), "status": status},
    )
    return QrCheckInOut(
        event_id=ev.id,
        user_id=target_user_id,
        status=status,
        method="QR_CODE",
        already_checked_in=False,
    )


ICS_STATUS = {
    **dict.fromkeys((S.SCHEDULED, S.ACTIVE, S.COMPLETED), "CONFIRMED"),
    S.CANCELLED: "CANCELLED",
}


def _fold(line: str) -> str:
    """RFC 5545 3.1: at most 75 octets a line; the next one starts with a space."""
    out, size = "", 0
    for ch in line:
        n = len(ch.encode())
        if size + n > 75:
            out, size = out + "\r\n ", 1
        out, size = out + ch, size + n
    return out


def event_ics(db, ctx, event_id) -> str:
    """RFC 5545 VCALENDAR export for a single event (EV-15)."""
    ev = service.get_visible(db, ctx, event_id)

    def _esc(val: str) -> str:
        return (
            val.replace("\\", "\\\\")
            .replace("\r\n", "\n")
            .replace("\r", "\n")
            .replace("\n", "\\n")
            .replace(",", "\\,")
            .replace(";", "\\;")
        )

    def _fmt(dt: datetime) -> str:
        return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")

    loc = ev.location_text or ev.online_url or ""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//OfficeFlow//Events 1.0//EN",
        "CALSCALE:GREGORIAN",
        "BEGIN:VEVENT",
        f"UID:event-{ev.id}@officeflow",
        f"DTSTAMP:{_fmt(datetime.now(UTC))}",
        f"DTSTART:{_fmt(ev.starts_at)}",
        f"DTEND:{_fmt(ev.ends_at)}",
        f"SUMMARY:{_esc(ev.title)}",
        f"DESCRIPTION:{_esc(ev.description)}",
        *([] if not loc else [f"LOCATION:{_esc(loc)}"]),
        f"STATUS:{ICS_STATUS.get(S(ev.status), 'TENTATIVE')}",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ]
    return "\r\n".join(_fold(line) for line in lines)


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
        # Said yes, but neither present nor excused: the same count as in the event report.
        present = select(EventAttendance.user_id).where(
            EventAttendance.event_id == ev.id, EventAttendance.status != "ABSENT"
        )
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
