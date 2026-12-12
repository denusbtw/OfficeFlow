import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.core import audit, modules
from app.core.config import get_settings
from app.core.context import CurrentPrincipal, DbSession, Tenant, TenantContext
from app.core.errors import Conflict, Forbidden, NotFound, UnprocessableEntity
from app.core.models import (
    AuditEvent,
    Department,
    Invitation,
    Membership,
    Organization,
    RoleAssignment,
    User,
)
from app.core.permissions import DEPARTMENT_SCOPED_ROLES, ROLE_PERMISSIONS, Perm, Role
from app.core.schemas import (
    AuditEventOut,
    DepartmentCreate,
    DepartmentOut,
    InvitationAccept,
    InvitationCreate,
    InvitationOut,
    MemberOut,
    MemberUpdate,
    ModuleOut,
    ModuleUpdate,
    MyAccessOut,
    OrganizationCreate,
    OrganizationOut,
    OrganizationUpdate,
    Page,
    PageParams,
    RoleAssignmentIn,
    RoleAssignmentOut,
    RolesReplace,
    page_params,
)
from app.core.security import new_token, token_digest

router = APIRouter(tags=["organizations"])
Paging = Annotated[PageParams, Depends(page_params)]


def _audit(db, ctx: TenantContext, action: str, entity_type: str, entity_id, data=None):
    audit.record(
        db,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        organization_id=ctx.org_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
        data=data,
    )


# ------------------------------------------------------------------ organizations


@router.post("/organizations", status_code=201, response_model=OrganizationOut)
def create_organization(
    body: OrganizationCreate, principal: CurrentPrincipal, db: DbSession, request: Request
):
    org = Organization(**body.model_dump())
    db.add(org)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Slug is already taken", code="slug_taken") from None
    m = Membership(organization_id=org.id, user_id=principal.user.id)
    db.add(m)
    db.flush()
    db.add(RoleAssignment(organization_id=org.id, membership_id=m.id, role=Role.ORG_ADMIN))
    audit.record(
        db,
        action="organization.created",
        entity_type="organization",
        entity_id=org.id,
        organization_id=org.id,
        actor_user_id=principal.user.id,
        correlation_id=request.state.correlation_id,
    )
    db.commit()
    return org


@router.get("/organizations/current", response_model=OrganizationOut)
def get_current(ctx: Tenant):
    return ctx.organization


@router.get("/organizations/current/my-access", response_model=MyAccessOut)
def my_access(ctx: Tenant):
    return _access(ctx)


@router.post("/organizations/current/my-access/verify", response_model=MyAccessOut)
def verify_access(ctx: Tenant):
    """Same answer as GET, but as an unsafe method it passes the session CSRF check.
    Services that sit behind the same origin (the AI service) call it before acting
    on a state-changing request, because only the platform can verify the token."""
    return _access(ctx)


def _access(ctx: TenantContext) -> dict:
    if ctx.token_scopes is not None:
        org_perms = sorted(p.value for p in ctx.token_scopes)
        dept: dict[uuid.UUID, set[str]] = {}
        roles: list[dict] = []
    else:
        org_perms = sorted(
            {p.value for r, s in ctx.assignments if s is None for p in ROLE_PERMISSIONS[r]}
        )
        dept = {}
        for r, s in ctx.assignments:
            if s is not None:
                dept.setdefault(s, set()).update(p.value for p in ROLE_PERMISSIONS[r])
        roles = [{"role": r, "department_id": s} for r, s in ctx.assignments]
    return {
        "user_id": ctx.user_id,
        "organization_id": ctx.org_id,
        "timezone": ctx.organization.timezone,
        "currency": ctx.organization.currency,
        "membership_kind": ctx.membership.kind,
        "department_id": ctx.membership.department_id,
        "roles": roles,
        "organization_permissions": org_perms,
        "department_permissions": [
            {"department_id": d, "permissions": sorted(ps - set(org_perms))}
            for d, ps in sorted(dept.items(), key=lambda kv: str(kv[0]))
        ],
        "is_token": ctx.token_scopes is not None,
    }


@router.patch("/organizations/current", response_model=OrganizationOut)
def update_current(body: OrganizationUpdate, ctx: Tenant, db: DbSession):
    ctx.require(Perm.ORGANIZATION_MANAGE)
    org = ctx.organization
    changes = body.model_dump(exclude_unset=True)
    for k, v in changes.items():
        if v is None:
            raise UnprocessableEntity(f"{k} cannot be null")
        setattr(org, k, v)
    _audit(db, ctx, "organization.updated", "organization", org.id, changes)
    db.commit()
    return org


