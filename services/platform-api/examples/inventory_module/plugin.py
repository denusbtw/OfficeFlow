"""Standalone third-party OfficeFlow plugin: Asset Checkout & Equipment Inventory.

Lives completely outside `app/core` and `app/modules`, demonstrating zero-core-edit
extensibility via `OFFICEFLOW_EXTRA_MODULES=examples.inventory_module.plugin` or
the `officeflow.modules` Python entry point group.
"""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text, UniqueConstraint, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core import audit, domain_events, outbox
from app.core.context import DbSession, TenantContext
from app.core.db import Base, created_at_col, uuid_pk
from app.core.errors import Conflict, InvalidState, NotFound
from app.core.modules import (
    AccessContract,
    AiTool,
    Compatibility,
    EventContract,
    FormField,
    FrontendRoute,
    HealthReport,
    LifecycleHooks,
    ModuleSpec,
    Operations,
    RowAction,
    require_enabled,
)
from app.core.permissions import Role
from app.core.schemas import Out, Strict

MODULE_ID = "inventory"
PERM_VIEW = "inventory.view"
PERM_MANAGE = "inventory.manage"
PERM_CHECKOUT = "inventory.checkout"
EV_CHECKED_OUT = "inventory.item_checked_out"
EV_RETURNED = "inventory.item_returned"


class InventorySettings(BaseModel):
    model_config = {"extra": "forbid"}
    max_items_per_user: int = Field(5, ge=1, le=100)
    auto_return_on_offboarding: bool = True


class InventoryItem(Base):
    __tablename__ = "inventory_items"
    __table_args__ = (
        UniqueConstraint("organization_id", "asset_tag", name="uq_inventory_items_org_tag"),
        CheckConstraint("status IN ('AVAILABLE','CHECKED_OUT','RETIRED')", name="status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False, index=True
    )
    asset_tag: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="equipment")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="AVAILABLE")
    checked_out_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("identity.users.id")
    )
    checked_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = created_at_col()


class ItemCreate(Strict):
    asset_tag: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    category: str = Field("equipment", min_length=1, max_length=64)
    notes: str = Field("", max_length=2000)


class ItemOut(Out):
    id: uuid.UUID
    asset_tag: str
    name: str
    category: str
    status: str
    checked_out_by_user_id: uuid.UUID | None
    checked_out_at: datetime | None
    notes: str
    created_at: datetime


def ensure_tables(bind) -> None:
    """Create plugin-owned tables without touching Core migrations."""
    InventoryItem.__table__.create(bind=bind, checkfirst=True)


def health_check(db: Session, org_id: uuid.UUID) -> HealthReport:
    from sqlalchemy import func

    total = (
        db.scalar(
            select(func.count())
            .select_from(InventoryItem)
            .where(InventoryItem.organization_id == org_id)
        )
        or 0
    )
    return HealthReport(metrics={"items": int(total)})


def on_member_deactivated(db: Session, payload: dict) -> None:
    """Offboarding hook: auto-return/flag items checked out by a deactivated member."""
    org_id = payload["organization_id"]
    uid = payload["user_id"]
    items = db.scalars(
        select(InventoryItem)
        .where(
            InventoryItem.organization_id == org_id,
            InventoryItem.checked_out_by_user_id == uid,
            InventoryItem.status == "CHECKED_OUT",
        )
        .with_for_update()
    ).all()
    for item in items:
        item.status = "AVAILABLE"
        item.checked_out_by_user_id = None
        item.checked_out_at = None
        item.notes = (
            item.notes + "\n" if item.notes else ""
        ) + "Auto-returned on member offboarding"
        audit.record(
            db,
            action="inventory.offboarding_returned",
            entity_type="inventory_item",
            entity_id=item.id,
            organization_id=org_id,
            actor_user_id=payload.get("actor_user_id"),
            correlation_id=payload.get("correlation_id"),
            data={"previous_holder": str(uid), "asset_tag": item.asset_tag},
        )
        outbox.emit(
            db,
            organization_id=org_id,
            event_type=EV_RETURNED,
            payload={"item_id": str(item.id), "asset_tag": item.asset_tag, "reason": "offboarding"},
            correlation_id=payload.get("correlation_id"),
        )
    if items:
        db.flush()


