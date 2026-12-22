"""Operational finance extensions: cost centers, projects, invoices, reconciliation,
historical exchange rates, and persisted tax calculation snapshots (FN-02, FN-09..13, D-038)."""

import uuid
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import audit
from app.core.context import TenantContext
from app.core.errors import Conflict, Forbidden, InvalidState, NotFound
from app.core.models import Department
from app.core.money import exponent
from app.core.permissions import Perm
from app.modules.finance import service
from app.modules.finance.models import (
    CostCenter,
    ExchangeRate,
    ExpenseRecord,
    ExpenseRequest,
    Invoice,
    Project,
)
from app.modules.finance.schemas import (
    ApplyTaxIn,
    CostCenterCreate,
    CostCenterUpdate,
    CurrencyConvertIn,
    CurrencyConvertOut,
    ExchangeRateCreate,
    InvoiceCreate,
    InvoiceTransitionIn,
    PayoutIn,
    ProjectCreate,
    ProjectUpdate,
    ReconcileIn,
    TaxCalculateIn,
)

INVOICE_TRANSITIONS: dict[str, frozenset[str]] = {
    "DRAFT": frozenset({"RECEIVED", "VOID"}),
    "RECEIVED": frozenset({"APPROVED", "DISPUTED", "VOID"}),
    "DISPUTED": frozenset({"RECEIVED", "APPROVED", "VOID"}),
    "APPROVED": frozenset({"PAID", "DISPUTED", "VOID"}),
    "PAID": frozenset(),
    "VOID": frozenset(),
}


def _audit(db: Session, ctx: TenantContext, action: str, etype: str, eid: uuid.UUID, data=None):
    audit.record(
        db,
        action=action,
        entity_type=etype,
        entity_id=eid,
        organization_id=ctx.org_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
        data=data or {},
    )


def require_cost_center(db: Session, org_id: uuid.UUID, cost_center_id: uuid.UUID) -> CostCenter:
    cc = db.scalar(
        select(CostCenter).where(
            CostCenter.organization_id == org_id,
            CostCenter.id == cost_center_id,
            CostCenter.archived.is_(False),
        )
    )
    if cc is None:
        raise NotFound("Cost center not found")
    return cc


def require_project(db: Session, org_id: uuid.UUID, project_id: uuid.UUID) -> Project:
    proj = db.scalar(
        select(Project).where(
            Project.organization_id == org_id,
            Project.id == project_id,
            Project.archived.is_(False),
        )
    )
    if proj is None:
        raise NotFound("Project not found")
    return proj


# ------------------------------------------------------------------ cost centers


def list_cost_centers(
    db: Session, ctx: TenantContext, include_archived: bool = False
) -> list[CostCenter]:
    stmt = select(CostCenter).where(CostCenter.organization_id == ctx.org_id)
    if not include_archived:
        stmt = stmt.where(CostCenter.archived.is_(False))
    return list(db.scalars(stmt.order_by(CostCenter.code)).all())


def create_cost_center(db: Session, ctx: TenantContext, body: CostCenterCreate) -> CostCenter:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    if body.department_id is not None:
        dept = db.scalar(
            select(Department).where(
                Department.organization_id == ctx.org_id, Department.id == body.department_id
            )
        )
        if dept is None:
            raise NotFound("Department not found")
    cc = CostCenter(organization_id=ctx.org_id, **body.model_dump())
    db.add(cc)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Cost center code already exists", code="cost_center_exists") from None
    _audit(db, ctx, "finance.cost_center_created", "cost_center", cc.id, {"code": cc.code})
    return cc


def update_cost_center(
    db: Session, ctx: TenantContext, cost_center_id: uuid.UUID, body: CostCenterUpdate
) -> CostCenter:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    cc = db.scalar(
        select(CostCenter)
        .where(CostCenter.organization_id == ctx.org_id, CostCenter.id == cost_center_id)
        .with_for_update()
    )
    if cc is None:
        raise NotFound("Cost center not found")
    changes = body.model_dump(exclude_unset=True)
    for k, v in changes.items():
        setattr(cc, k, v)
    db.flush()
    _audit(
        db,
        ctx,
        "finance.cost_center_updated",
        "cost_center",
        cc.id,
        body.model_dump(exclude_unset=True, mode="json"),
    )
    return cc


# ------------------------------------------------------------------ projects