# ------------------------------------------------------------------ departments


@router.get("/departments", response_model=list[DepartmentOut])
def list_departments(ctx: Tenant, db: DbSession):
    return db.scalars(
        select(Department).where(Department.organization_id == ctx.org_id).order_by(Department.name)
    ).all()


@router.post("/departments", status_code=201, response_model=DepartmentOut)
def create_department(body: DepartmentCreate, ctx: Tenant, db: DbSession):
    ctx.require(Perm.ORGANIZATION_MANAGE)
    if body.parent_id is not None:
        _department(db, ctx, body.parent_id)
    d = Department(organization_id=ctx.org_id, name=body.name, parent_id=body.parent_id)
    db.add(d)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Department name already exists", code="department_exists") from None
    _audit(db, ctx, "department.created", "department", d.id, {"name": d.name})
    db.commit()
    return d


def _department(db, ctx: TenantContext, department_id: uuid.UUID) -> Department:
    d = db.scalar(
        select(Department).where(
            Department.organization_id == ctx.org_id, Department.id == department_id
        )
    )
    if d is None:
        raise UnprocessableEntity(
            "Unknown department",
            code="unknown_department",
            details={"department_id": str(department_id)},
        )
    return d


# ------------------------------------------------------------------ members & roles


def _roles_of(db, membership_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[RoleAssignmentOut]]:
    out: dict[uuid.UUID, list[RoleAssignmentOut]] = {m: [] for m in membership_ids}
    if membership_ids:
        for ra in db.scalars(
            select(RoleAssignment).where(RoleAssignment.membership_id.in_(membership_ids))
        ):
            out[ra.membership_id].append(
                RoleAssignmentOut(role=ra.role, department_id=ra.department_id)
            )
    return out


def _member_out(m: Membership, u: User, roles) -> MemberOut:
    return MemberOut(
        membership_id=m.id,
        user_id=u.id,
        email=u.email,
        full_name=u.full_name,
        department_id=m.department_id,
        status=m.status,
        roles=roles,
    )


@router.get("/organizations/current/members", response_model=Page[MemberOut])
def list_members(
    ctx: Tenant,
    db: DbSession,
    paging: Paging,
    department_id: uuid.UUID | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
):
    stmt = (
        select(Membership, User)
        .join(User, User.id == Membership.user_id)
        .where(Membership.organization_id == ctx.org_id, Membership.kind == "MEMBER")
    )
    if department_id:
        stmt = stmt.where(Membership.department_id == department_id)
    if q:
        like = f"%{q.replace('%', r'\%').replace('_', r'\_')}%"
        stmt = stmt.where(User.full_name.ilike(like) | User.email.ilike(like))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.execute(
        stmt.order_by(User.full_name, Membership.id).limit(paging.limit).offset(paging.offset)
    ).all()
    roles = _roles_of(db, [m.id for m, _ in rows])
    return Page(
        items=[_member_out(m, u, roles[m.id]) for m, u in rows],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )


def _validate_assignments(db, ctx: TenantContext, items: list[RoleAssignmentIn]) -> None:
    for a in items:
        if a.role in DEPARTMENT_SCOPED_ROLES and a.department_id is None:
            raise UnprocessableEntity(
                f"Role {a.role} requires department_id", code="role_requires_scope"
            )
        if a.department_id is not None:
            _department(db, ctx, a.department_id)
        # No privilege escalation: you cannot grant permissions you do not hold org-wide.
        missing = [p for p in ROLE_PERMISSIONS[a.role] if not ctx.has_org_wide(p)]
        if missing:
            raise Forbidden(
                "Cannot grant a role with permissions you do not hold",
                code="privilege_escalation",
                details={"role": a.role, "missing": sorted(missing)},
            )


def _membership(db, ctx: TenantContext, membership_id: uuid.UUID) -> Membership:
    m = db.scalar(
        select(Membership).where(
            Membership.organization_id == ctx.org_id,
            Membership.id == membership_id,
            Membership.kind == "MEMBER",
        )
    )
    if m is None:
        raise NotFound("Member not found")
    return m


