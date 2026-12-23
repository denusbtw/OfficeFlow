"""Calendar connections, resource mappings, sync issues, mock controls, ICS (ADR-0014)."""

import json
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.core import audit, crypto
from app.core.errors import Conflict, InvalidState, NotFound, UnprocessableEntity
from app.core.paging import fetch_page
from app.core.permissions import Perm
from app.modules.booking import providers, sync
from app.modules.booking.models import (
    ACTIVE_STATUSES,
    Booking,
    CalendarConnection,
    CalendarSyncIssue,
    MockCalendarEvent,
    Resource,
)
from app.modules.booking.schemas import (
    BookingOut,
    CalendarConnectionCreate,
    MockEventIn,
    ResourceCalendarIn,
)

# ------------------------------------------------------------------ connections


def get_connection(db, ctx, connection_id, *, lock=False) -> CalendarConnection:
    ctx.require(Perm.CALENDARS_MANAGE)
    stmt = select(CalendarConnection).where(
        CalendarConnection.organization_id == ctx.org_id, CalendarConnection.id == connection_id
    )
    if lock:
        stmt = stmt.with_for_update()
    c = db.scalar(stmt)
    if c is None:
        raise NotFound("Calendar connection not found")
    return c


def list_connections(db, ctx):
    ctx.require(Perm.CALENDARS_MANAGE)
    return db.scalars(
        select(CalendarConnection)
        .where(CalendarConnection.organization_id == ctx.org_id)
        .order_by(CalendarConnection.name)
    ).all()


def create_connection(db, ctx, body: CalendarConnectionCreate) -> CalendarConnection:
    ctx.require(Perm.CALENDARS_MANAGE)
    creds = None
    if body.provider == "GOOGLE":
        if body.credentials is None:
            raise UnprocessableEntity(
                "Google connections need a service-account key", code="credentials_required"
            )
        try:
            creds = providers.validate_google_credentials(body.credentials)
        except ValueError as e:
            raise UnprocessableEntity(str(e), code="invalid_credentials") from None
    elif body.credentials is not None:
        raise UnprocessableEntity(
            "The mock provider takes no credentials", code="invalid_credentials"
        )
    c = CalendarConnection(
        organization_id=ctx.org_id,
        name=body.name,
        provider=body.provider,
        status="ACTIVE",
        created_by_user_id=ctx.user_id,
    )
    db.add(c)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict(
            "A calendar connection with this name exists", code="calendar_connection_exists"
        ) from None
    if creds is not None:
        c.credentials = crypto.encrypt(json.dumps(creds), providers.credentials_aad(c.id))
        db.flush()
    audit.record_by(
        db,
        ctx,
        "calendar_connection.created",
        "calendar_connection",
        c.id,
        {"provider": c.provider, "name": c.name},
    )
    return c


def test_connection(db, ctx, connection_id, calendar_id: str | None) -> CalendarConnection:
    c = get_connection(db, ctx, connection_id, lock=True)
    if c.status == "REVOKED":
        raise InvalidState("Connection is revoked", code="connection_revoked")
    try:
        providers.for_connection(db, c).test(calendar_id)
    except providers.ProviderError as e:
        c.status, c.last_error = "ERROR", str(e)[:2000]
    else:
        c.status, c.last_error = "ACTIVE", None
    c.last_checked_at = datetime.now(UTC)
    db.flush()
    audit.record_by(
        db, ctx, "calendar_connection.tested", "calendar_connection", c.id, {"status": c.status}
    )
    return c


def revoke_connection(db, ctx, connection_id) -> CalendarConnection:
    """Wipes stored credentials. Resources stay mapped (so the mapping is visible)
    but new bookings on them fail with calendar_unavailable until re-mapped."""
    c = get_connection(db, ctx, connection_id, lock=True)
    if c.status != "REVOKED":
        c.status, c.credentials, c.revoked_at = "REVOKED", None, datetime.now(UTC)
        db.flush()
        audit.record_by(db, ctx, "calendar_connection.revoked", "calendar_connection", c.id)
    return c


# ------------------------------------------------------------------ resource mapping


