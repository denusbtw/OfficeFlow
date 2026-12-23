import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, created_at_col, uuid_pk

SESSION_STATUSES = (
    "OPEN",
    "LOCKED",
    "PENDING_APPROVAL",
    "READY_FOR_SUBMISSION",
    "SUBMITTED",
    "COMPLETED",
    "CANCELLED",
)
GROUP_STATUSES = (
    "PENDING",
    "INELIGIBLE",
    "DROPPED",
    "SUBMITTED",
    "CONFIRMED",
    "DELIVERED",
    "PARTIALLY_DELIVERED",
    "FAILED",
    "REFUNDED",
)


def _in(col, values):
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


def _fk(local, table, name):
    return ForeignKeyConstraint(
        ["organization_id", local], [f"{table}.organization_id", f"{table}.id"], name=name
    )


class Vendor(Base):
    __tablename__ = "vendors"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_vendors_org_id"),
        UniqueConstraint("organization_id", "name", name="uq_vendors_org_name"),
        CheckConstraint(
            _in(
                "kind",
                (
                    "RESTAURANT",
                    "CAFETERIA",
                    "INTERNAL_KITCHEN",
                    "CORPORATE_CANTEEN",
                    "CATERING",
                    "OTHER",
                ),
            ),
            name="kind",
        ),
        CheckConstraint("integration IN ('MANUAL','SIMULATED')", name="integration"),
        CheckConstraint("status IN ('ACTIVE','INACTIVE')", name="status"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency"),
        CheckConstraint("min_order_minor >= 0 AND delivery_fee_minor >= 0", name="amounts"),
        {"schema": "food"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    min_order_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    delivery_fee_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # MANUAL: a person places the order and confirms it here.
    # SIMULATED: deterministic demo adapter confirms via the outbox. No real
    # provider integration exists.
    integration: Mapped[str] = mapped_column(String(20), nullable=False, default="MANUAL")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    created_at: Mapped[datetime] = created_at_col()


class MenuItem(Base):
    __tablename__ = "menu_items"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_menu_items_org_id"),
        UniqueConstraint("vendor_id", "name", name="uq_menu_items_vendor_name"),
        _fk("vendor_id", "food.vendors", "fk_menu_items_vendor"),
        CheckConstraint("price_minor > 0", name="price"),
        {"schema": "food"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    vendor_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    category: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    price_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    dietary_labels: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    allergens: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = created_at_col()


class FoodSession(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_food_sessions_org_id"),
        _fk("event_id", "events.events", "fk_food_sessions_event"),
        _fk("department_id", "core.departments", "fk_food_sessions_department"),
        _fk("finance_category_id", "finance.categories", "fk_food_sessions_category"),
        CheckConstraint(_in("status", SESSION_STATUSES), name="status"),
        CheckConstraint("vendor_policy IN ('SINGLE','MULTIPLE')", name="vendor_policy"),
        CheckConstraint("funding IN ('COMPANY','EMPLOYEE','MIXED')", name="funding"),
        CheckConstraint(
            "funding <> 'MIXED' OR company_allowance_minor IS NOT NULL", name="mixed_allowance"
        ),
        CheckConstraint(
            "threshold_percent IS NULL OR threshold_percent BETWEEN 1 AND 100", name="threshold"
        ),
        CheckConstraint("audience IN ('ORGANIZATION','DEPARTMENT')", name="audience"),
        CheckConstraint(
            "audience <> 'DEPARTMENT' OR department_id IS NOT NULL", name="department_audience"
        ),
        CheckConstraint(
            "delivery_at IS NULL OR delivery_at >= deadline_at", name="delivery_after_deadline"
        ),
        {"schema": "food"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    organizer_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    event_id: Mapped[uuid.UUID | None] = mapped_column()
    audience: Mapped[str] = mapped_column(String(20), nullable=False, default="ORGANIZATION")
    department_id: Mapped[uuid.UUID | None] = mapped_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    delivery_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    timezone: Mapped[str | None] = mapped_column(String(64))
    vendor_policy: Mapped[str] = mapped_column(String(20), nullable=False)
    funding: Mapped[str] = mapped_column(String(20), nullable=False)
    company_allowance_minor: Mapped[int | None] = mapped_column(BigInteger)
    threshold_percent: Mapped[int | None] = mapped_column(Integer)
    finance_category_id: Mapped[uuid.UUID | None] = mapped_column()
    finance_request_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("finance.expense_requests.id")
    )
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="OPEN")
    status_reason: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = created_at_col()


class SessionVendor(Base):
    __tablename__ = "session_vendors"
    __table_args__ = (
        _fk("vendor_id", "food.vendors", "fk_session_vendors_vendor"),
        _fk("session_id", "food.sessions", "fk_session_vendors_session"),
        {"schema": "food"},
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    session_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    vendor_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)


class OrderLine(Base):
    """One participant's own item. Prices are snapshotted when added."""

    __tablename__ = "order_lines"
    __table_args__ = (
        _fk("session_id", "food.sessions", "fk_order_lines_session"),
        _fk("menu_item_id", "food.menu_items", "fk_order_lines_item"),
        CheckConstraint("quantity BETWEEN 1 AND 50", name="quantity"),
        CheckConstraint("unit_price_minor > 0", name="unit_price"),
        CheckConstraint(
            "status IN ('ACTIVE','DROPPED','SUBSTITUTED','REFUNDED','REMOVED')", name="status"
        ),
        Index("ix_order_lines_session", "session_id", "user_id"),
        {"schema": "food"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    session_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), nullable=False)
    menu_item_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    vendor_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    note: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    dietary_note: Mapped[str] = mapped_column(
        String(300), nullable=False, default="", server_default=""
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    created_at: Mapped[datetime] = created_at_col()


class SharedItem(Base):
    __tablename__ = "shared_items"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_shared_items_org_id"),
        _fk("session_id", "food.sessions", "fk_shared_items_session"),
        _fk("menu_item_id", "food.menu_items", "fk_shared_items_item"),
        CheckConstraint("quantity BETWEEN 1 AND 50", name="quantity"),
        CheckConstraint("unit_price_minor > 0", name="unit_price"),
        CheckConstraint(
            "status IN ('ACTIVE','DROPPED','SUBSTITUTED','REFUNDED','REMOVED')", name="status"
        ),
        Index("ix_shared_items_session", "session_id"),
        {"schema": "food"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    session_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    menu_item_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    vendor_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    created_at: Mapped[datetime] = created_at_col()


class SharedItemShare(Base):
    __tablename__ = "shared_item_shares"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "shared_item_id"],
            ["food.shared_items.organization_id", "food.shared_items.id"],
            ondelete="CASCADE",
            name="fk_shares_item",
        ),
        CheckConstraint("weight BETWEEN 1 AND 100", name="weight"),
        {"schema": "food"},
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    shared_item_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), primary_key=True)
    weight: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class FulfillmentGroup(Base):
    """One independent order per vendor per session, created when the session locks."""

    __tablename__ = "fulfillment_groups"
    __table_args__ = (
        UniqueConstraint("session_id", "vendor_id", name="uq_fulfillment_groups_vendor"),
        _fk("session_id", "food.sessions", "fk_groups_session"),
        _fk("vendor_id", "food.vendors", "fk_groups_vendor"),
        CheckConstraint(_in("status", GROUP_STATUSES), name="status"),
        CheckConstraint("subtotal_minor >= 0 AND delivery_fee_minor >= 0", name="amounts"),
        CheckConstraint("refund_minor >= 0", name="refund"),
        CheckConstraint(
            "delivered_amount_minor IS NULL OR delivered_amount_minor >= 0",
            name="delivered_amount",
        ),
        {"schema": "food"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    session_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    vendor_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    ineligible_reasons: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    participants: Mapped[int] = mapped_column(Integer, nullable=False)
    subtotal_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    delivery_fee_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    delivered_amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    refund_minor: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    adjustments: Mapped[list[dict]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    external_ref: Mapped[str | None] = mapped_column(String(120))
    status_note: Mapped[str | None] = mapped_column(String(500))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
