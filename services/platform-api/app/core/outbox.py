"""Transactional outbox (PostgreSQL-backed).

emit() writes an event plus one delivery row per subscribed consumer in the
caller's transaction, so a business change and its notification intent commit
or roll back together. The dispatcher claims deliveries with
FOR UPDATE SKIP LOCKED (several workers may run), runs the consumer inside a
savepoint and records the outcome in the same transaction:

- success                -> DELIVERED
- failure, attempts left -> PENDING with exponential backoff + jitter
- failure, exhausted     -> DEAD (terminal; visible and replayable via the API)

Consumers that only write to this database are therefore effectively
exactly-once. Consumers with external side effects get at-least-once delivery
and must deduplicate on delivery.id (passed to the handler).
"""

import logging
import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.core.context import TenantContext
from app.core.db import Base, created_at_col, uuid_pk

log = logging.getLogger("officeflow.outbox")


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        Index("ix_outbox_events_org_created", "organization_id", "created_at"),
        Index("ix_outbox_events_created", "created_at"),  # retention job
        {"schema": "integration"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    payload_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = created_at_col()


class OutboxDelivery(Base):
    __tablename__ = "outbox_deliveries"
    __table_args__ = (
        UniqueConstraint("event_id", "consumer", name="uq_outbox_deliveries_event_consumer"),
        CheckConstraint("status IN ('PENDING','DELIVERED','DEAD','DISCARDED')", name="status"),
        Index("ix_outbox_deliveries_due", "status", "next_attempt_at"),
        Index("ix_outbox_deliveries_org", "organization_id", "status"),
        {"schema": "integration"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integration.outbox_events.id", ondelete="CASCADE"), nullable=False
    )
    consumer: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()


Handler = Callable[[Session, OutboxEvent, OutboxDelivery], None]


@dataclass(frozen=True)
class Consumer:
    name: str
    handler: Handler
    event_types: frozenset[str] = field(default_factory=frozenset)
    max_attempts: int = 8
    # Optional emit-time filter (db, organization_id, event_type) -> bool: skip
    # creating a delivery nobody will act on (e.g. no webhook configured).
    accepts: Callable[[Session, uuid.UUID, str], bool] | None = None


_consumers: dict[str, Consumer] = {}


def register_consumer(consumer: Consumer) -> None:
    _consumers[consumer.name] = consumer


def unregister_consumer(name: str) -> None:  # tests
    _consumers.pop(name, None)


def subscribe(consumer_name: str, event_type: str) -> None:
    c = _consumers[consumer_name]
    _consumers[consumer_name] = Consumer(
        c.name, c.handler, c.event_types | {event_type}, c.max_attempts, c.accepts
    )


def emit(
    db: Session,
    *,
    organization_id: uuid.UUID,
    event_type: str,
    payload: dict[str, Any],
    correlation_id: str | None = None,
    payload_version: int = 1,
) -> OutboxEvent:
    ev = OutboxEvent(
        organization_id=organization_id,
        event_type=event_type,
        payload_version=payload_version,
        payload=payload,
        correlation_id=correlation_id,
    )
    db.add(ev)
    db.flush()
    now = datetime.now(UTC)
    for c in _consumers.values():
        if event_type in c.event_types and (
            c.accepts is None or c.accepts(db, organization_id, event_type)
        ):
            db.add(
                OutboxDelivery(
                    organization_id=organization_id,
                    event_id=ev.id,
                    consumer=c.name,
                    next_attempt_at=now,
                )
            )
    db.flush()
    return ev


def emit_by(
    db: Session, ctx: TenantContext, event_type: str, payload: dict[str, Any]
) -> OutboxEvent:
    """`emit` for something the current user did in their organization."""
    return emit(
        db,
        organization_id=ctx.org_id,
        event_type=event_type,
        payload=payload,
        correlation_id=ctx.correlation_id,
    )


BACKOFF_BASE = timedelta(seconds=10)
BACKOFF_MAX = timedelta(hours=1)


def backoff(attempts: int) -> timedelta:
    raw = min(BACKOFF_BASE * (2 ** max(attempts - 1, 0)), BACKOFF_MAX)
    return raw * random.uniform(0.8, 1.2)  # noqa: S311 - jitter, not security


def dispatch_once(
    session_factory: sessionmaker, *, limit: int = 50, now: datetime | None = None
) -> dict[str, int]:
    """Process up to `limit` due deliveries, one transaction each."""
    stats = {"delivered": 0, "retried": 0, "dead": 0}
    for _ in range(limit):
        with session_factory() as db:
            current = now or datetime.now(UTC)
            d = db.scalar(
                select(OutboxDelivery)
                .where(
                    OutboxDelivery.status == "PENDING", OutboxDelivery.next_attempt_at <= current
                )
                .order_by(OutboxDelivery.next_attempt_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if d is None:
                break
            event = db.get(OutboxEvent, d.event_id)
            consumer = _consumers.get(d.consumer)
            error: str | None = None
            try:
                if consumer is None:
                    raise LookupError(f"consumer {d.consumer!r} is not registered")
                with db.begin_nested():
                    consumer.handler(db, event, d)
            except Exception as exc:  # noqa: BLE001 - any consumer failure is recorded
                error = f"{type(exc).__name__}: {exc}"[:2000]
            d.attempts += 1
            if error is None:
                d.status, d.delivered_at, d.last_error = "DELIVERED", current, None
                stats["delivered"] += 1
            else:
                d.last_error = error
                limit_ = consumer.max_attempts if consumer else 1
                if d.attempts >= limit_:
                    d.status = "DEAD"
                    stats["dead"] += 1
                    log.error(
                        "outbox delivery %s dead after %s attempts: %s", d.id, d.attempts, error
                    )
                else:
                    d.next_attempt_at = current + backoff(d.attempts)
                    stats["retried"] += 1
                    log.warning(
                        "outbox delivery %s failed (attempt %s): %s", d.id, d.attempts, error
                    )
            db.commit()
    return stats
