"""Notification builders for finance outbox events. Amounts are shown only to the
requester and eligible approvers, never broadcast."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.l10n import T
from app.core.models import Membership, RoleAssignment
from app.core.money import format_minor
from app.core.notifications import Message
from app.core.outbox import OutboxEvent
from app.core.permissions import Role
from app.modules.finance import service
from app.modules.finance.models import ApprovalStep, ExpenseRequest


def _approvers(db: Session, ev: OutboxEvent) -> list[Message]:
    r = db.get(ExpenseRequest, uuid.UUID(ev.payload["request_id"]))
    step = db.get(ApprovalStep, uuid.UUID(ev.payload["step_id"]))
    if r is None or step is None or step.status != "PENDING":
        return []  # state moved on since the event was written
    data = {"request_id": str(r.id)}
    return [
        Message(
            u,
            T("Approval needed: {title}", "Потрібне погодження: {title}", title=r.title),
            T(
                "{amount}, step {step}",
                "{amount}, крок {step}",
                amount=format_minor(r.estimated_amount_minor, r.currency),
                step=step.position,
            ),
            data,
        )
        for u in service.eligible_users(db, ev.organization_id, r, step)
    ]


_SYSTEM_REASONS = {
    "event cancelled": T("event cancelled", "подію скасовано"),
    "food session cancelled": T("food session cancelled", "замовлення їжі скасовано"),
}


def _requester(title: T):
    def build(db: Session, ev: OutboxEvent) -> list[Message]:
        r = db.get(ExpenseRequest, uuid.UUID(ev.payload["request_id"]))
        if r is None:
            return []
        note = ev.payload.get("comment") or ev.payload.get("reason") or ""
        return [
            Message(
                r.requester_user_id,
                T("{what}: {title}", "{what}: {title}", what=title, title=r.title),
                _SYSTEM_REASONS.get(note, note),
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
            T("Approval deadlocked: {title}", "Погодження заблоковано: {title}", title=r.title),
            T(
                "No eligible approvers remain after a member was deactivated; "
                "reassign the pending step.",
                "Після вимкнення учасника не лишилося нікого, хто може погодити; "
                "перепризначте крок, що очікує.",
            ),
            {"request_id": str(r.id)},
        )
        for u in admins
    ]


def register() -> None:
    from app.core.notifications import register_builder

    register_builder(service.EV_SUBMITTED, _approvers)
    register_builder(service.EV_STEP_PENDING, _approvers)
    register_builder(service.EV_APPROVED, _requester(T("Request approved", "Заявку погоджено")))
    register_builder(service.EV_REJECTED, _requester(T("Request rejected", "Заявку відхилено")))
    register_builder(service.EV_CANCELLED, _requester(T("Request cancelled", "Заявку скасовано")))
    register_builder(service.EV_DEADLOCKED, _deadlocked)
    register_builder(
        service.EV_EVENT_CANCELLED_WITH_SPEND,
        _requester(
            T(
                "Event cancelled: money already spent or owed, review this request",
                "Подію скасовано, а гроші вже витрачено або винні: перегляньте заявку",
            )
        ),
    )
