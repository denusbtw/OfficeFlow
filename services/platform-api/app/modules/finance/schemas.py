import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from app.core.permissions import Role
from app.core.schemas import Currency, Out, Strict

# Upper bound keeps sums far below BIGINT overflow.
MinorAmount = Field(gt=0, le=10**13)


class FinanceSettings(BaseModel):
    model_config = {"extra": "forbid"}
    allow_self_approval: bool = False
    distinct_approvers: bool = True
    enforce_budgets: bool = True
    reserve_pending: bool = False
    overspend_tolerance_percent: int = Field(0, ge=0, le=100)


class StepScope(StrEnum):
    ORGANIZATION = "ORGANIZATION"
    REQUEST_DEPARTMENT = "REQUEST_DEPARTMENT"


class RequestKind(StrEnum):
    PURCHASE = "PURCHASE"
    REIMBURSEMENT = "REIMBURSEMENT"


# ------------------------------------------------------------------ configuration


class CategoryCreate(Strict):
    name: str = Field(min_length=1, max_length=120)


class CategoryUpdate(Strict):
    name: str | None = Field(None, min_length=1, max_length=120)
    archived: bool | None = None


class CategoryOut(Out):
    id: uuid.UUID
    name: str
    archived: bool


class PolicyStepIn(Strict):
    role: Role
    scope: StepScope = StepScope.ORGANIZATION


class PolicyCreate(Strict):
    name: str = Field(min_length=1, max_length=200)
    priority: int = Field(ge=0, le=10_000)
    currency: Currency
    min_amount_minor: int = Field(0, ge=0, le=10**13)
    max_amount_minor: int | None = Field(None, gt=0, le=10**13)
    category_id: uuid.UUID | None = None
    department_id: uuid.UUID | None = None
    steps: list[PolicyStepIn] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def _band(self):
        if self.max_amount_minor is not None and self.max_amount_minor <= self.min_amount_minor:
            raise ValueError("max_amount_minor must be greater than min_amount_minor")
        return self


class PolicyUpdate(Strict):
    name: str | None = Field(None, min_length=1, max_length=200)
    active: bool | None = None


class PolicyStepOut(BaseModel):
    position: int
    role: str
    scope: str


class PolicyOut(BaseModel):
    id: uuid.UUID
    name: str
    priority: int
    currency: str
    min_amount_minor: int
    max_amount_minor: int | None
    category_id: uuid.UUID | None
    department_id: uuid.UUID | None
    active: bool
    version: int
    steps: list[PolicyStepOut]


class BudgetCreate(Strict):
    name: str = Field(min_length=1, max_length=200)
    department_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    cost_center_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    currency: Currency
    period_start: date
    period_end: date
    limit_minor: int = MinorAmount

    @model_validator(mode="after")
    def _period(self):
        if self.period_end <= self.period_start:
            raise ValueError("period_end must be after period_start")
        return self


class BudgetUpdate(Strict):
    name: str | None = Field(None, min_length=1, max_length=200)
    limit_minor: int | None = Field(None, gt=0, le=10**13)
    period_end: date | None = None


class BudgetOut(Out):
    id: uuid.UUID
    name: str
    department_id: uuid.UUID | None
    category_id: uuid.UUID | None
    cost_center_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    currency: str
    period_start: date
    period_end: date
    limit_minor: int


class BudgetUtilizationOut(BudgetOut):
    pending_minor: int = 0
    reserved_pending_minor: int = Field(
        default=0, description="Pending estimates deducted from available funds."
    )
    outstanding_minor: int = Field(
        default=0, description="Open commitments net of spending already recorded."
    )
    committed_minor: int  # Gross open commitments include amounts already spent.
    actual_minor: int
    used_minor: int  # Reserved pending + outstanding + actual.
    remaining_minor: int
    utilization_percent: float


class DelegationCreate(Strict):
    delegate_user_id: uuid.UUID
    starts_at: AwareDatetime
    ends_at: AwareDatetime

    @model_validator(mode="after")
    def _period(self):
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        return self


class DelegationOut(Out):
    id: uuid.UUID
    delegator_user_id: uuid.UUID
    delegate_user_id: uuid.UUID
    starts_at: datetime
    ends_at: datetime
    revoked_at: datetime | None


# ------------------------------------------------------------------ requests


class RequestCreate(Strict):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field("", max_length=10_000)
    kind: RequestKind = RequestKind.PURCHASE
    category_id: uuid.UUID
    department_id: uuid.UUID | None = None
    cost_center_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    event_id: uuid.UUID | None = None
    currency: Currency | None = None  # defaults to the organization currency
    estimated_amount_minor: int = MinorAmount
    expected_on: date


class RequestUpdate(Strict):
    title: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = Field(None, max_length=10_000)
    category_id: uuid.UUID | None = None
    cost_center_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    estimated_amount_minor: int | None = Field(None, gt=0, le=10**13)
    expected_on: date | None = None


