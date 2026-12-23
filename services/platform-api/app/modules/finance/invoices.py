"""Vendor invoices.

RECEIVED -> APPROVED -> PAID -> reconciled, with DISPUTED on the way and VOID as the exit.
An invoice may belong to a purchase request. Approving it then reserves part of the approved
amount, and paying it records the expense, so nobody enters the same payment twice.
"""

import uuid
from datetime import UTC, date, datetime

from sqlalchemy import Select, false, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import audit
from app.core.clock import local_today
from app.core.context import TenantContext
from app.core.errors import (
    Conflict,
    Forbidden,
    InvalidState,
    NotFound,
    UnprocessableEntity,
)
from app.core.permissions import Perm
from app.modules.finance import amounts, dimensions, service
from app.modules.finance.models import ExpenseRecord, ExpenseRequest, Invoice
from app.modules.finance.schemas import ExpenseRecordIn, InvoiceCreate, InvoiceTransitionIn

TRANSITIONS: dict[str, frozenset[str]] = {
    "DRAFT": frozenset({"RECEIVED", "VOID"}),
    "RECEIVED": frozenset({"APPROVED", "DISPUTED", "VOID"}),
    "DISPUTED": frozenset({"RECEIVED", "APPROVED", "VOID"}),
    "APPROVED": frozenset({"PAID", "DISPUTED", "VOID"}),
    "PAID": frozenset(),
    "VOID": frozenset(),
}


def select_invoices(
    ctx: TenantContext, status: str | None = None, request_id: uuid.UUID | None = None
) -> Select[Invoice]:
    """Department-scoped report viewers see the invoices of their departments' requests."""
    stmt = select(Invoice).where(Invoice.organization_id == ctx.org_id)
    if not (
        ctx.has_org_wide(Perm.FINANCE_VIEW_REPORTS)
        or ctx.has_org_wide(Perm.FINANCE_MANAGE_POLICIES)
    ):
        if not ctx.has_any_scope(Perm.FINANCE_VIEW_REPORTS):
            raise Forbidden("Missing permission to view invoices", code="permission_denied")
        departments = ctx.scoped_departments(Perm.FINANCE_VIEW_REPORTS)
        stmt = stmt.where(
            Invoice.request_id.in_(
                select(ExpenseRequest.id).where(ExpenseRequest.department_id.in_(departments))
            )
            if departments
            else false()
        )
    if status:
        stmt = stmt.where(Invoice.status == status)
    if request_id:
        stmt = stmt.where(Invoice.request_id == request_id)
    return stmt.order_by(Invoice.issue_date.desc(), Invoice.created_at.desc(), Invoice.id)


def create_invoice(db: Session, ctx: TenantContext, body: InvoiceCreate) -> Invoice:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    if body.request_id is not None:
        _check_request(service.get_visible(db, ctx, body.request_id, lock=True), body)
    if body.cost_center_id is not None:
        dimensions.require_cost_center(db, ctx.org_id, body.cost_center_id)
    if body.project_id is not None:
        dimensions.require_project(db, ctx.org_id, body.project_id)
    duplicate = Conflict("Invoice number already exists for this vendor", code="invoice_duplicate")
    # The unique index compares exactly; "inv-7" and "INV-7" are the same paper.
    if db.scalar(
        select(Invoice.id)
        .where(
            Invoice.organization_id == ctx.org_id,
            func.lower(Invoice.vendor_name) == body.vendor_name.lower(),
            func.lower(Invoice.invoice_number) == body.invoice_number.lower(),
            Invoice.status != "VOID",
        )
        .limit(1)
    ):
        raise duplicate
    inv = Invoice(organization_id=ctx.org_id, created_by_user_id=ctx.user_id, **body.model_dump())
    db.add(inv)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise duplicate from None
    audit.record_by(
        db,
        ctx,
        "finance.invoice_created",
        "finance_invoice",
        inv.id,
        {"vendor": inv.vendor_name, "invoice_number": inv.invoice_number},
    )
    return inv


