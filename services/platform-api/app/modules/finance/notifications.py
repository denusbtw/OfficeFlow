"""Notification builders for finance outbox events. Amounts are shown only to the
requester and eligible approvers, never broadcast."""

import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import Membership, RoleAssignment
from app.core.notifications import Message
from app.core.outbox import OutboxEvent
from app.core.permissions import Role
from app.modules.finance import service
from app.modules.finance.models import ApprovalStep, ExpenseRequest

_ZERO_DECIMAL_CURRENCIES = frozenset(
    {
        "BIF",
        "CLP",
        "DJF",
        "GNF",
        "ISK",
        "JPY",
        "KMF",
        "KRW",
        "PYG",
        "RWF",
        "UGX",
        "VND",
        "VUV",
        "XAF",
        "XOF",
        "XPF",
    }
)
_THREE_DECIMAL_CURRENCIES = frozenset({"BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"})


def format_minor(amount_minor: int, currency: str) -> str:
    """FN12: Format ISO-4217 minor units accurately according to currency exponent."""
    cur = currency.upper()
    if cur in _ZERO_DECIMAL_CURRENCIES:
        return f"{amount_minor} {cur}"
    if cur in _THREE_DECIMAL_CURRENCIES:
        val = Decimal(amount_minor) / Decimal(1000)
        return f"{val:.3f} {cur}"
    val = Decimal(amount_minor) / Decimal(100)
    return f"{val:.2f} {cur}"


def _money(r: ExpenseRequest) -> str:
    return format_minor(r.estimated_amount_minor, r.currency)


def _approvers(db: Session, ev: OutboxEvent) -> list[Message]:
    r = db.get(ExpenseRequest, uuid.UUID(ev.payload["request_id"]))
    step = db.get(ApprovalStep, uuid.UUID(ev.payload["step_id"]))
    if r is None or step is None or step.status != "PENDING":
        return []  # state moved on since the event was written
    data = {"request_id": str(r.id)}
    return [
        Message(u, f"Approval needed: {r.title}", f"{_money(r)}, step {step.position}", data)
        for u in service.eligible_users(db, ev.organization_id, r, step)
    ]


def _requester(title: str):
    def build(db: Session, ev: OutboxEvent) -> list[Message]:
        r = db.get(ExpenseRequest, uuid.UUID(ev.payload["request_id"]))
        if r is None:
            return []
        return [
            Message(
                r.requester_user_id,
                f"{title}: {r.title}",
                ev.payload.get("comment") or ev.payload.get("reason") or "",
                {"request_id": str(r.id)},
            )
        ]

    return build


def _deadlocked(db: Session, ev: OutboxEvent) -> list[Message]:
    r = db.get(ExpenseRequest, uuid.UUID(ev.payload["request_id"]))
    if r is None:
        return []
    admins = set(
        db.scalars(
            select(Membership.user_id)
            .join(RoleAssignment, RoleAssignment.membership_id == Membership.id)
            .where(
                Membership.organization_id == ev.organization_id,
                Membership.status == "ACTIVE",
                Membership.kind == "MEMBER",
                RoleAssignment.role == Role.ORG_ADMIN,
                RoleAssignment.department_id.is_(None),
            )
        )
    )
    return [
        Message(
            u,
            f"Approval deadlocked: {r.title}",
            "No eligible approvers remain after a member was deactivated; "
            "reassign the pending step.",
            {"request_id": str(r.id)},
        )
        for u in admins
    ]


def register() -> None:
    from app.core.notifications import register_builder

    register_builder(service.EV_SUBMITTED, _approvers)
    register_builder(service.EV_STEP_PENDING, _approvers)
    register_builder(service.EV_APPROVED, _requester("Request approved"))
    register_builder(service.EV_REJECTED, _requester("Request rejected"))
    register_builder(service.EV_CANCELLED, _requester("Request cancelled"))
    register_builder(service.EV_DEADLOCKED, _deadlocked)
    register_builder(
        service.EV_EVENT_CANCELLED_WITH_SPEND,
        _requester("Event cancelled: money already spent, review this request"),
    )
