"""Calendar synchronization for EXTERNAL-mode resources (ADR-0014).

Push: every change of a booking on an external resource emits
`booking.calendar_sync`; the `calendar.push` outbox consumer makes the provider
match the booking's *current* state. It is state-based, so duplicate or
reordered deliveries converge instead of replaying stale commands.

Pull: the `calendar.pull` job reads provider changes with a sync token and
applies them; the provider calendar is authoritative for these resources.
Echoes of our own writes are skipped by etag (loop prevention).
"""

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import audit, modules, outbox
from app.core.config import get_settings
from app.core.l10n import T
from app.core.notifications import Message
from app.core.scheduler import Job, JobContext, register_job
from app.modules.booking import providers
from app.modules.booking.models import (
    ACTIVE_STATUSES,
    Booking,
    CalendarConnection,
    CalendarSyncIssue,
    Resource,
)

log = logging.getLogger(__name__)

OUTBOX_SYNC = "booking.calendar_sync"
OUTBOX_CONFIRMED = "booking.external_confirmed"
OUTBOX_REJECTED = "booking.external_rejected"
OUTBOX_SYNC_FAILED = "booking.sync_failed"
OUTBOX_CHANGED_EXTERNALLY = "booking.changed_externally"
PUSH_CONSUMER = "calendar.push"
PUSH_MAX_ATTEMPTS = 6
EXCLUSION_VIOLATION = "23P01"


def request_sync(db: Session, b: Booking, correlation_id: str | None = None) -> None:
    b.external_sync = "PENDING"
    db.flush()
    outbox.emit(
        db,
        organization_id=b.organization_id,
        event_type=OUTBOX_SYNC,
        payload={"booking_id": str(b.id)},
        correlation_id=correlation_id,
    )


def record_issue(
    db: Session, org_id, kind: str, detail: str, *, resource_id=None, booking_id=None
) -> CalendarSyncIssue:
    issue = CalendarSyncIssue(
        organization_id=org_id,
        kind=kind,
        detail=detail[:2000],
        resource_id=resource_id,
        booking_id=booking_id,
    )
    db.add(issue)
    db.flush()
    return issue


def _notify(db: Session, b: Booking, event_type: str, **extra) -> None:
    outbox.emit(
        db,
        organization_id=b.organization_id,
        event_type=event_type,
        payload={"booking_id": str(b.id), **extra},
    )


def _audit(db, b: Booking, action: str, data=None) -> None:
    audit.record(
        db,
        action=action,
        entity_type="booking",
        entity_id=b.id,
        organization_id=b.organization_id,
        actor_user_id=None,
        data=data,
    )


def _summary(b: Booking) -> str:
    return (b.purpose or ("Blocked" if b.kind == "BLOCK" else "Reserved"))[:200] + " (OfficeFlow)"


# ------------------------------------------------------------------ push


def _write_event(prov: providers.CalendarProvider, r: Resource, b: Booking):
    """The provider's event for the booking. A declined move takes the old event away
    too: the booking is over, and nothing would ever delete it."""
    calendar_id, event_id = r.external_calendar_id or "", providers.event_id_for(b.id)
    try:
        return prov.upsert(calendar_id, event_id, b.starts_at, b.ends_at, _summary(b))
    except providers.SlotTaken:
        if b.external_event_id:
            prov.delete(calendar_id, event_id)
        raise


def _calendar_is_behind(db: Session, b: Booking) -> bool:
    """Another booking of the resource was moved or cancelled here, but the calendar does
    not know it yet, so a declined slot may be free in fact."""
    other = select(Booking.id).where(
        Booking.resource_id == b.resource_id,
        Booking.id != b.id,
        Booking.external_event_id.is_not(None),
        Booking.external_sync == "PENDING",
    )
    return db.scalar(other.limit(1)) is not None