def _check_request(r: ExpenseRequest, body: InvoiceCreate) -> None:
    if r.kind != "PURCHASE":
        raise UnprocessableEntity(
            "A reimbursement is paid to the person, not to a vendor", code="invoice_not_applicable"
        )
    if r.status != "APPROVED":
        raise InvalidState(f"Cannot add an invoice to a request in status {r.status}")
    if body.currency != r.currency:
        raise UnprocessableEntity(
            "Invoice currency must match the request currency; no conversion is performed",
            code="currency_mismatch",
        )


def _lock(
    db: Session, ctx: TenantContext, invoice_id: uuid.UUID
) -> tuple[Invoice, ExpenseRequest | None]:
    """The request first, then the invoice: the order every other finance change uses."""
    own = (Invoice.organization_id == ctx.org_id, Invoice.id == invoice_id)
    request_id = db.scalar(select(Invoice.request_id).where(*own))
    r = service.get_visible(db, ctx, request_id, lock=True) if request_id else None
    inv = db.scalar(select(Invoice).where(*own).with_for_update())
    if inv is None:
        raise NotFound("Invoice not found")
    return inv, r


def transition_invoice(
    db: Session, ctx: TenantContext, invoice_id: uuid.UUID, body: InvoiceTransitionIn
) -> Invoice:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    inv, r = _lock(db, ctx, invoice_id)
    if body.status not in TRANSITIONS[inv.status]:
        raise InvalidState(
            f"Invoice cannot transition from {inv.status} to {body.status}",
            code="invalid_invoice_transition",
        )
    if body.status in ("APPROVED", "PAID"):
        if r is not None:
            service.require_not_requester(ctx, r)
    old, inv.status = inv.status, body.status
    if r is not None and body.status == "APPROVED":
        if r.status != "APPROVED":
            raise InvalidState(f"The request is in status {r.status}")
        db.flush()  # counts itself among the reserved
        service.require_within_approval(db, ctx.org_id, r, amounts.actual_amount(db, r.id))
    if r is not None and body.status == "PAID":
        paid_on = body.paid_on or local_today(ctx.organization.timezone)
        db.flush()  # no longer reserved, about to be spent
        _record_expense(db, ctx, r, inv, paid_on)
    if body.notes is not None:
        inv.notes = body.notes
    db.flush()
    audit.record_by(
        db,
        ctx,
        "finance.invoice_transitioned",
        "finance_invoice",
        inv.id,
        {"from": old, "to": inv.status},
    )
    return inv


def _expense_ref(inv: Invoice) -> str:
    return f"invoice:{inv.id}"


def _record_expense(
    db: Session, ctx: TenantContext, r: ExpenseRequest, inv: Invoice, paid_on: date
) -> None:
    service.record_expense(
        db,
        ctx,
        r.id,
        ExpenseRecordIn(
            amount_minor=inv.amount_minor,
            currency=inv.currency,
            incurred_on=paid_on,
            note=f"{inv.vendor_name}, {inv.invoice_number}",
            external_ref=_expense_ref(inv),
            receipt_ref=(inv.document_ref or "")[:300] or None,
            receipt_hash=None,
        ),
    )


def reconcile_invoice(db: Session, ctx: TenantContext, invoice_id: uuid.UUID) -> Invoice:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    inv, r = _lock(db, ctx, invoice_id)
    if r is not None:
        service.require_not_requester(ctx, r)
    if inv.status != "PAID":
        raise InvalidState("Only PAID invoices can be reconciled", code="invoice_not_paid")
    if inv.reconciled_at is not None:
        return inv
    inv.reconciled_at, inv.reconciled_by_user_id = datetime.now(UTC), ctx.user_id
    if r is not None:
        expense = db.scalar(
            select(ExpenseRecord).where(
                ExpenseRecord.request_id == r.id, ExpenseRecord.external_ref == _expense_ref(inv)
            )
        )
        if expense is not None:  # invoices paid before they recorded expenses have none
            expense.reconciliation_status = "RECONCILED"
            expense.reconciliation_ref = inv.invoice_number
            expense.reconciled_at = inv.reconciled_at
            expense.reconciled_by_user_id = ctx.user_id
    db.flush()
    audit.record_by(db, ctx, "finance.invoice_reconciled", "finance_invoice", inv.id)
    return inv
