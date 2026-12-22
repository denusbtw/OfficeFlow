"""Food background job (ADR-0009): close OPEN sessions whose deadline passed.

Before this job a session past its deadline stayed OPEN (orders were already
refused by `_require_open`) until the organizer closed it by hand.
"""

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit, modules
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


def register() -> None:
    register_job(Job("food.autoclose", timedelta(minutes=1), autoclose))