def push(db: Session, event: outbox.OutboxEvent, delivery: outbox.OutboxDelivery) -> None:
    b = db.scalar(
        select(Booking)
        .where(
            Booking.organization_id == event.organization_id,
            Booking.id == uuid.UUID(event.payload["booking_id"]),
        )
        .with_for_update()
    )
    if b is None or b.external_sync != "PENDING":
        return  # already settled (duplicate delivery) or not an external booking
    r = db.get(Resource, b.resource_id)
    if r is None:
        return
    conn = (
        db.get(CalendarConnection, r.calendar_connection_id) if r.calendar_connection_id else None
    )
    last_attempt = delivery.attempts + 1 >= PUSH_MAX_ATTEMPTS
    try:
        ext = _write_or_delete(db, conn, r, b)
    except providers.SlotTaken as e:
        if not last_attempt and _calendar_is_behind(db, b):
            raise providers.ProviderError(f"{e}; an earlier change is still on its way") from e
        _reject(db, b, r, str(e))
        return
    except providers.ProviderError as e:
        permanent = isinstance(e, providers.AuthError)
        if conn is not None and permanent:
            conn.status = "REVOKED" if conn.status == "REVOKED" else "ERROR"
            conn.last_error = str(e)[:2000]
        if not (last_attempt or permanent):
            raise
        _fail(db, b, r, str(e))
        return
    b.external_sync, b.sync_error = "SYNCED", None
    b.external_synced_at = datetime.now(UTC)
    if ext is not None:
        b.external_event_id, b.external_etag = ext.id, ext.etag
        if b.status == "PENDING_EXTERNAL":
            b.status = "CONFIRMED"
            _audit(db, b, "booking.external_confirmed", {"external_event_id": ext.id})
            _notify(db, b, OUTBOX_CONFIRMED)
    db.flush()


def _write_or_delete(
    db: Session, conn: CalendarConnection | None, r: Resource, b: Booking
) -> providers.ExternalEvent | None:
    """Make the calendar show the booking as it is here. Returns the event, if there is one."""
    if conn is None or r.external_calendar_id is None:
        raise providers.AuthError("resource is no longer mapped to a calendar")
    prov = providers.for_connection(db, conn)
    if b.status in ("PENDING_EXTERNAL", "CONFIRMED"):
        return _write_event(prov, r, b)
    if b.external_event_id or b.status in ("CANCELLED", "REJECTED"):
        prov.delete(r.external_calendar_id, providers.event_id_for(b.id))
    return None


def _reject(db: Session, b: Booking, r: Resource, reason: str) -> None:
    b.status, b.external_sync, b.sync_error = "REJECTED", "SYNCED", reason[:2000]
    b.external_synced_at = datetime.now(UTC)
    record_issue(
        db, b.organization_id, "EXTERNAL_REJECTED", reason, resource_id=r.id, booking_id=b.id
    )
    _audit(db, b, "booking.external_rejected", {"reason": reason})
    _notify(db, b, OUTBOX_REJECTED, reason=reason)


def _fail(db: Session, b: Booking, r: Resource, error: str) -> None:
    b.external_sync, b.sync_error = "FAILED", error[:2000]
    if b.status == "PENDING_EXTERNAL":
        # Never treat the local row as confirmed: the provider did not say so.
        b.status = "SYNC_ERROR"
        kind = "PUSH_FAILED"
    else:
        kind = "DELETE_FAILED" if b.status in ("CANCELLED", "REJECTED") else "PUSH_FAILED"
    record_issue(db, b.organization_id, kind, error, resource_id=r.id, booking_id=b.id)
    _audit(db, b, "booking.sync_failed", {"error": error[:500]})
    _notify(db, b, OUTBOX_SYNC_FAILED, error=error[:300])
    db.flush()


# ------------------------------------------------------------------ pull


def _booking_of(db: Session, r: Resource, event_id: str) -> Booking | None:
    mine = select(Booking).where(Booking.resource_id == r.id).with_for_update()
    b = db.scalar(mine.where(Booking.external_event_id == event_id))
    if b is None and (own := providers.booking_id_from(event_id)) is not None:
        # Our event whose id was never stored (crash between provider write and
        # commit): recognize it by the deterministic id.
        b = db.scalar(mine.where(Booking.id == own))
    return b