def list_projects(db: Session, ctx: TenantContext, include_archived: bool = False) -> list[Project]:
    stmt = select(Project).where(Project.organization_id == ctx.org_id)
    if not include_archived:
        stmt = stmt.where(Project.archived.is_(False))
    return list(db.scalars(stmt.order_by(Project.code)).all())


def create_project(db: Session, ctx: TenantContext, body: ProjectCreate) -> Project:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    if body.cost_center_id is not None:
        require_cost_center(db, ctx.org_id, body.cost_center_id)
    proj = Project(organization_id=ctx.org_id, **body.model_dump())
    db.add(proj)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Project code already exists", code="project_exists") from None
    _audit(db, ctx, "finance.project_created", "project", proj.id, {"code": proj.code})
    return proj


def update_project(
    db: Session, ctx: TenantContext, project_id: uuid.UUID, body: ProjectUpdate
) -> Project:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    proj = db.scalar(
        select(Project)
        .where(Project.organization_id == ctx.org_id, Project.id == project_id)
        .with_for_update()
    )
    if proj is None:
        raise NotFound("Project not found")
    changes = body.model_dump(exclude_unset=True)
    if changes.get("cost_center_id") is not None:
        require_cost_center(db, ctx.org_id, changes["cost_center_id"])
    for k, v in changes.items():
        setattr(proj, k, v)
    db.flush()
    _audit(
        db,
        ctx,
        "finance.project_updated",
        "project",
        proj.id,
        body.model_dump(exclude_unset=True, mode="json"),
    )
    return proj


# ------------------------------------------------------------------ invoices


def list_invoices(
    db: Session,
    ctx: TenantContext,
    status: str | None = None,
    request_id: uuid.UUID | None = None,
) -> list[Invoice]:
    if not ctx.has_any_scope(Perm.FINANCE_VIEW_REPORTS) and not ctx.has_any_scope(
        Perm.FINANCE_MANAGE_POLICIES
    ):
        raise Forbidden("Missing permission to view invoices", code="permission_denied")
    stmt = select(Invoice).where(Invoice.organization_id == ctx.org_id)
    if status:
        stmt = stmt.where(Invoice.status == status)
    if request_id:
        stmt = stmt.where(Invoice.request_id == request_id)
    return list(
        db.scalars(stmt.order_by(Invoice.issue_date.desc(), Invoice.created_at.desc())).all()
    )


def create_invoice(db: Session, ctx: TenantContext, body: InvoiceCreate) -> Invoice:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    if body.request_id is not None:
        req = db.scalar(
            select(ExpenseRequest).where(
                ExpenseRequest.organization_id == ctx.org_id,
                ExpenseRequest.id == body.request_id,
            )
        )
        if req is None:
            raise NotFound("Linked expense request not found")
    if body.cost_center_id is not None:
        require_cost_center(db, ctx.org_id, body.cost_center_id)
    if body.project_id is not None:
        require_project(db, ctx.org_id, body.project_id)
    inv = Invoice(
        organization_id=ctx.org_id,
        created_by_user_id=ctx.user_id,
        **body.model_dump(),
    )
    db.add(inv)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict(
            "Invoice number already exists for this vendor", code="invoice_duplicate"
        ) from None
    _audit(
        db,
        ctx,
        "finance.invoice_created",
        "finance_invoice",
        inv.id,
        {"vendor": inv.vendor_name, "invoice_number": inv.invoice_number},
    )
    return inv


def transition_invoice(
    db: Session, ctx: TenantContext, invoice_id: uuid.UUID, body: InvoiceTransitionIn
) -> Invoice:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    inv = db.scalar(
        select(Invoice)
        .where(Invoice.organization_id == ctx.org_id, Invoice.id == invoice_id)
        .with_for_update()
    )
    if inv is None:
        raise NotFound("Invoice not found")
    if body.status not in INVOICE_TRANSITIONS[inv.status]:
        raise InvalidState(
            f"Invoice cannot transition from {inv.status} to {body.status}",
            code="invalid_invoice_transition",
        )
    old = inv.status
    inv.status = body.status
    if body.notes is not None:
        inv.notes = body.notes
    db.flush()
    _audit(
        db,
        ctx,
        "finance.invoice_transitioned",
        "finance_invoice",
        inv.id,
        {"from": old, "to": inv.status},
    )
    return inv


