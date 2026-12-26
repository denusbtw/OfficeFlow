"""Events background jobs (ADR-0009).

Per-organization settings are applied in SQL (outer join on the module
configuration), so organizations that opted out never occupy a batch slot.
"""

from datetime import timedelta

from sqlalchemy import Integer, and_, cast, func, literal, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core import audit, modules, outbox
from app.core.config import get_settings
from app.core.models import ModuleConfiguration
from app.core.scheduler import Job, JobContext, register_job
from app.modules.events.models import Event, EventReminder
from app.modules.events.state import S

OUTBOX_REMINDER = "events.event_reminder"
OUTBOX_STARTED = "events.event_started"
OUTBOX_COMPLETED = "events.event_completed"
REMINDER_KIND = "before_start"


def _cfg_join(stmt):
    return stmt.outerjoin(
        ModuleConfiguration,
        and_(
            ModuleConfiguration.organization_id == Event.organization_id,
            ModuleConfiguration.module_id == "events",
        ),
    )


def _enabled():
    return func.coalesce(ModuleConfiguration.enabled, True)


def _setting(key: str):
    return ModuleConfiguration.settings[key].astext


def lifecycle(db: Session, ctx: JobContext) -> dict:
    now = ctx.now
    auto = func.coalesce(_setting("auto_lifecycle"), "true") != "false"
    stmt = (
        _cfg_join(select(Event))
        .where(
            _enabled(),
            auto,
            or_(
                and_(Event.status == S.SCHEDULED, Event.starts_at <= now),
                and_(Event.status == S.ACTIVE, Event.ends_at <= now),
            ),
        )
        .order_by(Event.starts_at)
        .limit(get_settings().job_batch_size)
        .with_for_update(of=Event, skip_locked=True)
    )
    started = completed = 0
    for ev in db.scalars(stmt).all():
        before = ev.status
        # An event whose whole period passed between runs goes straight to COMPLETED.
        ev.status = S.COMPLETED if ev.ends_at <= now else S.ACTIVE
        if ev.status == S.COMPLETED:
            completed += 1
        else:
            started += 1
        audit.record(
            db,
            action="event.auto_" + ("complete" if ev.status == S.COMPLETED else "start"),
            entity_type="event",
            entity_id=ev.id,
            organization_id=ev.organization_id,
            actor_user_id=None,
            correlation_id=ctx.correlation_id,
            data={"from": before, "to": ev.status},
        )
        outbox.emit(
            db,
            organization_id=ev.organization_id,
            event_type=OUTBOX_COMPLETED if ev.status == S.COMPLETED else OUTBOX_STARTED,
            payload={"event_id": str(ev.id), "from": before, "to": ev.status},
            correlation_id=ctx.correlation_id,
        )
    db.flush()
    return {"started": started, "completed": completed}


def reminders(db: Session, ctx: JobContext) -> dict:
    now = ctx.now
    hours = func.coalesce(cast(_setting("reminder_hours_before"), Integer), 24)
    already = (
        select(literal(1))
        .where(EventReminder.event_id == Event.id, EventReminder.kind == REMINDER_KIND)
        .exists()
    )
    stmt = (
        _cfg_join(select(Event))
        .where(
            _enabled(),
            hours > 0,
            Event.status == S.SCHEDULED,
            Event.starts_at > now,
            Event.starts_at <= now + func.make_interval(0, 0, 0, 0, hours),
            ~already,
        )
        .order_by(Event.starts_at)
        .limit(get_settings().job_batch_size)
    )
    sent = 0
    for ev in db.scalars(stmt).all():
        inserted = db.scalar(
            insert(EventReminder)
            .values(organization_id=ev.organization_id, event_id=ev.id, kind=REMINDER_KIND)
            .on_conflict_do_nothing(constraint="uq_event_reminders_event_kind")
            .returning(EventReminder.id)
        )
        if inserted is None:  # another run got there first
            continue
        outbox.emit(
            db,
            organization_id=ev.organization_id,
            event_type=OUTBOX_REMINDER,
            payload={"event_id": str(ev.id), "kind": REMINDER_KIND},
            correlation_id=ctx.correlation_id,
        )
        sent += 1
    return {"sent": sent}


def series_horizon(db: Session, ctx: JobContext) -> dict:
    """Keep every active series materialized up to its rolling horizon."""
    from app.modules.events import series as series_mod
    from app.modules.events.models import EventSeries

    threshold = ctx.now + series_mod.HORIZON - timedelta(days=7)
    rows = db.scalars(
        select(EventSeries)
        .outerjoin(
            ModuleConfiguration,
            and_(
                ModuleConfiguration.organization_id == EventSeries.organization_id,
                ModuleConfiguration.module_id == "events",
            ),
        )
        .where(
            _enabled(),
            EventSeries.status == "ACTIVE",
            or_(EventSeries.generated_until.is_(None), EventSeries.generated_until < threshold),
        )
        .order_by(EventSeries.generated_until.nulls_first(), EventSeries.id)
        .limit(get_settings().job_batch_size)
        .with_for_update(of=EventSeries, skip_locked=True)
    ).all()
    active_rows = [s for s in rows if modules.is_enabled(db, s.organization_id, "events")]
    created = sum(
        len(
            series_mod.materialize(
                db, s, now=ctx.now, actor_user_id=None, correlation_id=ctx.correlation_id
            )
        )
        for s in active_rows
    )
    return {"series": len(active_rows), "occurrences_created": created}


def register() -> None:
    register_job(Job("events.series_horizon", timedelta(hours=1), series_horizon))
    register_job(Job("events.lifecycle", timedelta(minutes=1), lifecycle))
    # Every minute: an event published shortly before its start still gets a reminder.
    register_job(Job("events.reminders", timedelta(minutes=1), reminders))