def _admin_count(db, ctx: TenantContext, excluding: uuid.UUID | None = None) -> int:
    stmt = (
        select(func.count(func.distinct(RoleAssignment.membership_id)))
        .join(Membership, Membership.id == RoleAssignment.membership_id)
        .where(
            RoleAssignment.organization_id == ctx.org_id,
            RoleAssignment.role == Role.ORG_ADMIN,
            Membership.status == "ACTIVE",
        )
    )
    if excluding:
        stmt = stmt.where(RoleAssignment.membership_id != excluding)
    return db.scalar(stmt)


@router.put("/organizations/current/members/{membership_id}/roles", response_model=MemberOut)
def replace_roles(membership_id: uuid.UUID, body: RolesReplace, ctx: Tenant, db: DbSession):
    ctx.require(Perm.USERS_ASSIGN_ROLES)
    # Serialise role changes per organization so the last-admin check cannot race.
    db.execute(select(Organization.id).where(Organization.id == ctx.org_id).with_for_update())
    m = _membership(db, ctx, membership_id)
    _validate_assignments(db, ctx, body.assignments)
    keys = {(a.role, a.department_id) for a in body.assignments}
    if (Role.ORG_ADMIN, None) not in keys and _admin_count(db, ctx, excluding=m.id) == 0:
        raise Conflict("Organization must keep at least one administrator", code="last_admin")
    db.execute(delete(RoleAssignment).where(RoleAssignment.membership_id == m.id))
    for role, dep in keys:
        db.add(
            RoleAssignment(
                organization_id=ctx.org_id, membership_id=m.id, role=role, department_id=dep
            )
        )
    _audit(
        db,
        ctx,
        "member.roles_replaced",
        "membership",
        m.id,
        {"roles": [{"role": r, "department_id": str(d) if d else None} for r, d in keys]},
    )
    db.commit()
    u = db.get(User, m.user_id)
    return _member_out(m, u, _roles_of(db, [m.id])[m.id])


@router.patch("/organizations/current/members/{membership_id}", response_model=MemberOut)
def update_member(membership_id: uuid.UUID, body: MemberUpdate, ctx: Tenant, db: DbSession):
    ctx.require(Perm.USERS_ASSIGN_ROLES)
    db.execute(select(Organization.id).where(Organization.id == ctx.org_id).with_for_update())
    m = _membership(db, ctx, membership_id)
    changes = body.model_dump(exclude_unset=True)
    if "department_id" in changes:
        if body.department_id is not None:
            _department(db, ctx, body.department_id)
        m.department_id = body.department_id
    if body.status is not None and body.status != m.status:
        if body.status == "DEACTIVATED" and _admin_count(db, ctx, excluding=m.id) == 0:
            raise Conflict("Organization must keep at least one administrator", code="last_admin")
        m.status = body.status
    _audit(
        db,
        ctx,
        "member.updated",
        "membership",
        m.id,
        {k: str(v) if v is not None else None for k, v in changes.items()},
    )
    db.commit()
    u = db.get(User, m.user_id)
    return _member_out(m, u, _roles_of(db, [m.id])[m.id])


# ------------------------------------------------------------------ invitations


@router.post("/organizations/current/invitations", status_code=201, response_model=InvitationOut)
def create_invitation(body: InvitationCreate, ctx: Tenant, db: DbSession):
    ctx.require(Perm.USERS_INVITE)
    _validate_assignments(db, ctx, body.roles)
    if body.department_id is not None:
        _department(db, ctx, body.department_id)
    existing_member = db.scalar(
        select(Membership.id)
        .join(User, User.id == Membership.user_id)
        .where(Membership.organization_id == ctx.org_id, User.email == body.email)
    )
    if existing_member is not None:
        raise Conflict("User is already a member", code="already_member")
    token = new_token()
    inv = Invitation(
        organization_id=ctx.org_id,
        email=body.email,
        roles=[a.model_dump(mode="json") for a in body.roles],
        department_id=body.department_id,
        token_hash=token_digest(token),
        invited_by_user_id=ctx.user_id,
        expires_at=datetime.now(UTC) + timedelta(hours=get_settings().invitation_ttl_hours),
    )
    db.add(inv)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict(
            "A pending invitation for this email exists", code="invitation_exists"
        ) from None
    from app.core import mailer

    emailed = mailer.queue_invitation(
        db,
        organization_id=ctx.org_id,
        organization_name=ctx.organization.name,
        to=inv.email,
        inviter_name=ctx.user.full_name,
        token=token,
        expires_at=inv.expires_at,
    )
    _audit(
        db,
        ctx,
        "invitation.created",
        "invitation",
        inv.id,
        {"email": body.email, "emailed": emailed},
    )
    db.commit()
    return InvitationOut(
        id=inv.id, email=inv.email, status=inv.status, expires_at=inv.expires_at, token=token
    )