class DecisionIn(Strict):
    comment: str | None = Field(None, max_length=500)
    approved_amount_minor: int | None = Field(None, gt=0, le=10**13)


class ReassignIn(Strict):
    role: Role = Role.ORG_ADMIN
    scope: StepScope = StepScope.ORGANIZATION
    reason: str = Field(min_length=1, max_length=500)


class RejectIn(Strict):
    comment: str = Field(min_length=1, max_length=500)


class StepOut(Out):
    id: uuid.UUID
    round: int
    position: int
    role: str
    scope: str
    status: str
    decided_by_user_id: uuid.UUID | None
    on_behalf_of_user_id: uuid.UUID | None
    comment: str | None
    decided_at: datetime | None


class ExpenseRecordIn(Strict):
    amount_minor: int = MinorAmount
    currency: Currency
    incurred_on: date
    note: str = Field("", max_length=500)
    external_ref: str | None = Field(None, min_length=1, max_length=120)
    receipt_ref: str | None = Field(None, min_length=1, max_length=300)
    receipt_hash: str | None = Field(None, min_length=1, max_length=128)


class ExpenseRecordOut(Out):
    id: uuid.UUID
    amount_minor: int
    currency: str
    incurred_on: date
    note: str
    external_ref: str | None
    receipt_ref: str | None = None
    receipt_hash: str | None = None
    reconciliation_status: str = "UNRECONCILED"
    reconciled_at: datetime | None = None
    reconciled_by_user_id: uuid.UUID | None = None
    reconciliation_ref: str | None = None
    recorded_by_user_id: uuid.UUID
    created_at: datetime


class AdjustmentCreate(Strict):
    kind: Literal["ADJUSTMENT", "REFUND"]
    amount_minor: int = Field(ge=-(10**13), le=10**13)
    currency: Currency
    reason: str = Field(min_length=1, max_length=500)
    expense_record_id: uuid.UUID | None = None
    external_ref: str | None = Field(None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def _nonzero(self):
        if self.amount_minor == 0:
            raise ValueError("amount_minor cannot be zero")
        return self


class AdjustmentOut(Out):
    id: uuid.UUID
    request_id: uuid.UUID
    expense_record_id: uuid.UUID | None
    kind: str
    amount_minor: int
    currency: str
    reason: str
    external_ref: str | None
    recorded_by_user_id: uuid.UUID
    created_at: datetime


class VarianceRow(BaseModel):
    request_id: uuid.UUID
    title: str
    currency: str
    status: str
    estimated_minor: int
    approved_minor: int
    actual_minor: int
    variance_minor: int
    variance_percent: float


class TaxRuleCreate(Strict):
    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    regime: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    name: str = Field(min_length=1, max_length=200)
    effective_from: date
    effective_to: date | None = None
    rate_percent: Decimal = Field(ge=Decimal("0"), le=Decimal("100"))
    fixed_fee_minor: int = Field(0, ge=0, le=10**12)
    currency: Currency
    is_verified_legal: bool = False
    legal_source: str | None = Field(None, max_length=500)

    @model_validator(mode="after")
    def _period(self):
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("effective_to must be after effective_from")
        return self


class TaxRuleOut(Out):
    id: uuid.UUID
    country_code: str
    regime: str
    name: str
    version: int
    effective_from: date
    effective_to: date | None
    rate_percent: Decimal
    fixed_fee_minor: int
    currency: str
    is_verified_legal: bool
    legal_source: str | None
    active: bool
    created_at: datetime


class TaxCalculateIn(Strict):
    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    regime: str = Field(min_length=1, max_length=64)
    amount_minor: int = MinorAmount
    currency: Currency
    on_date: date
    official_filing: bool = False


class TaxCalculateOut(BaseModel):
    rule_id: uuid.UUID
    version: int
    country_code: str
    regime: str
    effective_from: date
    effective_to: date | None
    rate_percent: str
    fixed_fee_minor: int
    taxable_minor: int
    tax_minor: int
    total_minor: int
    currency: str
    is_verified_legal: bool
    unverified_warning: str | None


class RequestOut(Out):
    id: uuid.UUID
    requester_user_id: uuid.UUID
    department_id: uuid.UUID | None
    category_id: uuid.UUID
    cost_center_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    event_id: uuid.UUID | None
    kind: str
    title: str
    description: str
    currency: str
    estimated_amount_minor: int
    approved_amount_minor: int | None
    actual_amount_minor: int
    expected_on: date
    status: str
    status_reason: str | None
    payout_status: str = "UNPAID"
    paid_out_minor: int | None = None
    owed_minor: int
    reconciled_at: datetime | None = None
    reconciled_by_user_id: uuid.UUID | None = None
    reconciliation_ref: str | None = None
    tax_rule_id: uuid.UUID | None = None
    tax_rule_version: int | None = None
    tax_rate_percent: Decimal | None = None
    tax_amount_minor: int | None = None
    tax_is_verified_legal: bool | None = None
    tax_snapshot: dict | None = None
    policy_id: uuid.UUID | None
    approval_round: int
    submitted_at: datetime | None
    decided_at: datetime | None
    version: int
    created_at: datetime
    steps: list[StepOut] = []


class CostCenterCreate(Strict):
    code: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_.-]+$")
    name: str = Field(min_length=1, max_length=200)
    department_id: uuid.UUID | None = None


