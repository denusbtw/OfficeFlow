"""Food background job (ADR-0009): close OPEN sessions whose deadline passed.

Before this job a session past its deadline stayed OPEN (orders were already
refused by `_require_open`) until the organizer closed it by hand.
"""

from datetime import UTC, timedelta

from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import Session

from app.core import audit, modules, outbox
from app.core.config import get_settings
from app.core.models import ModuleConfiguration
from app.core.scheduler import Job, JobContext, register_job
from app.modules.food import service
from app.modules.food.models import FoodSession

EMPTY_REASON = "no orders at deadline"


def autoclose(db: Session, ctx: JobContext) -> dict:
    # Left out here, not below: skipped rows would fill the batch on every run.
    switched_off = select(ModuleConfiguration.organization_id).where(
        ModuleConfiguration.module_id == service.MODULE_ID, ModuleConfiguration.enabled.is_(False)
    )
    due = db.execute(
        select(FoodSession.id, FoodSession.organization_id)
        .where(
            FoodSession.status == "OPEN",
            FoodSession.deadline_at <= ctx.now,
            FoodSession.organization_id.not_in(switched_off),
        )
        .order_by(FoodSession.deadline_at)
        .limit(get_settings().job_batch_size)
    ).all()
    locked = cancelled = 0
    for session_id, org_id in due:
        service.hold_organization(db, org_id)
        s = db.scalar(
            select(FoodSession)
            .where(FoodSession.id == session_id, FoodSession.status == "OPEN")
            .where(FoodSession.deadline_at <= ctx.now)
            .with_for_update(skip_locked=True)
        )
        if s is None or not modules.is_enabled(db, org_id, "food"):
            continue
        if not service.compute(db, s).user_items:
            service._cancel(
                db, s, EMPTY_REASON, actor_user_id=None, correlation_id=ctx.correlation_id
            )
            db.flush()
            audit.record(
                db,
                action="food.session_cancelled",
                entity_type="food_session",
                entity_id=s.id,
                organization_id=s.organization_id,
                actor_user_id=None,
                correlation_id=ctx.correlation_id,
                data={"reason": EMPTY_REASON},
            )
            cancelled += 1
        else:
            service.lock_session(db, s, actor_user_id=None, correlation_id=ctx.correlation_id)
            locked += 1
    return {"locked": locked, "cancelled": cancelled}


REMINDER_WINDOW = timedelta(minutes=30)


def deadline_reminders(db: Session, ctx: JobContext) -> dict:
    """Emit once per session and exact deadline within the 30 minute reminder window.

    The scheduler serializes this job. Its receipt is the outbox event, committed together with
    the job result; even the minimum outbox retention (one day) exceeds the entire window.
    Exclude already-reminded sessions before LIMIT so one full batch cannot starve later ones.
    """
    excluded = select(ModuleConfiguration.organization_id).where(
        ModuleConfiguration.module_id == service.MODULE_ID, ModuleConfiguration.enabled.is_(False)
    )
    e = outbox.OutboxEvent
    seen = (
        select(e.id)
        .where(
            e.organization_id == FoodSession.organization_id,
            e.event_type == service.EV_DEADLINE,
            e.payload["session_id"].astext == cast(FoodSession.id, String),
            e.payload["deadline"].astext
            == func.to_char(
                func.timezone("UTC", FoodSession.deadline_at), 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'
            ),
        )
        .exists()
    )
    due = select(FoodSession).where(
        FoodSession.status == "OPEN",
        FoodSession.audience == "ORGANIZATION",
        FoodSession.event_id.is_(None),
        FoodSession.deadline_at > ctx.now,
        FoodSession.deadline_at <= ctx.now + REMINDER_WINDOW,
        FoodSession.organization_id.not_in(excluded),
        ~seen,
    )
    pairs = db.execute(
        due.with_only_columns(FoodSession.id, FoodSession.organization_id)
        .order_by(FoodSession.deadline_at, FoodSession.id)
        .limit(get_settings().job_batch_size)
    ).all()
    emitted = 0
    for sid, org in pairs:
        service.hold_organization(db, org)
        s = db.scalar(
            due.where(FoodSession.id == sid, FoodSession.organization_id == org).with_for_update(
                skip_locked=True
            )
        )
        if s is None or not modules.is_enabled(db, org, "food"):
            continue
        outbox.emit(
            db,
            organization_id=org,
            event_type=service.EV_DEADLINE,
            correlation_id=ctx.correlation_id,
            payload={
                "session_id": str(s.id),
                "deadline": s.deadline_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            },
        )
        emitted += 1
    return {"emitted": emitted}


def register() -> None:
    register_job(Job("food.deadline_reminders", timedelta(minutes=1), deadline_reminders))
    register_job(Job("food.autoclose", timedelta(minutes=1), autoclose))