@router.post("/invitations/accept", response_model=OrganizationOut)
def accept_invitation(
    body: InvitationAccept, principal: CurrentPrincipal, db: DbSession, request: Request
):
    inv = db.scalar(
        select(Invitation)
        .where(Invitation.token_hash == token_digest(body.token))
        .with_for_update()
    )
    # Same response for unknown, expired, used and foreign invitations.
    if (
        inv is None
        or inv.status != "PENDING"
        or inv.expires_at <= datetime.now(UTC)
        or inv.email.lower() != principal.user.email.lower()
    ):
        raise NotFound("Invitation not found or no longer valid")
    if db.scalar(
        select(Membership.id).where(
            Membership.organization_id == inv.organization_id,
            Membership.user_id == principal.user.id,
        )
    ):
        raise Conflict("Already a member", code="already_member")
    m = Membership(
        organization_id=inv.organization_id,
        user_id=principal.user.id,
        department_id=inv.department_id,
    )
    db.add(m)
    db.flush()
    for a in inv.roles:
        db.add(
            RoleAssignment(
                organization_id=inv.organization_id,
                membership_id=m.id,
                role=a["role"],
                department_id=uuid.UUID(a["department_id"]) if a.get("department_id") else None,
            )
        )
    inv.status = "ACCEPTED"
    audit.record(
        db,
        action="invitation.accepted",
        entity_type="invitation",
        entity_id=inv.id,
        organization_id=inv.organization_id,
        actor_user_id=principal.user.id,
        correlation_id=request.state.correlation_id,
    )
    db.commit()
    return db.get(Organization, inv.organization_id)


# ------------------------------------------------------------------ roles & modules


@router.get("/roles")
def list_roles(ctx: Tenant):
    return [
        {"role": r.value, "permissions": sorted(p.value for p in ROLE_PERMISSIONS[r])} for r in Role
    ]


def _module_out(db, ctx: TenantContext, spec: modules.ModuleSpec) -> ModuleOut:
    return ModuleOut(
        id=spec.id,
        version=spec.version,
        description=spec.description,
        enabled=modules.is_enabled(db, ctx.org_id, spec.id),
        depends_on=list(spec.depends_on),
        permissions=sorted(p.value for p in spec.permissions),
        settings=modules.module_settings(db, ctx.org_id, spec.id).model_dump(mode="json"),
        business_events=list(spec.business_events),
    )


@router.get("/modules", response_model=list[ModuleOut])
def list_modules(ctx: Tenant, db: DbSession):
    return [_module_out(db, ctx, s) for s in modules.registered()]


@router.patch("/modules/{module_id}", response_model=ModuleOut)
def configure_module(module_id: str, body: ModuleUpdate, ctx: Tenant, db: DbSession):
    ctx.require(Perm.MODULES_CONFIGURE)
    spec = modules.get_spec(module_id)
    try:
        modules.configure(db, ctx, module_id, body.enabled, body.settings)
    except ValueError as e:  # pydantic ValidationError is a ValueError
        raise UnprocessableEntity(
            "Invalid module settings", code="invalid_settings", details=str(e)
        ) from None
    _audit(db, ctx, "module.configured", "module", module_id, body.model_dump(exclude_unset=True))
    db.commit()
    return _module_out(db, ctx, spec)


# ------------------------------------------------------------------ audit


@router.get("/audit-events", response_model=Page[AuditEventOut])
def list_audit(
    ctx: Tenant,
    db: DbSession,
    paging: Paging,
    entity_type: Annotated[str | None, Query(max_length=50)] = None,
    entity_id: Annotated[str | None, Query(max_length=64)] = None,
):
    ctx.require(Perm.ORGANIZATION_MANAGE)
    stmt = select(AuditEvent).where(AuditEvent.organization_id == ctx.org_id)
    if entity_type:
        stmt = stmt.where(AuditEvent.entity_type == entity_type)
    if entity_id:
        stmt = stmt.where(AuditEvent.entity_id == entity_id)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    items = db.scalars(
        stmt.order_by(AuditEvent.id.desc()).limit(paging.limit).offset(paging.offset)
    ).all()
    return Page(items=items, total=total, limit=paging.limit, offset=paging.offset)
