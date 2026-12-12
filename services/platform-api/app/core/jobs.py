"""Platform-level background jobs (ADR-0009)."""

from datetime import timedelta

from sqlalchemy import delete, literal, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.outbox import OutboxDelivery, OutboxEvent
from app.core.scheduler import Job, JobContext, register_job


def outbox_retention(db: Session, ctx: JobContext) -> dict:
    """Delete outbox events older than the retention window whose every delivery
    was DELIVERED (or that had no consumer). PENDING and DEAD stay: they are the
    operator's work queue and the replay source. Notifications keep their rows
    (source_delivery_id is set to NULL by the FK)."""
    settings = get_settings()
    cutoff = ctx.now - timedelta(days=settings.outbox_retention_days)
    open_delivery = select(literal(1)).where(OutboxDelivery.event_id == OutboxEvent.id,
                                             OutboxDelivery.status != "DELIVERED").exists()
    ids = select(OutboxEvent.id).where(OutboxEvent.created_at < cutoff, ~open_delivery) \
        .order_by(OutboxEvent.created_at).limit(settings.job_batch_size)
    deleted = db.execute(delete(OutboxEvent).where(OutboxEvent.id.in_(ids.scalar_subquery()))
                         ).rowcount
    return {"deleted_events": deleted, "cutoff": cutoff.isoformat()}


def register() -> None:
    register_job(Job("outbox.retention", timedelta(hours=1), outbox_retention))
