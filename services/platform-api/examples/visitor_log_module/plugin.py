"""Standalone third-party OfficeFlow plugin: Office Visitor Log & Reception Check-In.

Demonstrates zero-core-edit extensibility with:
- Dedicated SQLAlchemy entity & idempotent schema migration hook
- Namespaced permissions & role grants
- REST API routes behind `require_enabled`
- Declarative frontend route & UI manifest metadata
- Declarative AI assistant tools
- Domain & outbox events
- Offboarding cleanup hook
- Module health check hook
"""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core import audit, domain_events, outbox
from app.core.context import DbSession, TenantContext
from app.core.db import Base, created_at_col, uuid_pk
from app.core.errors import InvalidState, NotFound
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
    ToolParameter,
    require_enabled,
)
from app.core.permissions import Role
from app.core.schemas import Out, Strict

MODULE_ID = "visitor_log"
PERM_VIEW = "visitor_log.view"
PERM_MANAGE = "visitor_log.manage"
PERM_CHECKIN = "visitor_log.checkin"
EV_CHECKED_IN = "visitor_log.visitor_checked_in"
EV_CHECKED_OUT = "visitor_log.visitor_checked_out"


class VisitorLogSettings(BaseModel):
    model_config = {"extra": "forbid"}
    require_badge_code: bool = False
    max_expected_per_host: int = Field(20, ge=1, le=500)


class VisitorEntry(Base):
    __tablename__ = "visitor_entries"
    __table_args__ = (
        CheckConstraint(
            "status IN ('EXPECTED','CHECKED_IN','CHECKED_OUT','CANCELLED')",
            name="status",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False, index=True
    )
    visitor_name: Mapped[str] = mapped_column(String(200), nullable=False)
    company: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    host_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), nullable=False)
    purpose: Mapped[str] = mapped_column(Text, nullable=False, default="")
    badge_code: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="EXPECTED")
    checked_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()


class VisitorCreate(Strict):
    visitor_name: str = Field(min_length=1, max_length=200)
    company: str = Field("", max_length=200)
    purpose: str = Field("", max_length=2000)
    badge_code: str | None = Field(None, max_length=64)


class VisitorOut(Out):
    id: uuid.UUID
    visitor_name: str
    company: str
    host_user_id: uuid.UUID
    purpose: str
    badge_code: str | None
    status: str
    checked_in_at: datetime | None
    checked_out_at: datetime | None
    created_at: datetime


def ensure_tables(bind) -> None:
    """Create plugin-owned table idempotently without modifying Core migrations."""
    VisitorEntry.__table__.create(bind=bind, checkfirst=True)


def health_check(db: Session, org_id: uuid.UUID) -> HealthReport:
    active_count = (
        db.scalar(
            select(func.count())
            .select_from(VisitorEntry)
            .where(
                VisitorEntry.organization_id == org_id,
                VisitorEntry.status == "CHECKED_IN",
            )
        )
        or 0
    )
    return HealthReport(metrics={"checked_in_visitors": int(active_count)})


def on_member_deactivated(db: Session, payload: dict) -> None:
    """Cancel EXPECTED visits hosted by a deactivated employee."""
    org_id = payload["organization_id"]
    uid = payload["user_id"]
    rows = db.scalars(
        select(VisitorEntry)
        .where(
            VisitorEntry.organization_id == org_id,
            VisitorEntry.host_user_id == uid,
            VisitorEntry.status == "EXPECTED",
        )
        .with_for_update()
    ).all()
    for row in rows:
        row.status = "CANCELLED"
        audit.record(
            db,
            action="visitor_log.offboarding_cancelled",
            entity_type="visitor_entry",
            entity_id=row.id,
            organization_id=org_id,
            actor_user_id=payload.get("actor_user_id"),
            correlation_id=payload.get("correlation_id"),
            data={"visitor_name": row.visitor_name},
        )
    if rows:
        db.flush()


