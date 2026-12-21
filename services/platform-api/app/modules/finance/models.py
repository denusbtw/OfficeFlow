"""Finance tables. Money is always (amount_minor BIGINT, currency CHAR(3)); amounts
of different currencies are never added together."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, created_at_col, uuid_pk

REQUEST_STATUSES = (
    "DRAFT",
    "PENDING_APPROVAL",
    "PARTIALLY_APPROVED",
    "APPROVED",
    "REJECTED",
    "CANCELLED",
    "COMPLETED",
)
CURRENCY_CHECK = "currency ~ '^[A-Z]{3}$'"


def _in(col, values):
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


def _dept_fk(table):
    return ForeignKeyConstraint(
        ["organization_id", "department_id"],
        ["core.departments.organization_id", "core.departments.id"],
        name=f"fk_{table}_department",
    )


def _cat_fk(table):
    return ForeignKeyConstraint(
        ["organization_id", "category_id"],
        ["finance.categories.organization_id", "finance.categories.id"],
        name=f"fk_{table}_category",
    )


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_categories_org_id"),
        UniqueConstraint("organization_id", "name", name="uq_categories_org_name"),
        {"schema": "finance"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = created_at_col()


class ApprovalPolicy(Base):
    """Matches requests by currency + amount band [min, max) + optional category
    and department. The matching policy with the highest priority wins."""

    __tablename__ = "approval_policies"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_approval_policies_org_id"),
        UniqueConstraint("organization_id", "priority", name="uq_approval_policies_priority"),
        _dept_fk("approval_policies"),
        _cat_fk("approval_policies"),
        CheckConstraint(CURRENCY_CHECK, name="currency"),
        CheckConstraint("min_amount_minor >= 0", name="min_amount"),
        CheckConstraint(
            "max_amount_minor IS NULL OR max_amount_minor > min_amount_minor", name="amount_band"
        ),
        {"schema": "finance"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    min_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    max_amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    category_id: Mapped[uuid.UUID | None] = mapped_column()
    department_id: Mapped[uuid.UUID | None] = mapped_column()
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = created_at_col()


class ApprovalPolicyStep(Base):
    __tablename__ = "approval_policy_steps"
    __table_args__ = (
        UniqueConstraint("policy_id", "position", name="uq_approval_policy_steps_position"),
        CheckConstraint("scope IN ('ORGANIZATION','REQUEST_DEPARTMENT')", name="scope"),
        {"schema": "finance"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    policy_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("finance.approval_policies.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(40), nullable=False)
    scope: Mapped[str] = mapped_column(String(20), nullable=False)


class Budget(Base):
    __tablename__ = "budgets"
    __table_args__ = (
        _dept_fk("budgets"),
        _cat_fk("budgets"),
        CheckConstraint(CURRENCY_CHECK, name="currency"),
        CheckConstraint("limit_minor > 0", name="limit"),
        CheckConstraint("period_end > period_start", name="period"),
        Index(
            "uq_budgets_scope",
            "organization_id",
            "department_id",
            "category_id",
            "currency",
            "period_start",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        {"schema": "finance"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    department_id: Mapped[uuid.UUID | None] = mapped_column()  # NULL = any department
    category_id: Mapped[uuid.UUID | None] = mapped_column()  # NULL = any category
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)  # exclusive
    limit_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = created_at_col()


class ExpenseRequest(Base):
    __tablename__ = "expense_requests"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_expense_requests_org_id"),
        _dept_fk("expense_requests"),
        _cat_fk("expense_requests"),
        ForeignKeyConstraint(
            ["organization_id", "event_id"],
            ["events.events.organization_id", "events.events.id"],
            name="fk_expense_requests_event",
        ),
        CheckConstraint(CURRENCY_CHECK, name="currency"),
        CheckConstraint("estimated_amount_minor > 0", name="estimated"),
        CheckConstraint(
            "approved_amount_minor IS NULL OR approved_amount_minor > 0", name="approved"
        ),
        CheckConstraint(_in("status", REQUEST_STATUSES), name="status"),
        CheckConstraint("kind IN ('PURCHASE','REIMBURSEMENT')", name="kind"),
        Index("ix_expense_requests_org_status", "organization_id", "status"),
        Index("ix_expense_requests_org_date", "organization_id", "expected_on"),
        {"schema": "finance"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    requester_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    department_id: Mapped[uuid.UUID | None] = mapped_column()
    category_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    event_id: Mapped[uuid.UUID | None] = mapped_column()
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="PURCHASE")
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    estimated_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    approved_amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    expected_on: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="DRAFT")
    status_reason: Mapped[str | None] = mapped_column(String(500))
    policy_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("finance.approval_policies.id"))
    approval_round: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = created_at_col()

    __mapper_args__ = {"version_id_col": version}


class ApprovalStep(Base):
    """Per-request snapshot of the policy steps, one set per approval round, so a
    policy change never alters requests already in flight."""

    __tablename__ = "approval_steps"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "request_id"],
            ["finance.expense_requests.organization_id", "finance.expense_requests.id"],
            ondelete="CASCADE",
            name="fk_approval_steps_request",
        ),
        UniqueConstraint("request_id", "round", "position", name="uq_approval_steps_position"),
        CheckConstraint(
            "status IN ('WAITING','PENDING','APPROVED','REJECTED','SKIPPED')", name="status"
        ),
        CheckConstraint("scope IN ('ORGANIZATION','REQUEST_DEPARTMENT')", name="scope"),
        {"schema": "finance"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    request_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(40), nullable=False)
    scope: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("identity.users.id"))
    on_behalf_of_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("identity.users.id"))
    comment: Mapped[str | None] = mapped_column(String(500))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Delegation(Base):
    """delegator's approval authority is exercisable by delegate in [starts_at, ends_at)."""

    __tablename__ = "delegations"
    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="period"),
        CheckConstraint("delegator_user_id <> delegate_user_id", name="not_self"),
        Index("ix_delegations_delegate", "organization_id", "delegate_user_id"),
        {"schema": "finance"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    delegator_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    delegate_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()


class ExpenseRecord(Base):
    """Actual spending against an approved request. Not a payment: OfficeFlow
    records that money was spent, it does not move money."""

    __tablename__ = "expense_records"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "request_id"],
            ["finance.expense_requests.organization_id", "finance.expense_requests.id"],
            name="fk_expense_records_request",
        ),
        CheckConstraint("amount_minor > 0", name="amount"),
        CheckConstraint(CURRENCY_CHECK, name="currency"),
        Index(
            "uq_expense_records_external_ref",
            "organization_id",
            "external_ref",
            unique=True,
            postgresql_where=text("external_ref IS NOT NULL"),
        ),
        {"schema": "finance"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    request_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    incurred_on: Mapped[date] = mapped_column(Date, nullable=False)
    note: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    # Invoice/receipt number: unique per organization, so a re-sent integration
    # message cannot record the same expense twice.
    external_ref: Mapped[str | None] = mapped_column(String(120))
    receipt_ref: Mapped[str | None] = mapped_column(String(300))
    receipt_hash: Mapped[str | None] = mapped_column(String(128))
    recorded_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    created_at: Mapped[datetime] = created_at_col()


class ExpenseAdjustment(Base):
    """Corrective adjustment or refund against an expense request while keeping
    original ExpenseRecord rows immutable."""

    __tablename__ = "expense_adjustments"
    __table_args__ = (
        Index(
            "uq_expense_adjustments_external_ref",
            "organization_id",
            "external_ref",
            unique=True,
            postgresql_where=text("external_ref IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ["organization_id", "request_id"],
            ["finance.expense_requests.organization_id", "finance.expense_requests.id"],
            name="fk_expense_adjustments_request",
        ),
        CheckConstraint("kind IN ('ADJUSTMENT','REFUND')", name="kind"),
        CheckConstraint("amount_minor <> 0", name="nonzero_amount"),
        CheckConstraint("kind <> 'REFUND' OR amount_minor < 0", name="refund_negative"),
        CheckConstraint(CURRENCY_CHECK, name="currency"),
        Index("ix_expense_adjustments_request", "organization_id", "request_id"),
        {"schema": "finance"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    request_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    expense_record_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("finance.expense_records.id")
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    external_ref: Mapped[str | None] = mapped_column(String(120))
    recorded_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    created_at: Mapped[datetime] = created_at_col()


class TaxRule(Base):
    """Versioned, effective-dated tax rule adapter with exact Decimal rates."""

    __tablename__ = "tax_rules"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "country_code", "regime", "version", name="uq_tax_rules_version"
        ),
        CheckConstraint("country_code ~ '^[A-Z]{2}$'", name="country_code"),
        CheckConstraint(CURRENCY_CHECK, name="currency"),
        CheckConstraint("rate_percent >= 0 AND rate_percent <= 100", name="rate_percent"),
        CheckConstraint("fixed_fee_minor >= 0", name="fixed_fee"),
        CheckConstraint("effective_to IS NULL OR effective_to > effective_from", name="period"),
        Index("ix_tax_rules_lookup", "organization_id", "country_code", "regime", "effective_from"),
        {"schema": "finance"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    country_code: Mapped[str] = mapped_column(String(2), nullable=False)
    regime: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(Date)
    rate_percent: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=False)
    fixed_fee_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    is_verified_legal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    legal_source: Mapped[str | None] = mapped_column(String(500))
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    created_at: Mapped[datetime] = created_at_col()