def build_router() -> APIRouter:
    Ctx = Annotated[TenantContext, Depends(require_enabled(MODULE_ID))]
    r = APIRouter(prefix="/inventory", tags=["inventory"])

    @r.get("/items", response_model=list[ItemOut])
    def list_items(ctx: Ctx, db: DbSession, status: str | None = None):
        ctx.require(PERM_VIEW)
        stmt = select(InventoryItem).where(InventoryItem.organization_id == ctx.org_id)
        if status:
            stmt = stmt.where(InventoryItem.status == status)
        return db.scalars(stmt.order_by(InventoryItem.asset_tag)).all()

    @r.post("/items", status_code=201, response_model=ItemOut)
    def create_item(body: ItemCreate, ctx: Ctx, db: DbSession):
        ctx.require(PERM_MANAGE)
        item = InventoryItem(organization_id=ctx.org_id, **body.model_dump())
        db.add(item)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise Conflict("Asset tag already exists", code="asset_tag_exists") from None
        audit.record(
            db,
            action="inventory.item_created",
            entity_type="inventory_item",
            entity_id=item.id,
            organization_id=ctx.org_id,
            actor_user_id=ctx.user_id,
            correlation_id=ctx.correlation_id,
            data={"asset_tag": item.asset_tag},
        )
        db.commit()
        return item

    @r.post("/items/{item_id}/checkout", response_model=ItemOut)
    def checkout_item(item_id: uuid.UUID, ctx: Ctx, db: DbSession):
        ctx.require(PERM_CHECKOUT)
        item = db.scalar(
            select(InventoryItem)
            .where(InventoryItem.organization_id == ctx.org_id, InventoryItem.id == item_id)
            .with_for_update()
        )
        if item is None:
            raise NotFound("Inventory item not found")
        if item.status != "AVAILABLE":
            raise InvalidState(f"Item in status {item.status} cannot be checked out")
        item.status = "CHECKED_OUT"
        item.checked_out_by_user_id = ctx.user_id
        item.checked_out_at = datetime.now(UTC)
        db.flush()
        payload = {
            "item_id": str(item.id),
            "user_id": str(ctx.user_id),
            "asset_tag": item.asset_tag,
        }
        domain_events.publish(db, EV_CHECKED_OUT, {"organization_id": ctx.org_id, **payload})
        outbox.emit(
            db,
            organization_id=ctx.org_id,
            event_type=EV_CHECKED_OUT,
            payload=payload,
            correlation_id=ctx.correlation_id,
        )
        audit.record(
            db,
            action="inventory.item_checked_out",
            entity_type="inventory_item",
            entity_id=item.id,
            organization_id=ctx.org_id,
            actor_user_id=ctx.user_id,
            correlation_id=ctx.correlation_id,
            data={"asset_tag": item.asset_tag},
        )
        db.commit()
        return item

    @r.post("/items/{item_id}/return", response_model=ItemOut)
    def return_item(item_id: uuid.UUID, ctx: Ctx, db: DbSession):
        ctx.require(PERM_CHECKOUT)
        item = db.scalar(
            select(InventoryItem)
            .where(InventoryItem.organization_id == ctx.org_id, InventoryItem.id == item_id)
            .with_for_update()
        )
        if item is None:
            raise NotFound("Inventory item not found")
        if item.status != "CHECKED_OUT":
            raise InvalidState("Item is not checked out")
        if item.checked_out_by_user_id != ctx.user_id and not ctx.has(PERM_MANAGE):
            raise Conflict("Only the borrower or an inventory manager can return this item")
        item.status = "AVAILABLE"
        item.checked_out_by_user_id = None
        item.checked_out_at = None
        db.flush()
        payload = {
            "item_id": str(item.id),
            "user_id": str(ctx.user_id),
            "asset_tag": item.asset_tag,
        }
        domain_events.publish(db, EV_RETURNED, {"organization_id": ctx.org_id, **payload})
        outbox.emit(
            db,
            organization_id=ctx.org_id,
            event_type=EV_RETURNED,
            payload=payload,
            correlation_id=ctx.correlation_id,
        )
        audit.record(
            db,
            action="inventory.item_returned",
            entity_type="inventory_item",
            entity_id=item.id,
            organization_id=ctx.org_id,
            actor_user_id=ctx.user_id,
            correlation_id=ctx.correlation_id,
            data={"asset_tag": item.asset_tag},
        )
        db.commit()
        return item

    return r


SPEC = ModuleSpec(
    id=MODULE_ID,
    version="1.0.0",
    description="Standalone equipment & asset inventory checkout plugin",
    router_factory=build_router,
    capabilities=("asset_tracking", "checkout_return", "offboarding_return"),
    settings_model=InventorySettings,
    compatibility=Compatibility(core_api=">=1.0.0,<2.0.0"),
    access=AccessContract(
        permissions=frozenset({PERM_VIEW, PERM_MANAGE, PERM_CHECKOUT}),
        default_role_grants={
            Role.OFFICE_MANAGER: frozenset({PERM_VIEW, PERM_MANAGE, PERM_CHECKOUT}),
            Role.EMPLOYEE: frozenset({PERM_VIEW, PERM_CHECKOUT}),
            Role.DEPARTMENT_MANAGER: frozenset({PERM_VIEW, PERM_CHECKOUT}),
        },
        forbidden_token_scopes=frozenset({PERM_MANAGE}),
    ),
    events=EventContract(
        emits=(EV_CHECKED_OUT, EV_RETURNED),
    ),
    frontend_routes=(
        FrontendRoute(
            path="/inventory",
            label="Inventory",
            label_uk="Інвентар",
            icon="box",
            required_permission=PERM_VIEW,
            api_list_path="inventory/items",
            api_create_path="inventory/items",
            create_permission=PERM_MANAGE,
            columns=(
                "asset_tag",
                "name",
                "category",
                "status",
            ),
            create_fields=(
                FormField(
                    name="asset_tag",
                    label="Asset tag",
                    required=True,
                ),
                FormField(
                    name="name",
                    label="Name",
                    required=True,
                ),
                FormField(
                    name="category",
                    label="Category",
                ),
                FormField(
                    name="notes",
                    label="Notes",
                ),
            ),
            row_actions=(
                RowAction(
                    label="Check out",
                    method="POST",
                    path_template="inventory/items/{id}/checkout",
                    when_status="AVAILABLE",
                    required_permission=PERM_CHECKOUT,
                ),
                RowAction(
                    label="Return",
                    method="POST",
                    path_template="inventory/items/{id}/return",
                    when_status="CHECKED_OUT",
                    required_permission=PERM_CHECKOUT,
                ),
            ),
        ),
    ),
    ai_tools=(
        AiTool(
            name="list_inventory_items",
            description="List office inventory equipment and checkout status",
            method="GET",
            path="/api/v1/inventory/items",
            side_effect="read",
            required_permission=PERM_VIEW,
        ),
    ),
    operations=Operations(
        health_check=health_check,
    ),
    hooks=LifecycleHooks(
        migrate=ensure_tables,
        on_member_deactivated=on_member_deactivated,
    ),
)