def set_resource_calendar(db, ctx, resource_id, body: ResourceCalendarIn) -> Resource:
    ctx.require(Perm.CALENDARS_MANAGE)
    from app.modules.booking.service import get_resource, promote_waitlist

    r = get_resource(db, ctx, resource_id, lock=True)
    now = datetime.now(UTC)
    if body.mode == "EXTERNAL":
        conn = get_connection(db, ctx, body.connection_id)
        if conn.status == "REVOKED":
            raise InvalidState("Connection is revoked", code="connection_revoked")
        mapping_changes = (r.calendar_mode, r.calendar_connection_id, r.external_calendar_id) != (
            "EXTERNAL",
            conn.id,
            body.external_calendar_id,
        )
        if mapping_changes:
            upcoming = db.scalar(
                select(func.count())
                .select_from(Booking)
                .where(
                    Booking.resource_id == r.id,
                    Booking.status.in_(ACTIVE_STATUSES),
                    Booking.ends_at > now,
                )
            )
            if upcoming:
                # Conservative: we do not silently push or drop existing
                # reservations into a calendar that may already be full.
                raise Conflict(
                    "Resolve upcoming bookings before changing the calendar mapping",
                    code="resource_has_upcoming_bookings",
                    details={"upcoming": upcoming},
                )
            r.calendar_mode, r.calendar_connection_id = "EXTERNAL", conn.id
            r.external_calendar_id, r.sync_token, r.last_pulled_at = (
                body.external_calendar_id,
                None,
                None,
            )
    else:
        if r.calendar_mode == "EXTERNAL":
            pending = db.scalar(
                select(func.count())
                .select_from(Booking)
                .where(
                    Booking.resource_id == r.id,
                    or_(
                        Booking.status.in_(("PENDING_EXTERNAL", "SYNC_ERROR")),
                        Booking.external_sync == "PENDING",  # a deletion is on its way
                    ),
                )
            )
            if pending:
                raise Conflict(
                    "Bookings still wait for the external calendar",
                    code="resource_has_pending_sync",
                    details={"pending": pending},
                )
            # Imported busy blocks described the external calendar; without the
            # mapping they would block the room for no reason.
            db.execute(
                update(Booking)
                .where(
                    Booking.resource_id == r.id,
                    Booking.kind == "EXTERNAL",
                    Booking.status.in_(ACTIVE_STATUSES),
                )
                .values(
                    status="CANCELLED",
                    cancelled_at=now,
                    cancel_reason="calendar unlinked",
                    version=Booking.version + 1,
                )
                .execution_options(synchronize_session=False)
            )
            # B3: clear external_sync on local bookings so cancel/edit skips unlinked calendar.
            db.execute(
                update(Booking)
                .where(
                    Booking.resource_id == r.id,
                    Booking.kind != "EXTERNAL",
                    Booking.external_sync.is_not(None),
                )
                .values(external_sync=None)
                .execution_options(synchronize_session=False)
            )
        r.calendar_mode, r.calendar_connection_id = "INTERNAL", None
        r.external_calendar_id, r.sync_token, r.last_pulled_at = None, None, None
    db.flush()
    audit.record_by(
        db,
        ctx,
        "resource.calendar_mapped",
        "resource",
        r.id,
        {
            "mode": r.calendar_mode,
            "connection_id": str(r.calendar_connection_id) if r.calendar_connection_id else None,
            "external_calendar_id": r.external_calendar_id,
        },
    )
    promote_waitlist(db, r.id, None, None, ctx.correlation_id)
    return r


def pull_now(db, ctx, resource_id) -> dict:
    ctx.require(Perm.CALENDARS_MANAGE)
    from app.modules.booking.service import get_resource

    r = get_resource(db, ctx, resource_id, lock=True)
    if r.calendar_mode != "EXTERNAL":
        raise InvalidState("Resource is not mapped to an external calendar", code="not_external")
    try:
        with db.begin_nested():
            return sync.pull_resource(db, r)
    except providers.ProviderError as e:
        raise Conflict(f"Calendar pull failed: {e}", code="calendar_unavailable") from None


# ------------------------------------------------------------------ issues


def _require_review(ctx) -> None:
    if not (ctx.has(Perm.CALENDARS_MANAGE) or ctx.has(Perm.BOOKINGS_MANAGE_RESOURCES)):
        ctx.require(Perm.CALENDARS_MANAGE)


def list_issues(db, ctx, status: str | None, limit: int, offset: int):
    _require_review(ctx)
    stmt = select(CalendarSyncIssue).where(CalendarSyncIssue.organization_id == ctx.org_id)
    if status:
        stmt = stmt.where(CalendarSyncIssue.status == status)
    ordered = stmt.order_by(CalendarSyncIssue.created_at.desc(), CalendarSyncIssue.id)
    rows, total = fetch_page(db, ordered, limit, offset)
    return rows.scalars().all(), total