def _fits(db: Session, change: Callable[[], None]) -> bool:
    """Apply the change unless the slot is taken by another booking."""
    try:
        with db.begin_nested():
            change()
            db.flush()
    except IntegrityError as e:
        if getattr(e.orig, "sqlstate", None) != EXCLUSION_VIOLATION:
            raise
        return False
    return True


def _import_event(
    db: Session, r: Resource, conn: CalendarConnection, ev: providers.ExternalEvent
) -> str:
    if ev.cancelled or ev.ends_at <= ev.starts_at:
        return "ignored"
    b = Booking(
        organization_id=r.organization_id,
        resource_id=r.id,
        user_id=conn.created_by_user_id,
        kind="EXTERNAL",
        purpose=("External: " + ev.summary)[:300],
        starts_at=ev.starts_at,
        ends_at=ev.ends_at,
        timezone="UTC",
        status="CONFIRMED",
        external_sync="SYNCED",
        external_event_id=ev.id,
        external_etag=ev.etag,
        external_synced_at=datetime.now(UTC),
    )
    if _fits(db, lambda: db.add(b)):
        return "imported"
    record_issue(
        db,
        r.organization_id,
        "CONFLICT",
        f"external event {ev.id} ({ev.starts_at.isoformat()} - "
        f"{ev.ends_at.isoformat()}) overlaps a local booking",
        resource_id=r.id,
    )
    return "conflict"


def _apply_external(
    db: Session,
    r: Resource,
    conn: CalendarConnection,
    ev: providers.ExternalEvent,
    freed: list[tuple[datetime, datetime]],
) -> str:
    b = _booking_of(db, r, ev.id)
    if b is None:
        return _import_event(db, r, conn, ev)
    if b.external_etag == ev.etag and b.external_event_id == ev.id:
        return "unchanged"  # echo of our own write
    if b.external_sync == "PENDING":
        # A local change is still on its way out; ours wins only if the push
        # succeeds, and the push compares nothing, so record the collision.
        record_issue(
            db,
            r.organization_id,
            "CONFLICT",
            f"event {ev.id} changed in the calendar while a local change was "
            "pending; the local change will overwrite it",
            resource_id=r.id,
            booking_id=b.id,
        )
        return "conflict"
    b.external_event_id, b.external_etag = ev.id, ev.etag
    b.external_synced_at = datetime.now(UTC)
    db.flush()
    if ev.cancelled:
        _cancel_from_outside(db, b, freed)
        return "cancelled"
    if b.status not in ACTIVE_STATUSES:
        return "ignored"  # we cancelled it; our delete is pending or done
    if (b.starts_at, b.ends_at) == (ev.starts_at, ev.ends_at):
        return "unchanged"
    if ev.ends_at <= ev.starts_at:
        return "ignored"
    return _move_from_outside(db, r, b, ev, freed)


def _cancel_from_outside(db: Session, b: Booking, freed: list[tuple[datetime, datetime]]) -> None:
    if b.status not in ACTIVE_STATUSES:
        return
    freed.append((b.starts_at, b.ends_at))
    b.status, b.cancelled_at = "CANCELLED", datetime.now(UTC)
    b.cancel_reason = "cancelled in the external calendar"
    _audit(db, b, "booking.cancelled_externally")
    if b.kind != "EXTERNAL":
        _notify(db, b, OUTBOX_CHANGED_EXTERNALLY, change="cancelled")
    db.flush()


