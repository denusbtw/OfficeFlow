"""Cost centers and projects: what a request can be charged to."""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import audit
from app.core.context import TenantContext
from app.core.errors import Conflict, NotFound, UnprocessableEntity
from app.core.models import Department
from app.core.permissions import Perm
from app.modules.finance.models import CostCenter, Project
from app.modules.finance.schemas import (
    CostCenterCreate,
    CostCenterUpdate,
    ProjectCreate,
    ProjectUpdate,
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


def _check_department(db: Session, org_id: uuid.UUID, department_id: uuid.UUID) -> None:
    found = db.scalar(
        select(Department.id).where(
            Department.organization_id == org_id, Department.id == department_id
        )
    )
    if found is None:
        raise NotFound("Department not found")


def _set_fields(row: CostCenter | Project, changes: dict[str, Any], *, required: set[str]) -> None:
    for k, v in changes.items():
        if v is None and k in required:
            raise UnprocessableEntity(f"{k} cannot be null")
        setattr(row, k, v)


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
        _check_department(db, ctx.org_id, body.department_id)
    cc = CostCenter(organization_id=ctx.org_id, **body.model_dump())
    db.add(cc)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Cost center code already exists", code="cost_center_exists") from None
    audit.record_by(db, ctx, "finance.cost_center_created", "cost_center", cc.id, {"code": cc.code})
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
    if changes.get("department_id") is not None:
        _check_department(db, ctx.org_id, changes["department_id"])
    _set_fields(cc, changes, required={"name", "archived"})
    db.flush()
    audit.record_by(
        db,
        ctx,
        "finance.cost_center_updated",
        "cost_center",
        cc.id,
        body.model_dump(exclude_unset=True, mode="json"),
    )
    return cc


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
    audit.record_by(db, ctx, "finance.project_created", "project", proj.id, {"code": proj.code})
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
    _set_fields(proj, changes, required={"name", "status", "archived"})
    db.flush()
    audit.record_by(
        db,
        ctx,
        "finance.project_updated",
        "project",
        proj.id,
        body.model_dump(exclude_unset=True, mode="json"),
    )
    return proj