def reconcile_invoice(db: Session, ctx: TenantContext, invoice_id: uuid.UUID) -> Invoice:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    inv = db.scalar(
        select(Invoice)
        .where(Invoice.organization_id == ctx.org_id, Invoice.id == invoice_id)
        .with_for_update()
    )
    if inv is None:
        raise NotFound("Invoice not found")
    if inv.status != "PAID":
        raise InvalidState("Only PAID invoices can be reconciled", code="invoice_not_paid")
    if inv.reconciled_at is not None:
        return inv
    inv.reconciled_at = datetime.now(UTC)
    inv.reconciled_by_user_id = ctx.user_id
    db.flush()
    _audit(db, ctx, "finance.invoice_reconciled", "finance_invoice", inv.id, {})
    return inv


# ------------------------------------------------------------------ reconciliation & payouts


def reconcile_expense_record(
    db: Session, ctx: TenantContext, expense_id: uuid.UUID, body: ReconcileIn
) -> ExpenseRecord:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    rec = db.scalar(
        select(ExpenseRecord)
        .where(ExpenseRecord.organization_id == ctx.org_id, ExpenseRecord.id == expense_id)
        .with_for_update()
    )
    if rec is None:
        raise NotFound("Expense record not found")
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
    _audit(
        db,
        ctx,
        "finance.expense_reconciled",
        "expense_record",
        rec.id,
        {"status": body.status, "ref": body.reconciliation_ref},
    )
    return rec


def update_request_payout(
    db: Session, ctx: TenantContext, request_id: uuid.UUID, body: PayoutIn
) -> ExpenseRequest:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    req = db.scalar(
        select(ExpenseRequest)
        .where(ExpenseRequest.organization_id == ctx.org_id, ExpenseRequest.id == request_id)
        .with_for_update()
    )
    if req is None:
        raise NotFound("Expense request not found")
    if req.status not in ("APPROVED", "COMPLETED"):
        raise InvalidState(
            "Only APPROVED or COMPLETED requests can update payout/reconciliation status"
        )
    if (
        body.payout_status == "RECONCILED"
        and req.payout_status == "UNPAID"
        and req.kind == "REIMBURSEMENT"
    ):
        raise InvalidState("Reimbursement must be marked PAID before RECONCILED")
    if req.payout_status == "RECONCILED":
        if body.payout_status != "RECONCILED" or body.reconciliation_ref != req.reconciliation_ref:
            raise InvalidState("Cannot replace a completed payout reconciliation")
        return req
    if req.payout_status == body.payout_status:
        return req
    req.payout_status = body.payout_status
    if body.payout_status == "RECONCILED":
        req.reconciled_at = datetime.now(UTC)
        req.reconciled_by_user_id = ctx.user_id
        req.reconciliation_ref = body.reconciliation_ref
    db.flush()
    _audit(
        db,
        ctx,
        "finance.payout_updated",
        "finance_request",
        req.id,
        {"payout_status": body.payout_status, "ref": body.reconciliation_ref},
    )
    return req


# ------------------------------------------------------------------ historical exchange rates


def list_exchange_rates(
    db: Session,
    ctx: TenantContext,
    base_currency: str | None = None,
    quote_currency: str | None = None,
) -> list[ExchangeRate]:
    stmt = select(ExchangeRate).where(ExchangeRate.organization_id == ctx.org_id)
    if base_currency:
        stmt = stmt.where(ExchangeRate.base_currency == base_currency.upper())
    if quote_currency:
        stmt = stmt.where(ExchangeRate.quote_currency == quote_currency.upper())
    return list(
        db.scalars(
            stmt.order_by(
                ExchangeRate.effective_date.desc(),
                ExchangeRate.base_currency,
                ExchangeRate.quote_currency,
            )
        ).all()
    )


def create_exchange_rate(db: Session, ctx: TenantContext, body: ExchangeRateCreate) -> ExchangeRate:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    fx = ExchangeRate(
        organization_id=ctx.org_id,
        created_by_user_id=ctx.user_id,
        **body.model_dump(),
    )
    db.add(fx)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict(
            "Exchange rate already recorded for this pair and date", code="exchange_rate_exists"
        ) from None
    _audit(
        db,
        ctx,
        "finance.exchange_rate_recorded",
        "exchange_rate",
        fx.id,
        {
            "pair": f"{fx.base_currency}/{fx.quote_currency}",
            "rate": str(fx.rate),
            "effective_date": fx.effective_date.isoformat(),
        },
    )
    return fx


