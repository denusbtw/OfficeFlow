"""In-app notifications: the first real outbox consumer.

Modules register a builder per business event type; the builder turns the
outbox payload into (user_id, title, body, data) tuples. The consumer drops
recipients that are not ACTIVE members of the event's organization (no
cross-tenant delivery) and inserts with ON CONFLICT DO NOTHING on
(source_delivery_id, user_id), so redelivery and replay never duplicate.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core import outbox
from app.core.context import DbSession, Tenant
from app.core.db import Base, created_at_col, uuid_pk
from app.core.errors import NotFound
from app.core.l10n import T, render, resolve
from app.core.models import Membership, Organization, User
from app.core.schemas import Page, PageParams, page_params

CONSUMER = "notifications.in_app"


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        Index("uq_notifications_delivery_user", "source_delivery_id", "user_id", unique=True),
        Index("ix_notifications_user", "organization_id", "user_id", "created_at"),
        {"schema": "core"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(100), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    source_delivery_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("integration.outbox_deliveries.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = created_at_col()
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@dataclass
class Message:
    user_id: uuid.UUID
    title: str | T
    body: str | T = ""
    data: dict[str, Any] | None = None
    locale: str = ""  # filled in by `build`


@dataclass
class RenderedMessage(Message):
    title: str
    body: str = ""


Builder = Callable[[Session, outbox.OutboxEvent], list[Message]]
_builders: dict[str, Builder] = {}


def build(db: Session, event: outbox.OutboxEvent) -> list[RenderedMessage]:
    """What every channel (in-app, e-mail, Telegram) delivers for an event, each
    message rendered in its recipient's language."""
    builder = _builders.get(event.event_type)
    messages = builder(db, event) if builder is not None else []
    if not messages:
        return []
    org = db.scalar(select(Organization.locale).where(Organization.id == event.organization_id))
    own = dict(
        db.execute(
            select(User.id, User.locale).where(User.id.in_({m.user_id for m in messages}))
        ).all()
    )
    out: list[RenderedMessage] = []
    for m in messages:
        locale = resolve(own.get(m.user_id), org)
        out.append(
            RenderedMessage(
                user_id=m.user_id,
                title=render(m.title, locale),
                body=render(m.body, locale),
                data=m.data,
                locale=locale,
            )
        )
    return out


def _consume(db: Session, event: outbox.OutboxEvent, delivery: outbox.OutboxDelivery) -> None:
    messages = build(db, event)
    if not messages:
        return
    allowed = set(
        db.scalars(
            select(Membership.user_id).where(
                Membership.organization_id == event.organization_id,
                Membership.status == "ACTIVE",
                Membership.user_id.in_({m.user_id for m in messages}),
            )
        )
    )
    rows = [
        {
            "id": uuid.uuid4(),
            "organization_id": event.organization_id,
            "user_id": m.user_id,
            "kind": event.event_type,
            "title": m.title[:300],
            "body": m.body,
            "data": m.data or {},
            "source_delivery_id": delivery.id,
        }
        for m in messages
        if m.user_id in allowed
    ]
    if rows:
        db.execute(
            insert(Notification)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["source_delivery_id", "user_id"])
        )


outbox.register_consumer(outbox.Consumer(name=CONSUMER, handler=_consume))


def register_builder(event_type: str, builder: Builder) -> None:
    from app.core import telegram

    _builders[event_type] = builder
    outbox.subscribe(CONSUMER, event_type)
    telegram.subscribe_direct(event_type)  # same recipients, Telegram DM (ADR-0015)
    from app.core import mailer

    mailer.subscribe(event_type)  # and e-mail (ADR-0016)


# ------------------------------------------------------------------ API


class NotificationOut(BaseModel):
    model_config = {"from_attributes": True}
    id: uuid.UUID
    kind: str
    title: str
    body: str
    data: dict
    created_at: datetime
    read_at: datetime | None


router = APIRouter(tags=["notifications"])


@router.get("/notifications", response_model=Page[NotificationOut])
def list_notifications(
    ctx: Tenant,
    db: DbSession,
    paging: Annotated[PageParams, Depends(page_params)],
    unread_only: bool = False,
):
    stmt = select(Notification).where(
        Notification.organization_id == ctx.org_id, Notification.user_id == ctx.user_id
    )
    if unread_only:
        stmt = stmt.where(Notification.read_at.is_(None))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    items = db.scalars(
        stmt.order_by(Notification.created_at.desc(), Notification.id)
        .limit(paging.limit)
        .offset(paging.offset)
    ).all()
    return Page(items=list(items), total=int(total or 0), limit=paging.limit, offset=paging.offset)


@router.post("/notifications/{notification_id}/read", response_model=NotificationOut)
def mark_read(notification_id: uuid.UUID, ctx: Tenant, db: DbSession):
    n = db.scalar(
        select(Notification).where(
            Notification.id == notification_id,
            Notification.organization_id == ctx.org_id,
            Notification.user_id == ctx.user_id,
        )
    )
    if n is None:
        raise NotFound("Notification not found")
    if n.read_at is None:
        n.read_at = datetime.now(UTC)
        db.commit()
    return n


@router.post("/notifications/read-all", status_code=204)
def mark_all_read(ctx: Tenant, db: DbSession):
    db.execute(
        update(Notification)
        .where(
            Notification.organization_id == ctx.org_id,
            Notification.user_id == ctx.user_id,
            Notification.read_at.is_(None),
        )
        .values(read_at=datetime.now(UTC))
    )
    db.commit()