def _move_from_outside(
    db: Session,
    r: Resource,
    b: Booking,
    ev: providers.ExternalEvent,
    freed: list[tuple[datetime, datetime]],
) -> str:
    old_period = (b.starts_at, b.ends_at)

    def move() -> None:
        if b.starts_at != ev.starts_at:
            b.checked_in_at = None
        b.starts_at, b.ends_at = ev.starts_at, ev.ends_at
        if b.status == "PENDING_EXTERNAL":
            b.status = "CONFIRMED"

    if not _fits(db, move):
        db.refresh(b)
        record_issue(
            db,
            r.organization_id,
            "CONFLICT",
            f"event {ev.id} was moved in the calendar to "
            f"{ev.starts_at.isoformat()} - {ev.ends_at.isoformat()}, which overlaps "
            "another local booking",
            resource_id=r.id,
            booking_id=b.id,
        )
        return "conflict"
    freed.append(old_period)
    _audit(
        db,
        b,
        "booking.changed_externally",
        {
            "from": tuple(t.isoformat() for t in old_period),
            "to": (b.starts_at.isoformat(), b.ends_at.isoformat()),
        },
    )
    if b.kind != "EXTERNAL":
        _notify(db, b, OUTBOX_CHANGED_EXTERNALLY, change="rescheduled")
    return "updated"


def pull_resource(db: Session, r: Resource) -> dict:
    from app.modules.booking.service import promote_waitlist

    conn = db.get(CalendarConnection, r.calendar_connection_id)
    if conn is None or conn.status == "REVOKED" or r.external_calendar_id is None:
        return {"skipped": "no active connection"}
    prov = providers.for_connection(db, conn)
    full = r.sync_token is None
    try:
        items, token = prov.changes(r.external_calendar_id, r.sync_token)
    except providers.SyncTokenExpired as e:
        record_issue(
            db,
            r.organization_id,
            "TOKEN_EXPIRED",
            f"{e}; performed a full resync",
            resource_id=r.id,
        )
        items, token = prov.changes(r.external_calendar_id, None)
        full = True
    stats: dict[str, int] = {}
    seen: set[str] = set()
    freed: list[tuple[datetime, datetime]] = []
    for ev in items:
        seen.add(ev.id)
        outcome = _apply_external(db, r, conn, ev, freed)
        stats[outcome] = stats.get(outcome, 0) + 1
    if full and prov.full_listing_is_complete:
        # A full listing omits deleted events: whatever we hold as synced and
        # upcoming but the provider no longer lists is gone there.
        missing = db.scalars(
            select(Booking)
            .where(
                Booking.resource_id == r.id,
                Booking.status == "CONFIRMED",
                Booking.external_sync == "SYNCED",
                Booking.external_event_id.is_not(None),
                Booking.ends_at > datetime.now(UTC),
                Booking.external_event_id.not_in(seen or {""}),
            )
            .with_for_update()
        ).all()
        for b in missing:
            if b.external_event_id is None:
                continue
            _apply_external(
                db,
                r,
                conn,
                providers.ExternalEvent(
                    b.external_event_id, b.starts_at, b.ends_at, "", True, "gone"
                ),
                freed,
            )
            stats["cancelled"] = stats.get("cancelled", 0) + 1
    r.sync_token, r.last_pulled_at = token, datetime.now(UTC)
    conn.last_checked_at, conn.last_error = datetime.now(UTC), None
    if conn.status == "ERROR":
        conn.status = "ACTIVE"
    db.flush()
    for starts_at, ends_at in freed:  # after every change: another event may have moved in
        promote_waitlist(db, r.id, starts_at, ends_at, None)
    return stats


def _has_open_issue(db: Session, r: Resource, kind: str) -> bool:
    issue = select(CalendarSyncIssue.id).where(
        CalendarSyncIssue.resource_id == r.id,
        CalendarSyncIssue.kind == kind,
        CalendarSyncIssue.status == "OPEN",
    )
    return db.scalar(issue.limit(1)) is not None


