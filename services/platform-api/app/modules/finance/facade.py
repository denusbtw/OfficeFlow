"""Finance's side of `app.core.contracts`: requests that belong to another module's order."""

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit, domain_events, outbox
from app.core.context import TenantContext
from app.modules.finance import service
from app.modules.finance.amounts import actual_amount, unsettled_invoices
from app.modules.finance.models import ExpenseAdjustment, ExpenseRecord, ExpenseRequest
from app.modules.finance.schemas import RequestCreate


def require_category(db: Session, org_id: uuid.UUID, category_id: uuid.UUID) -> None:
    service.get_active_category(db, org_id, category_id)


def request_approval(
    db: Session,
    ctx: TenantContext,
    *,
    title: str,
    description: str,
    category_id: uuid.UUID,
    department_id: uuid.UUID | None,
    event_id: uuid.UUID | None,
    amount_minor: int,
    expected_on: date,
) -> uuid.UUID:
    r = service.create_request(
        db,
        ctx,
        RequestCreate(
            title=title[:200],
            description=description,
            category_id=category_id,
            department_id=department_id,
            event_id=event_id,
            estimated_amount_minor=amount_minor,
            expected_on=expected_on,
        ),
    )
    service.submit(db, ctx, r.id)
    return r.id


def _locked(db: Session, org_id: uuid.UUID, request_id: uuid.UUID) -> ExpenseRequest | None:
    return db.scalar(
        select(ExpenseRequest)
        .where(ExpenseRequest.organization_id == org_id, ExpenseRequest.id == request_id)
        .with_for_update()
    )


def cancel_linked_request(
    db: Session,
    org_id: uuid.UUID,
    request_id: uuid.UUID,
    reason: str,
    *,
    actor_user_id: uuid.UUID | None = None,
    correlation_id: str | None = None,
) -> bool:
    r = _locked(db, org_id, request_id)
    if r is None or not service.mark_cancelled(db, r, reason):
        return False
    db.flush()
    audit.record(
        db,
        action="finance.request_cancelled",
        entity_type="finance_request",
        entity_id=r.id,
        organization_id=org_id,
        actor_user_id=actor_user_id,
        correlation_id=correlation_id,
        data={"reason": reason},
    )
    outbox.emit(
        db,
        organization_id=org_id,
        event_type=service.EV_CANCELLED,
        payload={"request_id": str(r.id), "reason": reason},
        correlation_id=correlation_id,
    )
    domain_events.publish(
        db,
        service.CANCELLED_EVENT,
        {"organization_id": org_id, "request_id": r.id, "reason": reason},
    )
    return True


def check_linked_spend(
    db: Session, org_id: uuid.UUID, request_id: uuid.UUID, total_minor: int
) -> None:
    """Refuse a change that would push a linked request's spend
    past its approved amount (plus tolerance) or past a budget."""
    r = _locked(db, org_id, request_id)
    if r is not None and r.status == "APPROVED":
        service.require_within_approval(db, org_id, r, total_minor)


def record_linked_expense(
    db: Session,
    org_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    amount_minor: int,
    currency: str,
    incurred_on: date,
    note: str,
    external_ref: str | None,
    actor_user_id: uuid.UUID,
    correlation_id: str | None = None,
    auto_complete: bool = False,
) -> ExpenseRecord | None:
    """None when nothing was recorded: the caller tells its people to do it by hand."""
    if amount_minor <= 0:
        return None
    r = _locked(db, org_id, request_id)
    if r is None or r.status != "APPROVED" or r.currency != currency:
        return None
    rec = ExpenseRecord(
        organization_id=org_id,
        request_id=r.id,
        amount_minor=amount_minor,
        currency=currency,
        incurred_on=incurred_on,
        note=note[:500],
        external_ref=external_ref,
        recorded_by_user_id=actor_user_id,
    )
    db.add(rec)
    db.flush()
    audit.record(
        db,
        action="finance.expense_recorded",
        entity_type="finance_request",
        entity_id=r.id,
        organization_id=org_id,
        actor_user_id=actor_user_id,
        correlation_id=correlation_id,
        data={"amount_minor": rec.amount_minor, "external_ref": rec.external_ref},
    )
    if auto_complete and not unsettled_invoices(db, r.id)["count"]:
        r.status = "COMPLETED"
        db.flush()
        audit.record(
            db,
            action="finance.request_completed",
            entity_type="finance_request",
            entity_id=r.id,
            organization_id=org_id,
            actor_user_id=actor_user_id,
            correlation_id=correlation_id,
            data={"actual_minor": actual_amount(db, r.id)},
        )
    return rec


def record_linked_adjustment(
    db: Session,
    org_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    kind: str,
    amount_minor: int,
    currency: str,
    reason: str,
    actor_user_id: uuid.UUID,
    correlation_id: str | None = None,
) -> ExpenseAdjustment | None:
    if amount_minor == 0:
        return None
    r = _locked(db, org_id, request_id)
    if r is None or r.status not in ("APPROVED", "COMPLETED") or r.currency != currency:
        return None
    signed = -abs(amount_minor) if kind == "REFUND" else amount_minor
    cur = actual_amount(db, r.id)
    if cur + signed < 0:
        signed = -cur
    if signed == 0:
        return None
    adj = ExpenseAdjustment(
        organization_id=org_id,
        request_id=r.id,
        kind=kind,
        amount_minor=signed,
        currency=currency,
        reason=reason[:500],
        recorded_by_user_id=actor_user_id,
    )
    db.add(adj)
    db.flush()
    audit.record(
        db,
        action="finance.expense_adjusted",
        entity_type="finance_request",
        entity_id=r.id,
        organization_id=org_id,
        actor_user_id=actor_user_id,
        correlation_id=correlation_id,
        data={"kind": kind, "amount_minor": signed, "reason": reason},
    )
    return adj
