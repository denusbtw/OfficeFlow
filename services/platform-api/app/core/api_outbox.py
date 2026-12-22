"""Tenant-scoped operational view of outbox deliveries: status visibility and replay."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select, update

from app.core import audit
from app.core.context import DbSession, Tenant
from app.core.errors import Conflict, NotFound
from app.core.outbox import OutboxDelivery, OutboxEvent
from app.core.permissions import Perm
from app.core.schemas import Page, PageParams, Strict, page_params

router = APIRouter(prefix="/outbox", tags=["operations"])


class DeliveryOut(BaseModel):
    id: uuid.UUID
    event_id: uuid.UUID
    event_type: str
    payload_version: int
    payload: dict
    correlation_id: str | None
    consumer: str
    status: str
    attempts: int
    next_attempt_at: datetime
    last_error: str | None
    delivered_at: datetime | None
    created_at: datetime


class ReplayDeadIn(Strict):
    event_type: str | None = None


def _out(d: OutboxDelivery, e: OutboxEvent) -> DeliveryOut:
    return DeliveryOut(
        id=d.id,
        event_id=e.id,
        event_type=e.event_type,
        payload_version=e.payload_version,
        payload=e.payload,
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
    status: Annotated[str | None, Query(pattern="^(PENDING|DELIVERED|DEAD|DISCARDED)$")] = None,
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
        items=[_out(d, e) for d, e in rows],
        total=int(total or 0),
        limit=paging.limit,
        offset=paging.offset,
    )


@router.post("/deliveries/replay-dead")
def replay_dead(ctx: Tenant, db: DbSession, body: ReplayDeadIn | None = None) -> dict[str, int]:
    """Bulk re-queue all DEAD deliveries for the current organization."""
    ctx.require(Perm.OUTBOX_OPERATE)
    now = datetime.now(UTC)
    stmt = select(OutboxDelivery.id).where(
        OutboxDelivery.organization_id == ctx.org_id,
        OutboxDelivery.status == "DEAD",
    )
    if body and body.event_type:
        stmt = stmt.join(OutboxEvent, OutboxEvent.id == OutboxDelivery.event_id).where(
            OutboxEvent.event_type == body.event_type
        )
    ids = list(db.scalars(stmt))
    if ids:
        db.execute(
            update(OutboxDelivery)
            .where(OutboxDelivery.id.in_(ids))
            .values(status="PENDING", attempts=0, next_attempt_at=now)
        )
    audit.record(
        db,
        action="outbox.bulk_replayed",
        entity_type="outbox_delivery",
        entity_id=None,
        organization_id=ctx.org_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
        data={"count": len(ids), "event_type": body.event_type if body else None},
    )
    db.commit()
    return {"replayed": len(ids)}


@router.post("/deliveries/{delivery_id}/replay", response_model=DeliveryOut)
def replay(delivery_id: uuid.UUID, ctx: Tenant, db: DbSession):
    """Re-queue a delivery. Consumers are idempotent, so replaying a DELIVERED
    one is safe as well as reviving a DEAD one. Already-PENDING deliveries are refused."""
    ctx.require(Perm.OUTBOX_OPERATE)
    d = db.scalar(
        select(OutboxDelivery)
        .where(OutboxDelivery.id == delivery_id, OutboxDelivery.organization_id == ctx.org_id)
        .with_for_update()
    )
    if d is None:
        raise NotFound("Delivery not found")
    if d.status == "PENDING":
        raise Conflict("Delivery is already queued", code="delivery_pending")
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
    ev = db.get(OutboxEvent, d.event_id)
    if ev is None:
        raise NotFound("Outbox event not found")
    return _out(d, ev)


@router.post("/deliveries/{delivery_id}/discard", response_model=DeliveryOut)
def discard(delivery_id: uuid.UUID, ctx: Tenant, db: DbSession):
    """Acknowledge and discard a DEAD delivery from the dead-letter queue."""
    ctx.require(Perm.OUTBOX_OPERATE)
    d = db.scalar(
        select(OutboxDelivery)
        .where(OutboxDelivery.id == delivery_id, OutboxDelivery.organization_id == ctx.org_id)
        .with_for_update()
    )
    if d is None:
        raise NotFound("Delivery not found")
    if d.status != "DEAD":
        raise Conflict("Only DEAD deliveries can be discarded", code="delivery_not_dead")
    d.status = "DISCARDED"
    audit.record(
        db,
        action="outbox.discarded",
        entity_type="outbox_delivery",
        entity_id=d.id,
        organization_id=ctx.org_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
    )
    db.commit()
    ev = db.get(OutboxEvent, d.event_id)
    if ev is None:
        raise NotFound("Outbox event not found")
    return _out(d, ev)
