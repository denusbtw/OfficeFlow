import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import TenantContext
from app.core.models import AuditEvent


def record(
    db: Session,
    *,
    action: str,
    entity_type: str,
    entity_id: uuid.UUID | str | None,
    organization_id: uuid.UUID | None,
    actor_user_id: uuid.UUID | None,
    correlation_id: str | None = None,
    data: dict[str, Any] | None = None,
) -> None:
    """Append an audit record in the caller's transaction (committed with the change)."""
    db.add(
        AuditEvent(
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id is not None else None,
            data=data or {},
            correlation_id=correlation_id,
        )
    )


def record_by(
    db: Session,
    ctx: TenantContext,
    action: str,
    entity_type: str,
    entity_id: uuid.UUID | str | None,
    data: dict[str, Any] | None = None,
) -> None:
    """`record` for something the current user did in their organization."""
    record(
        db,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        organization_id=ctx.org_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
        data=data,
    )
