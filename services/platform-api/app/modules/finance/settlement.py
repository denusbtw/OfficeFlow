"""Payouts and bank reconciliation."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.context import TenantContext
from app.core.errors import InvalidState, NotFound
from app.core.permissions import Perm
from app.modules.finance import amounts, service
from app.modules.finance.models import ExpenseRecord, ExpenseRequest
from app.modules.finance.schemas import PayoutIn, ReconcileIn


def reconcile_expense_record(
    db: Session, ctx: TenantContext, expense_id: uuid.UUID, body: ReconcileIn
) -> ExpenseRecord:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    own = (ExpenseRecord.organization_id == ctx.org_id, ExpenseRecord.id == expense_id)
    request_id = db.scalar(select(ExpenseRecord.request_id).where(*own))
    if request_id is None:
        raise NotFound("Expense record not found")
    service.require_not_requester(ctx, service.get_visible(db, ctx, request_id, lock=True))
    rec = db.scalars(select(ExpenseRecord).where(*own)).one()
    if (
        rec.reconciliation_status == body.status
        and rec.reconciliation_ref == body.reconciliation_ref
    ):
        return rec
    rec.reconciliation_status = body.status
    rec.reconciled_at = datetime.now(UTC)
    rec.reconciled_by_user_id = ctx.user_id
    rec.reconciliation_ref = body.reconciliation_ref
    db.flush()
    audit.record_by(
        db,
        ctx,
        "finance.expense_reconciled",
        "expense_record",
        rec.id,
        {"status": body.status, "ref": body.reconciliation_ref},
    )
    return rec


def record_payout(
    db: Session, ctx: TenantContext, request_id: uuid.UUID, body: PayoutIn
) -> ExpenseRequest:
    """PAID settles everything spent so far; more spending afterwards is owed again."""
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    r = service.get_visible(db, ctx, request_id, lock=True)
    service.require_not_requester(ctx, r)
    if r.status not in ("APPROVED", "COMPLETED"):
        raise InvalidState(f"Cannot settle a request in status {r.status}")
    actual = amounts.actual_amount(db, r.id)
    settled = r.payout_status != "UNPAID" and r.paid_out_minor == actual
    if body.payout_status == "PAID":
        if r.payout_status == "RECONCILED" and settled:
            raise InvalidState("Cannot replace a completed payout reconciliation")
        if settled:
            return r
        if actual <= (r.paid_out_minor or 0):
            raise InvalidState("Nothing is owed on this request", code="nothing_owed")
        r.paid_out_minor = actual
        r.reconciled_at = r.reconciled_by_user_id = r.reconciliation_ref = None
    else:
        if r.payout_status == "UNPAID":
            raise InvalidState("The payout must be marked PAID before RECONCILED")
        if not settled:
            raise InvalidState(
                "The amount paid differs from the amount spent",
                code="payout_incomplete",
                details={"paid_out_minor": r.paid_out_minor, "actual_minor": actual},
            )
        if r.payout_status == "RECONCILED":
            if body.reconciliation_ref != r.reconciliation_ref:
                raise InvalidState("Cannot replace a completed payout reconciliation")
            return r
        r.reconciled_at, r.reconciled_by_user_id = datetime.now(UTC), ctx.user_id
        r.reconciliation_ref = body.reconciliation_ref
    r.payout_status = body.payout_status
    db.flush()
    audit.record_by(
        db,
        ctx,
        "finance.payout_updated",
        "finance_request",
        r.id,
        {
            "payout_status": r.payout_status,
            "paid_out_minor": r.paid_out_minor,
            "ref": body.reconciliation_ref,
        },
    )
    return r