class CostCenterUpdate(Strict):
    name: str | None = Field(None, min_length=1, max_length=200)
    department_id: uuid.UUID | None = None
    archived: bool | None = None


class CostCenterOut(Out):
    id: uuid.UUID
    code: str
    name: str
    department_id: uuid.UUID | None
    archived: bool
    created_at: datetime


class ProjectCreate(Strict):
    code: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_.-]+$")
    name: str = Field(min_length=1, max_length=200)
    cost_center_id: uuid.UUID | None = None
    budget_minor: int | None = Field(None, gt=0, le=10**13)
    currency: Currency | None = None


class ProjectUpdate(Strict):
    name: str | None = Field(None, min_length=1, max_length=200)
    cost_center_id: uuid.UUID | None = None
    budget_minor: int | None = Field(None, gt=0, le=10**13)
    status: Literal["ACTIVE", "ON_HOLD", "CLOSED"] | None = None
    archived: bool | None = None


class ProjectOut(Out):
    id: uuid.UUID
    code: str
    name: str
    cost_center_id: uuid.UUID | None
    budget_minor: int | None
    currency: str | None
    status: str
    archived: bool
    created_at: datetime


class InvoiceCreate(Strict):
    vendor_name: str = Field(min_length=1, max_length=200)
    invoice_number: str = Field(min_length=1, max_length=120)
    issue_date: date
    due_date: date | None = None
    amount_minor: int = MinorAmount
    currency: Currency
    request_id: uuid.UUID | None = None
    cost_center_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    document_ref: str | None = Field(None, max_length=500)
    notes: str = Field("", max_length=5000)

    @model_validator(mode="after")
    def _dates(self):
        if self.due_date is not None and self.due_date < self.issue_date:
            raise ValueError("due_date cannot be before issue_date")
        return self


class InvoiceTransitionIn(Strict):
    status: Literal["RECEIVED", "APPROVED", "PAID", "DISPUTED", "VOID"]
    notes: str | None = Field(None, max_length=1000)
    paid_on: date | None = Field(None, description="With PAID; today when left out")


class InvoiceOut(Out):
    id: uuid.UUID
    request_id: uuid.UUID | None
    cost_center_id: uuid.UUID | None
    project_id: uuid.UUID | None
    vendor_name: str
    invoice_number: str
    issue_date: date
    due_date: date | None
    amount_minor: int
    currency: str
    status: str
    document_ref: str | None
    reconciled_at: datetime | None
    reconciled_by_user_id: uuid.UUID | None
    notes: str
    created_by_user_id: uuid.UUID
    created_at: datetime


class ExchangeRateCreate(Strict):
    base_currency: Currency
    quote_currency: Currency
    rate: Decimal = Field(gt=Decimal("0"))
    effective_date: date
    source: str = Field("MANUAL", min_length=1, max_length=120)

    @model_validator(mode="after")
    def _distinct(self):
        if self.base_currency == self.quote_currency:
            raise ValueError("base_currency and quote_currency must differ")
        return self


class ExchangeRateOut(Out):
    id: uuid.UUID
    base_currency: str
    quote_currency: str
    rate: Decimal
    effective_date: date
    source: str
    created_at: datetime


class CurrencyConvertIn(Strict):
    amount_minor: int = MinorAmount
    from_currency: Currency
    to_currency: Currency
    on_date: date


class CurrencyConvertOut(BaseModel):
    amount_minor: int
    from_currency: str
    to_currency: str
    on_date: date
    rate: str
    rate_effective_date: date
    converted_minor: int
    source: str


class ReconcileIn(Strict):
    status: Literal["RECONCILED", "DISCREPANCY"] = "RECONCILED"
    reconciliation_ref: str = Field(min_length=1, max_length=120)


class PayoutIn(Strict):
    payout_status: Literal["PAID", "RECONCILED"]
    reconciliation_ref: str | None = Field(None, max_length=120)


class ApplyTaxIn(Strict):
    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    regime: str = Field(min_length=1, max_length=64)
    on_date: date | None = None
    official_filing: bool = False


class SummaryRow(BaseModel):
    key: str | None
    currency: str
    requests: int
    estimated_minor: int
    approved_minor: int
    actual_minor: int


class ApprovalStats(BaseModel):
    pending: int
    approved: int
    rejected: int
    cancelled: int
    avg_hours_to_decision: float | None