def pull_job(db: Session, ctx: JobContext) -> dict:
    due = ctx.now - timedelta(seconds=get_settings().calendar_pull_interval_seconds)
    resources = db.scalars(
        select(Resource)
        .join(CalendarConnection, CalendarConnection.id == Resource.calendar_connection_id)
        .where(
            Resource.calendar_mode == "EXTERNAL",
            CalendarConnection.status != "REVOKED",
            (Resource.last_pulled_at.is_(None)) | (Resource.last_pulled_at <= due),
        )
        .order_by(Resource.last_pulled_at.nulls_first())
        .limit(get_settings().job_batch_size)
        .with_for_update(skip_locked=True, of=Resource)
    ).all()
    totals: dict[str, int] = {"resources": 0, "errors": 0}
    for r in resources:
        if not modules.is_enabled(db, r.organization_id, "booking"):
            r.last_pulled_at = ctx.now  # to the back of the queue
            continue
        try:
            with db.begin_nested():
                stats = pull_resource(db, r)
        except providers.ProviderError as e:
            totals["errors"] += 1
            conn = db.get(CalendarConnection, r.calendar_connection_id)
            if conn is not None:
                conn.last_error, conn.last_checked_at = str(e)[:2000], ctx.now
                if isinstance(e, providers.AuthError) and conn.status == "ACTIVE":
                    conn.status = "ERROR"
            if not _has_open_issue(db, r, "PULL_FAILED"):  # one outage, one issue
                record_issue(db, r.organization_id, "PULL_FAILED", str(e), resource_id=r.id)
            r.last_pulled_at = ctx.now  # back off until the next interval
            log.warning("calendar pull failed for resource %s: %s", r.id, e)
            continue
        totals["resources"] += 1
        for k, v in stats.items():
            if isinstance(v, int):
                totals[k] = totals.get(k, 0) + v
    return totals


# ------------------------------------------------------------------ notifications


_CHANGES = {
    "cancelled": T("cancelled", "скасовано"),
    "rescheduled": T("rescheduled", "перенесено"),
}


def _detail(payload: dict) -> str | T:
    if payload.get("change"):
        change = payload["change"]
        return T(" - {change}", " - {change}", change=_CHANGES.get(change, change))
    # The provider's own message, in whatever language it came.
    detail = payload.get("reason") or payload.get("error")
    return f" - {detail}" if detail else ""


def _owner(title: T):
    def build(db: Session, ev: outbox.OutboxEvent) -> list[Message]:
        b = db.get(Booking, uuid.UUID(ev.payload["booking_id"]))
        if b is None:
            return []
        tz = ZoneInfo(b.timezone)
        body = T(
            "{start} - {end}{detail}",
            "{start} - {end}{detail}",
            start=f"{b.starts_at.astimezone(tz):%Y-%m-%d %H:%M}",
            end=f"{b.ends_at.astimezone(tz):%Y-%m-%d %H:%M}",
            detail=_detail(ev.payload),
        )
        return [
            Message(
                user_id,
                T(
                    "{what}: {purpose}",
                    "{what}: {purpose}",
                    what=title,
                    purpose=b.purpose or T("booking", "бронювання"),
                ),
                body,
                {"booking_id": str(b.id), "resource_id": str(b.resource_id)},
            )
            for user_id in {b.user_id, b.booked_for_user_id}
            if user_id is not None
        ]

    return build


def register() -> None:
    from app.core.notifications import register_builder

    outbox.register_consumer(
        outbox.Consumer(
            PUSH_CONSUMER, push, frozenset({OUTBOX_SYNC}), max_attempts=PUSH_MAX_ATTEMPTS
        )
    )
    register_builder(
        OUTBOX_CONFIRMED,
        _owner(T("Booking confirmed by calendar", "Календар підтвердив бронювання")),
    )
    register_builder(
        OUTBOX_REJECTED, _owner(T("Booking declined by calendar", "Календар відхилив бронювання"))
    )
    register_builder(
        OUTBOX_SYNC_FAILED,
        _owner(T("Booking calendar sync failed", "Не вдалося синхронізувати бронювання")),
    )
    register_builder(
        OUTBOX_CHANGED_EXTERNALLY,
        _owner(T("Booking changed in calendar", "Бронювання змінено в календарі")),
    )
    register_job(Job("calendar.pull", timedelta(minutes=1), pull_job))
