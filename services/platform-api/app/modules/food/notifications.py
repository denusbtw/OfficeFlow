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


def _group_session(*, opening: bool):
    """Only standalone organization-audience sessions are eligible.

    Linked event visibility is not present in the cross-module EventRef contract,
    so event-linked food sessions fail closed rather than revealing a potentially
    private event. No funding, prices, order contents, participant names or
    dietary preferences are ever sent to a group.
    """
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    from app.core import telegram_group_announcements as group

    def render(db: Session, ev: OutboxEvent) -> group.GroupAnnouncement | None:
        session_id = group.entity_id(ev, "session_id")
        session = db.get(FoodSession, session_id) if session_id else None
        if (
            session is None
            or session.organization_id != ev.organization_id
            or session.audience != "ORGANIZATION"
            or session.event_id is not None
        ):
            return None
        if opening:
            if session.status != "OPEN" or session.deadline_at <= datetime.now(UTC):
                return None
        elif session.status not in (
            "LOCKED",
            "PENDING_APPROVAL",
            "READY_FOR_SUBMISSION",
            "SUBMITTED",
            "COMPLETED",
        ):
            return None
        org = group.public_org(db, ev, "food")
        if org is None:
            return None
        prefix = (
            T("Food ordering is open", "Замовлення їжі відкрито")
            if opening
            else T("Food ordering closed", "Замовлення їжі закрито")
        )
        text = f"{prefix.render(org.locale)}: {group.public_title(session.title)}"
        if opening:
            local = session.deadline_at.astimezone(ZoneInfo(org.timezone))
            text += "\n" + T(
                "Order by {when} ({zone})",
                "Замовити до {when} ({zone})",
                when=local.strftime("%Y-%m-%d %H:%M"),
                zone=org.timezone,
            ).render(org.locale)
        return group.GroupAnnouncement(
            text, group.object_markup(session.id, ("f",), org.locale) if opening else None
        )

    return render


def _public_update(db: Session, ev: OutboxEvent):
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    from app.core import telegram_group_announcements as group
    from app.modules.food import service
    from app.modules.food.jobs import REMINDER_WINDOW

    sid = group.entity_id(ev, "session_id")
    s = db.get(FoodSession, sid) if sid else None
    now = datetime.now(UTC)
    if s is None or s.organization_id != ev.organization_id or not service.public_open(s, now):
        return None
    org = group.public_org(db, ev, "food")
    if org is None:
        return None
    if ev.event_type == service.EV_PARTICIPATION:
        count = service.public_order_bucket(db, s)
        if count < 10 or ev.payload.get("bucket") != count:
            return None
        text = T(
            "Food order: {n}+ participating.",
            "У замовленні їжі беруть участь {n}+ працівників.",
            n=count,
        )
    elif ev.event_type == service.EV_DEADLINE:
        deadline = s.deadline_at.astimezone(UTC)
        if (
            ev.payload.get("deadline") != deadline.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            or deadline > now + REMINDER_WINDOW
        ):
            return None
        text = T(
            "Food ordering closes at {when} ({zone}).",
            "Прийом замовлень їжі завершується о {when} ({zone}).",
            when=deadline.astimezone(ZoneInfo(org.timezone)).strftime("%Y-%m-%d %H:%M"),
            zone=org.timezone,
        )
    else:
        return None
    # Do not copy even a free-text session title into counts or reminders.
    return group.GroupAnnouncement(
        text.render(org.locale), group.object_markup(s.id, ("f",), org.locale)
    )


def register() -> None:
    from app.core import outbox
    from app.core import telegram_group_announcements as group
    from app.core.notifications import register_builder
    from app.modules.food.service import EV_EVENT_CANCELLED_AFTER_ORDER

    register_builder(EV_EVENT_CANCELLED_AFTER_ORDER, _needs_vendor_cancellation)
    from app.modules.food import service

    register_builder(service.EV_LOCKED, _locked)
    # Both event types must be explicitly selected on the linked destination.
    group.register(service.EV_PARTICIPATION, _public_update)
    group.register(service.EV_DEADLINE, _public_update)
    group.register(service.EV_OPENED, _group_session(opening=True))
    group.register(service.EV_LOCKED, _group_session(opening=False))
    register_builder(service.EV_GROUP_DROPPED, _dropped)
    outbox.register_consumer(
        outbox.Consumer(
            "food.simulated_vendor",
            service.simulated_vendor,
            frozenset({service.EV_GROUP_SUBMITTED}),
        )
    )
