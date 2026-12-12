"""Tenant-scoped operational view of outbox deliveries: status visibility and replay."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from app.core import audit
from app.core.context import DbSession, Tenant
from app.core.errors import NotFound
from app.core.outbox import OutboxDelivery, OutboxEvent
from app.core.permissions import Perm
from app.core.schemas import Page, PageParams, page_params

router = APIRouter(prefix="/outbox", tags=["operations"])


class DeliveryOut(BaseModel):
    id: uuid.UUID
    event_id: uuid.UUID
    event_type: str
    payload_version: int
    correlation_id: str | None
    consumer: str
    status: str
    attempts: int
    next_attempt_at: datetime
    last_error: str | None
    delivered_at: datetime | None
    created_at: datetime


def _out(d: OutboxDelivery, e: OutboxEvent) -> DeliveryOut:
    return DeliveryOut(
        id=d.id,
        event_id=e.id,
        event_type=e.event_type,
        payload_version=e.payload_version,
        correlation_id=e.correlation_id,
        consumer=d.consumer,
        status=d.status,
        attempts=d.attempts,
        next_attempt_at=d.next_attempt_at,
        last_error=d.last_error,
        delivered_at=d.delivered_at,
        created_at=d.created_at,
    )


@router.get("/deliveries", response_model=Page[DeliveryOut])
def list_deliveries(
    ctx: Tenant,
    db: DbSession,
    paging: Annotated[PageParams, Depends(page_params)],
    status: Annotated[str | None, Query(pattern="^(PENDING|DELIVERED|DEAD)$")] = None,
    event_type: Annotated[str | None, Query(max_length=100)] = None,
):
    ctx.require(Perm.OUTBOX_OPERATE)
    stmt = (
        select(OutboxDelivery, OutboxEvent)
        .join(OutboxEvent, OutboxEvent.id == OutboxDelivery.event_id)
        .where(OutboxDelivery.organization_id == ctx.org_id)
    )
    if status:
        stmt = stmt.where(OutboxDelivery.status == status)
    if event_type:
        stmt = stmt.where(OutboxEvent.event_type == event_type)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.execute(
        stmt.order_by(OutboxDelivery.created_at.desc(), OutboxDelivery.id)
        .limit(paging.limit)
        .offset(paging.offset)
    ).all()
    return Page(
        items=[_out(d, e) for d, e in rows], total=total, limit=paging.limit, offset=paging.offset
    )


@router.post("/deliveries/{delivery_id}/replay", response_model=DeliveryOut)
def replay(delivery_id: uuid.UUID, ctx: Tenant, db: DbSession):
    """Re-queue a delivery. Consumers are idempotent, so replaying a DELIVERED
    one is safe as well as reviving a DEAD one."""
    ctx.require(Perm.OUTBOX_OPERATE)
    d = db.scalar(
        select(OutboxDelivery)
        .where(OutboxDelivery.id == delivery_id, OutboxDelivery.organization_id == ctx.org_id)
        .with_for_update()
    )
    if d is None:
        raise NotFound("Delivery not found")
    before = d.status
    d.status, d.attempts, d.next_attempt_at = "PENDING", 0, datetime.now(UTC)
    audit.record(
        db,
        action="outbox.replayed",
        entity_type="outbox_delivery",
        entity_id=d.id,
        organization_id=ctx.org_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
        data={"from": before},
    )
    db.commit()
    return _out(d, db.get(OutboxEvent, d.event_id))
