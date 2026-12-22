"""Webhook subscription management for organization admins (ADR-0010)."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from app.core import audit, crypto, webhooks
from app.core.context import DbSession, Tenant
from app.core.errors import Conflict, NotFound, UnprocessableEntity
from app.core.idempotency import run_idempotent
from app.core.permissions import Perm
from app.core.schemas import Page, PageParams, Strict, page_params
from app.core.webhooks import WebhookDelivery, WebhookSubscription

router = APIRouter(prefix="/webhooks", tags=["integrations"])

EventTypes = Annotated[list[str], Field(min_length=1, max_length=50)]


def _check_types(v: list[str] | None) -> list[str] | None:
    if v is None:
        return v
    unknown = sorted(set(v) - set(webhooks.event_catalog()))
    if unknown:
        raise ValueError(f"Unknown event types: {', '.join(unknown)}")
    return sorted(set(v))


class SubscriptionCreate(Strict):
    url: str = Field(min_length=8, max_length=2000)
    event_types: EventTypes
    description: str = Field("", max_length=500)

    _types = field_validator("event_types")(_check_types)


class SubscriptionUpdate(Strict):
    url: str | None = Field(None, min_length=8, max_length=2000)
    event_types: EventTypes | None = None
    description: str | None = Field(None, max_length=500)
    active: bool | None = None

    _types = field_validator("event_types")(_check_types)


class SubscriptionOut(BaseModel):
    id: uuid.UUID
    url: str
    description: str
    event_types: list[str]
    active: bool
    secret_hint: str  # last 4 characters only
    created_at: datetime
    updated_at: datetime


class SubscriptionWithSecret(SubscriptionOut):
    secret: str  # shown once, on create and on rotation


class DeliveryOut(BaseModel):
    id: uuid.UUID
    message_id: uuid.UUID
    event_type: str
    status: str
    attempts: int
    next_attempt_at: datetime
    last_status_code: int | None
    last_error: str | None
    last_duration_ms: int | None
    delivered_at: datetime | None
    created_at: datetime


def _out(s: WebhookSubscription, cls=SubscriptionOut, **extra):
    return cls(
        id=s.id,
        url=s.url,
        description=s.description,
        event_types=s.event_types,
        active=s.active,
        secret_hint=webhooks.plain_secret(s)[-4:],
        created_at=s.created_at,
        updated_at=s.updated_at,
        **extra,
    )


def _dout(d: WebhookDelivery) -> DeliveryOut:
    return DeliveryOut.model_validate(d, from_attributes=True)


def _get(db, ctx, sub_id, *, lock=False) -> WebhookSubscription:
    stmt = select(WebhookSubscription).where(
        WebhookSubscription.organization_id == ctx.org_id, WebhookSubscription.id == sub_id
    )
    s = db.scalar(stmt.with_for_update() if lock else stmt)
    if s is None:
        raise NotFound("Webhook not found")
    return s


def _audit(db, ctx, action, entity_id, data=None):
    audit.record(
        db,
        action=action,
        entity_type="webhook_subscription",
        entity_id=entity_id,
        organization_id=ctx.org_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
        data=data,
    )


@router.get("/event-types", response_model=list[str])
def event_types(ctx: Tenant):
    ctx.require(Perm.WEBHOOKS_MANAGE)
    return webhooks.event_catalog()


@router.get("", response_model=list[SubscriptionOut])
def list_subscriptions(ctx: Tenant, db: DbSession):
    ctx.require(Perm.WEBHOOKS_MANAGE)
    rows = db.scalars(
        select(WebhookSubscription)
        .where(WebhookSubscription.organization_id == ctx.org_id)
        .order_by(WebhookSubscription.created_at)
    )
    return [_out(s) for s in rows]


@router.post("", response_model=SubscriptionWithSecret, status_code=201)
def create_subscription(body: SubscriptionCreate, ctx: Tenant, db: DbSession):
    ctx.require(Perm.WEBHOOKS_MANAGE)
    webhooks.check_url(body.url)
    # Serialize creates per organization so the limit cannot be raced past.
    db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"webhooks:{ctx.org_id}", 0)))
    )
    count = db.scalar(
        select(func.count())
        .select_from(WebhookSubscription)
        .where(WebhookSubscription.organization_id == ctx.org_id)
    )
    if (count or 0) >= webhooks.MAX_SUBSCRIPTIONS_PER_ORG:
        raise Conflict(
            "Webhook limit reached",
            code="webhook_limit",
            details={"limit": webhooks.MAX_SUBSCRIPTIONS_PER_ORG},
        )
    s = WebhookSubscription(
        id=uuid.uuid4(),
        organization_id=ctx.org_id,
        url=body.url,
        description=body.description,
        event_types=body.event_types,
        active=True,
        created_by_user_id=ctx.user_id,
        updated_at=datetime.now(UTC),
    )
    plain = webhooks.new_secret()
    webhooks.set_secret(s, plain)
    db.add(s)
    db.flush()
    _audit(db, ctx, "webhook.created", s.id, {"url": s.url, "event_types": s.event_types})
    db.commit()
    return _out(s, SubscriptionWithSecret, secret=plain)


@router.get("/{sub_id}", response_model=SubscriptionOut)
def get_subscription(sub_id: uuid.UUID, ctx: Tenant, db: DbSession):
    ctx.require(Perm.WEBHOOKS_MANAGE)
    return _out(_get(db, ctx, sub_id))


@router.patch("/{sub_id}", response_model=SubscriptionOut)
def update_subscription(sub_id: uuid.UUID, body: SubscriptionUpdate, ctx: Tenant, db: DbSession):
    ctx.require(Perm.WEBHOOKS_MANAGE)
    s = _get(db, ctx, sub_id, lock=True)
    changes = body.model_dump(exclude_unset=True)
    if "url" in changes:
        if changes["url"] is None:
            raise UnprocessableEntity("url cannot be null", code="validation_error")
        webhooks.check_url(changes["url"])
    for k, v in changes.items():
        if v is not None:
            setattr(s, k, v)
    s.updated_at = datetime.now(UTC)
    _audit(db, ctx, "webhook.updated", s.id, changes)
    db.commit()
    return _out(s)


@router.delete("/{sub_id}", status_code=204)
def delete_subscription(sub_id: uuid.UUID, ctx: Tenant, db: DbSession):
    ctx.require(Perm.WEBHOOKS_MANAGE)
    s = _get(db, ctx, sub_id, lock=True)
    db.delete(s)
    _audit(db, ctx, "webhook.deleted", sub_id, {"url": s.url})
    db.commit()
    return Response(status_code=204)


@router.post("/{sub_id}/rotate-secret", response_model=SubscriptionWithSecret)
def rotate_secret(
    sub_id: uuid.UUID,
    ctx: Tenant,
    db: DbSession,
    idempotency_key: Annotated[str | None, Header()] = None,
):
    """New secret now; the old one keeps signing for 24 h alongside it."""
    ctx.require(Perm.WEBHOOKS_MANAGE)

    def _do():
        s = _get(db, ctx, sub_id, lock=True)
        now = datetime.now(UTC)
        old = webhooks.plain_secret(s)
        s.previous_secret = crypto.encrypt(old, webhooks._aad(s, "previous_secret"))
        s.previous_secret_expires_at = now + webhooks.PREVIOUS_SECRET_GRACE
        plain = webhooks.new_secret()
        webhooks.set_secret(s, plain)
        s.updated_at = now
        _audit(db, ctx, "webhook.secret_rotated", s.id)
        return _out(s, SubscriptionWithSecret, secret=plain)

    code, payload, replayed = run_idempotent(
        db,
        ctx,
        f"webhooks.rotate.{sub_id}",
        idempotency_key,
        {"sub_id": str(sub_id)},
        _do,
        status_code=200,
    )
    headers = {"Idempotent-Replayed": "true"} if replayed else None
    return JSONResponse(payload, status_code=code, headers=headers)


@router.post("/{sub_id}/ping", response_model=DeliveryOut, status_code=202)
def ping(sub_id: uuid.UUID, ctx: Tenant, db: DbSession):
    """Queue a `webhook.ping` message; the result appears in the delivery log."""
    ctx.require(Perm.WEBHOOKS_MANAGE)
    s = _get(db, ctx, sub_id)
    if not s.active:
        raise Conflict("Webhook is inactive", code="webhook_inactive")
    d = webhooks.enqueue_ping(db, s)
    db.commit()
    return _dout(d)


@router.get("/{sub_id}/deliveries", response_model=Page[DeliveryOut])
def list_deliveries(
    sub_id: uuid.UUID,
    ctx: Tenant,
    db: DbSession,
    paging: Annotated[PageParams, Depends(page_params)],
    status: Annotated[str | None, Query(pattern="^(PENDING|DELIVERED|DEAD)$")] = None,
):
    ctx.require(Perm.WEBHOOKS_MANAGE)
    _get(db, ctx, sub_id)
    stmt = select(WebhookDelivery).where(
        WebhookDelivery.organization_id == ctx.org_id, WebhookDelivery.subscription_id == sub_id
    )
    if status:
        stmt = stmt.where(WebhookDelivery.status == status)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(
        stmt.order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id)
        .limit(paging.limit)
        .offset(paging.offset)
    )
    return Page(
        items=[_dout(d) for d in rows],
        total=int(total or 0),
        limit=paging.limit,
        offset=paging.offset,
    )


@router.post("/{sub_id}/deliveries/{delivery_id}/redeliver", response_model=DeliveryOut)
def redeliver(sub_id: uuid.UUID, delivery_id: uuid.UUID, ctx: Tenant, db: DbSession):
    """Send the same message again (same webhook-id, so receivers can de-duplicate)."""
    ctx.require(Perm.WEBHOOKS_MANAGE)
    s = _get(db, ctx, sub_id)
    if not s.active:
        raise Conflict("Webhook is inactive", code="webhook_inactive")
    d = db.scalar(
        select(WebhookDelivery)
        .where(
            WebhookDelivery.organization_id == ctx.org_id,
            WebhookDelivery.subscription_id == sub_id,
            WebhookDelivery.id == delivery_id,
        )
        .with_for_update()
    )
    if d is None:
        raise NotFound("Delivery not found")
    if d.status == "PENDING":
        raise Conflict("Delivery is already queued", code="delivery_pending")
    before = d.status
    d.status, d.attempts, d.next_attempt_at = "PENDING", 0, datetime.now(UTC)
    _audit(db, ctx, "webhook.redelivered", s.id, {"delivery_id": str(d.id), "from": before})
    db.commit()
    return _dout(d)