def convert_currency(
    db: Session, ctx: TenantContext, body: CurrencyConvertIn
) -> CurrencyConvertOut:
    """Convert a historical major-unit FX quote, rounded in target minor units (FN-12)."""
    if body.from_currency == body.to_currency:
        return CurrencyConvertOut(
            amount_minor=body.amount_minor,
            from_currency=body.from_currency,
            to_currency=body.to_currency,
            on_date=body.on_date,
            rate="1.00000000",
            rate_effective_date=body.on_date,
            converted_minor=body.amount_minor,
            source="IDENTITY",
        )
    fx = db.scalar(
        select(ExchangeRate)
        .where(
            ExchangeRate.organization_id == ctx.org_id,
            ExchangeRate.base_currency == body.from_currency,
            ExchangeRate.quote_currency == body.to_currency,
            ExchangeRate.effective_date <= body.on_date,
        )
        .order_by(ExchangeRate.effective_date.desc())
        .limit(1)
    )
    if fx is None:
        raise NotFound(
            f"No historical exchange rate for {body.from_currency}/{body.to_currency} "
            f"on or before {body.on_date}"
        )
    # A rate quotes major units; round once, in the target currency's minor units.
    with localcontext() as decimal_ctx:
        decimal_ctx.prec = 40  # amount and stored rate digits, plus margin
        minor = (Decimal(body.amount_minor) * fx.rate).scaleb(
            exponent(body.to_currency) - exponent(body.from_currency)
        )
        converted = int(minor.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return CurrencyConvertOut(
        amount_minor=body.amount_minor,
        from_currency=body.from_currency,
        to_currency=body.to_currency,
        on_date=body.on_date,
        rate=f"{fx.rate:.8f}",
        rate_effective_date=fx.effective_date,
        converted_minor=converted,
        source=fx.source,
    )


# ------------------------------------------------------------------ persisted tax snapshot (D-038)


def apply_tax_to_request(
    db: Session, ctx: TenantContext, request_id: uuid.UUID, body: ApplyTaxIn
) -> ExpenseRequest:
    """Calculate deterministic tax and persist immutable calculation snapshot on request."""
    req = db.scalar(
        select(ExpenseRequest)
        .where(ExpenseRequest.organization_id == ctx.org_id, ExpenseRequest.id == request_id)
        .with_for_update()
    )
    if req is None:
        raise NotFound("Expense request not found")
    if req.requester_user_id != ctx.user_id and not ctx.has_org_wide(Perm.FINANCE_MANAGE_POLICIES):
        raise Forbidden("Only the requester or finance admin can attach a tax calculation")
    if req.status in ("COMPLETED", "CANCELLED"):
        raise InvalidState(f"Cannot attach tax to a {req.status} request")
    base_minor = req.approved_amount_minor or req.estimated_amount_minor
    calc = service.calculate_tax(
        db,
        ctx,
        TaxCalculateIn(
            country_code=body.country_code,
            regime=body.regime,
            amount_minor=base_minor,
            currency=req.currency,
            on_date=body.on_date or req.expected_on,
            official_filing=body.official_filing,
        ),
    )
    req.tax_rule_id = calc["rule_id"]
    req.tax_rule_version = calc["version"]
    req.tax_rate_percent = Decimal(calc["rate_percent"])
    req.tax_amount_minor = calc["tax_minor"]
    req.tax_is_verified_legal = calc["is_verified_legal"]
    req.tax_snapshot = {
        "rule_id": str(calc["rule_id"]),
        "version": calc["version"],
        "country_code": calc["country_code"],
        "regime": calc["regime"],
        "effective_from": calc["effective_from"].isoformat(),
        "effective_to": calc["effective_to"].isoformat() if calc["effective_to"] else None,
        "rate_percent": calc["rate_percent"],
        "fixed_fee_minor": calc["fixed_fee_minor"],
        "taxable_minor": calc["taxable_minor"],
        "tax_minor": calc["tax_minor"],
        "total_minor": calc["total_minor"],
        "currency": calc["currency"],
        "is_verified_legal": calc["is_verified_legal"],
        "unverified_warning": calc["unverified_warning"],
        "calculated_at": datetime.now(UTC).isoformat(),
    }
    db.flush()
    _audit(
        db,
        ctx,
        "finance.tax_applied",
        "finance_request",
        req.id,
        {
            "rule_id": str(calc["rule_id"]),
            "version": calc["version"],
            "tax_minor": calc["tax_minor"],
            "is_verified_legal": calc["is_verified_legal"],
        },
    )
    return req