def build_router() -> APIRouter:
    Ctx = Annotated[TenantContext, Depends(require_enabled(MODULE_ID))]
    r = APIRouter(prefix="/visitor-log", tags=["visitor_log"])

    @r.get("/entries", response_model=list[VisitorOut])
    def list_entries(ctx: Ctx, db: DbSession, status: str | None = None):
        ctx.require(PERM_VIEW)
        stmt = select(VisitorEntry).where(VisitorEntry.organization_id == ctx.org_id)
        if status:
            stmt = stmt.where(VisitorEntry.status == status)
        return list(db.scalars(stmt.order_by(VisitorEntry.created_at.desc())).all())

    @r.post("/entries", status_code=201, response_model=VisitorOut)
    def create_entry(body: VisitorCreate, ctx: Ctx, db: DbSession):
        ctx.require(PERM_MANAGE)
        entry = VisitorEntry(
            organization_id=ctx.org_id,
            host_user_id=ctx.user_id,
            **body.model_dump(),
        )
        db.add(entry)
        db.flush()
        audit.record(
            db,
            action="visitor_log.entry_created",
            entity_type="visitor_entry",
            entity_id=entry.id,
            organization_id=ctx.org_id,
            actor_user_id=ctx.user_id,
            correlation_id=ctx.correlation_id,
            data={"visitor_name": entry.visitor_name},
        )
        db.commit()
        return entry

    @r.post("/entries/{entry_id}/check-in", response_model=VisitorOut)
    def check_in_visitor(entry_id: uuid.UUID, ctx: Ctx, db: DbSession):
        ctx.require(PERM_CHECKIN)
        entry = db.scalar(
            select(VisitorEntry)
            .where(VisitorEntry.organization_id == ctx.org_id, VisitorEntry.id == entry_id)
            .with_for_update()
        )
        if entry is None:
            raise NotFound("Visitor entry not found")
        if entry.status != "EXPECTED":
            raise InvalidState(f"Visitor in status {entry.status} cannot check in")
        entry.status = "CHECKED_IN"
        entry.checked_in_at = datetime.now(UTC)
        db.flush()
        payload = {"entry_id": str(entry.id), "visitor_name": entry.visitor_name}
        domain_events.publish(db, EV_CHECKED_IN, {"organization_id": ctx.org_id, **payload})
        outbox.emit(
            db,
            organization_id=ctx.org_id,
            event_type=EV_CHECKED_IN,
            payload=payload,
            correlation_id=ctx.correlation_id,
        )
        audit.record(
            db,
            action="visitor_log.checked_in",
            entity_type="visitor_entry",
            entity_id=entry.id,
            organization_id=ctx.org_id,
            actor_user_id=ctx.user_id,
            correlation_id=ctx.correlation_id,
            data=payload,
        )
        db.commit()
        return entry

    @r.post("/entries/{entry_id}/check-out", response_model=VisitorOut)
    def check_out_visitor(entry_id: uuid.UUID, ctx: Ctx, db: DbSession):
        ctx.require(PERM_CHECKIN)
        entry = db.scalar(
            select(VisitorEntry)
            .where(VisitorEntry.organization_id == ctx.org_id, VisitorEntry.id == entry_id)
            .with_for_update()
        )
        if entry is None:
            raise NotFound("Visitor entry not found")
        if entry.status != "CHECKED_IN":
            raise InvalidState("Visitor is not checked in")
        entry.status = "CHECKED_OUT"
        entry.checked_out_at = datetime.now(UTC)
        db.flush()
        payload = {"entry_id": str(entry.id), "visitor_name": entry.visitor_name}
        domain_events.publish(db, EV_CHECKED_OUT, {"organization_id": ctx.org_id, **payload})
        outbox.emit(
            db,
            organization_id=ctx.org_id,
            event_type=EV_CHECKED_OUT,
            payload=payload,
            correlation_id=ctx.correlation_id,
        )
        db.commit()
        return entry

    return r


SPEC = ModuleSpec(
    id=MODULE_ID,
    version="1.0.0",
    description="Standalone office visitor log and reception check-in plugin",
    router_factory=build_router,
    capabilities=("visitor_registration", "reception_checkin", "offboarding_cleanup"),
    settings_model=VisitorLogSettings,
    compatibility=Compatibility(core_api=">=1.1.0,<2.0.0"),
    access=AccessContract(
        permissions=frozenset({PERM_VIEW, PERM_MANAGE, PERM_CHECKIN}),
        default_role_grants={
            Role.OFFICE_MANAGER: frozenset({PERM_VIEW, PERM_MANAGE, PERM_CHECKIN}),
            Role.EMPLOYEE: frozenset({PERM_VIEW, PERM_MANAGE}),
        },
        forbidden_token_scopes=frozenset({PERM_MANAGE}),
    ),
    events=EventContract(
        emits=(EV_CHECKED_IN, EV_CHECKED_OUT),
    ),
    frontend_routes=(
        FrontendRoute(
            path="/modules/visitor_log",
            label="Visitor Log",
            label_uk="Журнал відвідувачів",
            icon="users",
            required_permission=PERM_VIEW,
            api_list_path="visitor-log/entries",
            api_create_path="visitor-log/entries",
            create_permission=PERM_MANAGE,
            columns=(
                "visitor_name",
                "company",
                "purpose",
                "status",
            ),
            create_fields=(
                FormField(
                    name="visitor_name",
                    label="Visitor name",
                    required=True,
                ),
                FormField(
                    name="company",
                    label="Company",
                ),
                FormField(
                    name="purpose",
                    label="Purpose",
                ),
                FormField(
                    name="badge_code",
                    label="Badge code",
                ),
            ),
            row_actions=(
                RowAction(
                    label="Check in",
                    method="POST",
                    path_template="visitor-log/entries/{id}/check-in",
                    when_status="EXPECTED",
                    required_permission=PERM_CHECKIN,
                ),
                RowAction(
                    label="Check out",
                    method="POST",
                    path_template="visitor-log/entries/{id}/check-out",
                    when_status="CHECKED_IN",
                    required_permission=PERM_CHECKIN,
                ),
            ),
        ),
    ),
    ai_tools=(
        AiTool(
            name="list_visitors",
            description="List registered office visitors and their check-in status",
            method="GET",
            path="/api/v1/visitor-log/entries",
            side_effect="read",
            required_permission=PERM_VIEW,
        ),
        AiTool(
            name="register_visitor",
            description="Register an expected office visitor",
            method="POST",
            path="/api/v1/visitor-log/entries",
            side_effect="write",
            required_permission=PERM_MANAGE,
            parameters=(
                ToolParameter(name="visitor_name", description="Full name of the visitor"),
                ToolParameter(name="company", description="Their company", required=False),
                ToolParameter(name="purpose", description="Reason for the visit", required=False),
            ),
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
