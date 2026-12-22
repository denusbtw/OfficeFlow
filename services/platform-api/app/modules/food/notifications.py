import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.l10n import T
from app.core.money import format_minor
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

_REASONS = {
    "BELOW_THRESHOLD": T("too few people ordered", "замовило замало людей"),
    "MIN_ORDER_NOT_MET": T("the minimum order was not met", "не набрано мінімальну суму"),
}


def _reasons(codes: list[str]) -> str | T:
    if not codes:
        return ""
    out = _REASONS.get(codes[0], codes[0])
    for c in codes[1:]:
        out = T("{a}, {b}", "{a}, {b}", a=out, b=_REASONS.get(c, c))
    return out


def _locked(db: Session, ev: OutboxEvent) -> list[Message]:
    s = db.get(FoodSession, uuid.UUID(ev.payload["session_id"]))
    if s is None:
        return []
    from app.modules.food.service import _fees, compute, participant_costs

    costs = participant_costs(s, compute(db, s, fees=_fees(db, s)))
    return [
        Message(
            c["user_id"],
            T("Food order locked: {title}", "Замовлення їжі закрито: {title}", title=s.title),
            T(
                "Your share: {own} (company pays {company})",
                "Ваша частка: {own} (компанія платить {company})",
                own=format_minor(c["employee_pays_minor"], s.currency),
                company=format_minor(c["company_pays_minor"], s.currency),
            ),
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
            T(
                "Cancel the food order with the vendor: {title}",
                "Скасуйте замовлення їжі в постачальника: {title}",
                title=s.title,
            ),
            T(
                "The event was cancelled after the order was submitted.",
                "Подію скасовано вже після відправлення замовлення.",
            ),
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
    if s is None or v is None:
        return []
    return [
        Message(
            u,
            T(
                "Your order from {vendor} was dropped: {title}",
                "Ваше замовлення в {vendor} знято: {title}",
                vendor=v.name,
                title=s.title,
            ),
            ev.payload.get("note") or _reasons(g.ineligible_reasons),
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