def resolve_issue(db, ctx, issue_id) -> CalendarSyncIssue:
    _require_review(ctx)
    i = db.scalar(
        select(CalendarSyncIssue)
        .where(CalendarSyncIssue.organization_id == ctx.org_id, CalendarSyncIssue.id == issue_id)
        .with_for_update()
    )
    if i is None:
        raise NotFound("Sync issue not found")
    if i.status != "RESOLVED":
        i.status, i.resolved_at, i.resolved_by_user_id = "RESOLVED", datetime.now(UTC), ctx.user_id
        db.flush()
        audit.record_by(db, ctx, "calendar_sync_issue.resolved", "calendar_sync_issue", i.id)
    return i


# ------------------------------------------------------------------ mock controls


def _mock(db, ctx, connection_id, *, lock=False) -> providers.MockCalendarProvider:
    from app.core.config import get_settings

    if get_settings().environment not in ("development", "test"):
        raise NotFound("Mock calendar controls are disabled in this environment")
    c = get_connection(db, ctx, connection_id, lock=lock)
    if c.provider != "MOCK":
        raise InvalidState("Only mock connections can be driven directly", code="not_mock")
    return providers.MockCalendarProvider(db, c)


def reencrypt_connections(db, batch_size: int) -> int:
    """Re-encrypt stored calendar connection credentials under the active keyring kid."""
    kid = crypto.active_kid()
    if kid is None:
        return 0
    current = f"{crypto.PREFIX}{kid}:%"
    rows = db.scalars(
        select(CalendarConnection)
        .where(
            CalendarConnection.credentials.is_not(None),
            ~CalendarConnection.credentials.like(current),
        )
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    ).all()
    changed = 0
    for c in rows:
        aad = providers.credentials_aad(c.id)
        if crypto.needs_reencrypt(c.credentials):
            plain = crypto.decrypt(c.credentials, aad)
            c.credentials = crypto.encrypt(plain, aad)
            changed += 1
    return changed


def mock_list(db, ctx, connection_id, calendar_id: str):
    m = _mock(db, ctx, connection_id)
    return db.scalars(
        select(MockCalendarEvent)
        .where(
            MockCalendarEvent.connection_id == m.conn.id,
            MockCalendarEvent.calendar_id == calendar_id,
        )
        .order_by(MockCalendarEvent.starts_at)
    ).all()


def mock_put(db, ctx, connection_id, body: MockEventIn):
    """Simulates a person changing the calendar outside OfficeFlow."""
    m = _mock(db, ctx, connection_id)
    m.put_event(
        body.calendar_id,
        body.event_id,
        body.starts_at,
        body.ends_at,
        body.summary,
        cancelled=body.cancelled,
    )
    return db.get(MockCalendarEvent, (m.conn.id, body.calendar_id, body.event_id))


def mock_expire_tokens(db, ctx, connection_id, calendar_id: str) -> None:
    _mock(db, ctx, connection_id).expire_tokens(calendar_id)


def mock_outage(db, ctx, connection_id, calendar_id: str, until: datetime | None) -> None:
    m = _mock(db, ctx, connection_id)
    m._calendar(calendar_id).outage_until = until
    db.flush()


# ------------------------------------------------------------------ ICS


def _ics_text(v: str) -> str:
    return (
        v.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "\\n")
    )


def _fold(line: str) -> str:
    """RFC 5545 3.1: lines over 75 octets continue with CRLF + space."""
    out: list[str] = []
    cur = b""
    for ch in line:
        enc = ch.encode()
        if len(cur) + len(enc) > (75 if not out else 74):
            out.append(cur.decode())
            cur = b""
        cur += enc
    out.append(cur.decode())
    return "\r\n ".join(out)


def _utc(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def ics(
    resource: Resource, bookings: Sequence[Booking | BookingOut], host: str = "officeflow"
) -> str:
    now = _utc(datetime.now(UTC))
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//OfficeFlow//Booking//EN",
        "CALSCALE:GREGORIAN",
        f"X-WR-CALNAME:{_ics_text(resource.name)}",
    ]
    for b in bookings:
        summary = b.purpose or ("Blocked" if b.kind == "BLOCK" else "Reserved")
        lines += [
            "BEGIN:VEVENT",
            f"UID:{b.id}@{host}",
            f"DTSTAMP:{now}",
            f"DTSTART:{_utc(b.starts_at)}",
            f"DTEND:{_utc(b.ends_at)}",
            f"SUMMARY:{_ics_text(summary)}",
            f"LOCATION:{_ics_text(resource.location or resource.name)}",
            f"SEQUENCE:{b.version}",
            "STATUS:"
            + (
                "CANCELLED"
                if b.status == "CANCELLED"
                else "CONFIRMED"
                if b.status == "CONFIRMED"
                else "TENTATIVE"
            ),
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(x) for x in lines) + "\r\n"
