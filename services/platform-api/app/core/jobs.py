"""Platform-level background jobs (ADR-0009)."""

from datetime import timedelta
from typing import Any

from sqlalchemy import delete, literal, or_, select, tuple_
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.models import IdempotencyRecord, PasswordResetToken, UserSession
from app.core.outbox import OutboxDelivery, OutboxEvent
from app.core.scheduler import Job, JobContext, register_job


def _rc(res: Any) -> int:
    return int(getattr(res, "rowcount", 0) or 0)


def outbox_retention(db: Session, ctx: JobContext) -> dict:
    """Delete outbox events older than the retention window whose every delivery
    was DELIVERED or DISCARDED (or that had no consumer). PENDING and DEAD stay: they are
    the operator's work queue and the replay source. Notifications keep their rows
    (source_delivery_id is set to NULL by the FK)."""
    settings = get_settings()
    cutoff = ctx.now - timedelta(days=settings.outbox_retention_days)
    open_delivery = (
        select(literal(1))
        .where(
            OutboxDelivery.event_id == OutboxEvent.id,
            OutboxDelivery.status.in_(("PENDING", "DEAD")),
        )
        .exists()
    )
    ids = (
        select(OutboxEvent.id)
        .where(OutboxEvent.created_at < cutoff, ~open_delivery)
        .order_by(OutboxEvent.created_at)
        .limit(settings.job_batch_size)
    )
    deleted = _rc(db.execute(delete(OutboxEvent).where(OutboxEvent.id.in_(ids.scalar_subquery()))))
    return {"deleted_events": deleted, "cutoff": cutoff.isoformat()}


def cleanup(db: Session, ctx: JobContext) -> dict:
    """Expired or revoked login sessions (after a grace period, for forensics),
    idempotency records past their TTL, finished webhook deliveries past the
    outbox retention window. Bounded by `job_batch_size` per table."""
    from app.core.webhooks import WebhookDelivery

    s = get_settings()
    n = s.job_batch_size
    session_cutoff = ctx.now - timedelta(days=s.session_retention_days)
    sids = (
        select(UserSession.id)
        .where(
            or_(UserSession.expires_at < session_cutoff, UserSession.revoked_at < session_cutoff)
        )
        .limit(n)
    )
    sessions = _rc(
        db.execute(delete(UserSession).where(UserSession.id.in_(sids.scalar_subquery())))
    )
    db.execute(delete(PasswordResetToken).where(PasswordResetToken.expires_at < ctx.now))
    idem_cutoff = ctx.now - timedelta(hours=s.idempotency_ttl_hours)
    pk = (
        IdempotencyRecord.organization_id,
        IdempotencyRecord.user_id,
        IdempotencyRecord.scope,
        IdempotencyRecord.key,
    )
    old = select(*pk).where(IdempotencyRecord.created_at < idem_cutoff).limit(n)
    idem = _rc(db.execute(delete(IdempotencyRecord).where(tuple_(*pk).in_(old))))
    hook_cutoff = ctx.now - timedelta(days=s.outbox_retention_days)
    wids = (
        select(WebhookDelivery.id)
        .where(WebhookDelivery.status != "PENDING", WebhookDelivery.created_at < hook_cutoff)
        .limit(n)
    )
    hooks = _rc(
        db.execute(delete(WebhookDelivery).where(WebhookDelivery.id.in_(wids.scalar_subquery())))
    )
    from app.core.api_tokens import ApiTokenUsage

    usage = _rc(
        db.execute(
            delete(ApiTokenUsage).where(ApiTokenUsage.window_start < ctx.now - timedelta(hours=1))
        )
    )
    from sqlalchemy import update

    from app.core import mailer, telegram
    from app.core.models import Invitation

    expired_invites = _rc(
        db.execute(
            update(Invitation)
            .where(Invitation.status == "PENDING", Invitation.expires_at <= ctx.now)
            .values(status="EXPIRED")
        )
    )

    return {
        "sessions": sessions,
        "idempotency_records": idem,
        "webhook_deliveries": hooks,
        "token_usage_windows": usage,
        "expired_invitations": expired_invites,
        **telegram.cleanup(db, ctx.now),
        **mailer.cleanup(db, ctx.now),
    }


def reencrypt_secrets(db: Session, ctx: JobContext) -> dict:
    """Move stored secrets to the active key (legacy plaintext or an older kid)
    across core tables and all registered module re-encryptors."""
    from app.core import crypto, mailer, modules, webhooks

    kid = crypto.active_kid()
    if kid is None:
        return {"skipped": "no keyring"}
    batch = get_settings().job_batch_size
    current = f"{crypto.PREFIX}{kid}:%"
    rows = db.scalars(
        select(webhooks.WebhookSubscription)
        .where(
            or_(
                ~webhooks.WebhookSubscription.secret.like(current),
                webhooks.WebhookSubscription.previous_secret.is_not(None)
                & ~webhooks.WebhookSubscription.previous_secret.like(current),
            )
        )
        .limit(batch)
        .with_for_update(skip_locked=True)
    ).all()
    changed = sum(webhooks.reencrypt(s) for s in rows)
    result: dict[str, object] = {
        "webhook_subscriptions": changed,
        "active_kid": kid,
    }
    emails_changed = mailer.reencrypt_pending(db, batch)
    if emails_changed:
        result["email_messages"] = emails_changed
    for name, fn in modules.secret_reencryptors():
        out = fn(db, batch)
        if isinstance(out, dict):
            result.update({k: v for k, v in out.items() if v})
        elif out:
            result[name] = out
    return result


def register() -> None:
    register_job(Job("secrets.reencrypt", timedelta(minutes=10), reencrypt_secrets))
    register_job(Job("outbox.retention", timedelta(hours=1), outbox_retention))
    register_job(Job("core.cleanup", timedelta(hours=1), cleanup))
