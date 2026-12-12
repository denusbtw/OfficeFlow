"""Notification builders for finance outbox events. Amounts are shown only to the
requester and eligible approvers, never broadcast."""

import uuid

from sqlalchemy.orm import Session

from app.core.notifications import Message
from app.core.outbox import OutboxEvent
from app.modules.finance import service
from app.modules.finance.models import ApprovalStep, ExpenseRequest


def _money(r: ExpenseRequest) -> str:
    return f"{r.estimated_amount_minor / 100:.2f} {r.currency}"  # display only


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
                ev.payload.get("comment") or "",
                {"request_id": str(r.id)},
            )
        ]

    return build


def register() -> None:
    from app.core.notifications import register_builder

    register_builder(service.EV_SUBMITTED, _approvers)
    register_builder(service.EV_STEP_PENDING, _approvers)
    register_builder(service.EV_APPROVED, _requester("Request approved"))
    register_builder(service.EV_REJECTED, _requester("Request rejected"))
