import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.notifications import Message
from app.core.outbox import OutboxEvent
from app.modules.food.models import (
    FoodSession,
    FulfillmentGroup,
    OrderLine,
    SharedItem,
    SharedItemShare,
    Vendor,
)


def _locked(db: Session, ev: OutboxEvent) -> list[Message]:
    s = db.get(FoodSession, uuid.UUID(ev.payload["session_id"]))
    if s is None:
        return []
    from app.modules.finance.notifications import format_minor
    from app.modules.food.service import _fees, compute, participant_costs

    costs = participant_costs(s, compute(db, s, fees=_fees(db, s)))
    return [
        Message(
            c["user_id"],
            f"Food order locked: {s.title}",
            f"Your share: {format_minor(c['employee_pays_minor'], s.currency)} "
            f"(company pays {format_minor(c['company_pays_minor'], s.currency)})",
            {"session_id": str(s.id)},
        )
        for c in costs
    ]


def _needs_vendor_cancellation(db: Session, ev: OutboxEvent) -> list[Message]:
    s = db.get(FoodSession, uuid.UUID(ev.payload["session_id"]))
    if s is None:
        return []
    return [
        Message(
            s.organizer_user_id,
            f"Cancel the food order with the vendor: {s.title}",
            "The event was cancelled after the order was submitted.",
            {"session_id": str(s.id)},
        )
    ]


def _dropped(db: Session, ev: OutboxEvent) -> list[Message]:
    g = db.get(FulfillmentGroup, uuid.UUID(ev.payload["group_id"]))
    if g is None:
        return []
    s = db.get(FoodSession, g.session_id)
    v = db.get(Vendor, g.vendor_id)
    users = set(
        db.scalars(
            select(OrderLine.user_id).where(
                OrderLine.session_id == g.session_id, OrderLine.vendor_id == g.vendor_id
            )
        )
    )
    users |= set(
        db.scalars(
            select(SharedItemShare.user_id)
            .join(SharedItem, SharedItem.id == SharedItemShare.shared_item_id)
            .where(SharedItem.session_id == g.session_id, SharedItem.vendor_id == g.vendor_id)
        )
    )
    return [
        Message(
            u,
            f"Your order from {v.name} was dropped: {s.title}",
            ev.payload.get("note") or ", ".join(g.ineligible_reasons),
            {"session_id": str(s.id)},
        )
        for u in users
    ]


def register() -> None:
    from app.core import outbox
    from app.core.notifications import register_builder
    from app.modules.food.service import EV_EVENT_CANCELLED_AFTER_ORDER

    register_builder(EV_EVENT_CANCELLED_AFTER_ORDER, _needs_vendor_cancellation)
    from app.modules.food import service

    register_builder(service.EV_LOCKED, _locked)
    register_builder(service.EV_GROUP_DROPPED, _dropped)
    outbox.register_consumer(
        outbox.Consumer(
            "food.simulated_vendor",
            service.simulated_vendor,
            frozenset({service.EV_GROUP_SUBMITTED}),
        )
    )
