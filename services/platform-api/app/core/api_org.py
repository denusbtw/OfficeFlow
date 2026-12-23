import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import audit, domain_events, modules, outbox
from app.core.api_auth import check_auth_rate_limit
from app.core.config import get_settings
from app.core.context import (
    AppHeaderMissing,
    CurrentPrincipal,
    DbSession,
    Principal,
    Tenant,
    TenantContext,
    get_caller,
)
from app.core.errors import Conflict, Forbidden, NotFound, UnprocessableEntity
from app.core.models import (
    AuditEvent,
    Department,
    Invitation,
    Membership,
    Organization,
    OrgUnit,
    OrgUnitMember,
    RoleAssignment,
    User,
    UserSession,
)
from app.core.module_contracts import AiToolOut, ManifestOut
from app.core.org_service import require_department
from app.core.paging import Paging, fetch_page, paginate
from app.core.permissions import (
    DEPARTMENT_SCOPED_ROLES,
    Perm,
    Role,
    perm_name,
    role_permissions,
)
from app.core.schemas import (
    AuditEventOut,
    DepartmentCreate,
    DepartmentOut,
    DepartmentUpdate,
    InvitationAccept,
    InvitationCreate,
    InvitationOut,
    MemberOut,
    MemberUpdate,
    ModuleLifecycleIn,
    ModuleOut,
    ModuleUpdate,
    MyAccessOut,
    OrganizationCreate,
    OrganizationOut,
    OrganizationStatusUpdate,
    OrganizationUpdate,
    OrgUnitCreate,
    OrgUnitMemberIn,
    OrgUnitMemberOut,
    OrgUnitOut,
    OrgUnitUpdate,
    Page,
    RoleAssignmentIn,
    RoleAssignmentOut,
    RoleOut,
    RolesReplace,
)
from app.core.security import new_token, token_digest

router = APIRouter(tags=["organizations"])

_PRIVILEGED_DIRECTORY_PERMS = (
    Perm.USERS_ASSIGN_ROLES,
    Perm.USERS_INVITE,
    Perm.ORGANIZATION_MANAGE,
    Perm.EVENTS_VIEW_ORGANIZATION,
    Perm.FOOD_MANAGE_SESSION,
)
_TOKEN_DIRECTORY_PERMS = (Perm.EVENTS_VIEW_ORGANIZATION, Perm.FOOD_MANAGE_SESSION)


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


def _get_tenant_allow_suspended(
    request: Request,
    db: DbSession,
    principal: Annotated[Principal, Depends(get_caller)],
    x_organization_id: Annotated[str | None, Header()] = None,
) -> TenantContext:
    """Variant of `get_tenant` used solely for suspending/reactivating an org."""
    token = principal.token
    if token is not None:
        raise Forbidden("API tokens cannot change organization status", code="person_required")
    if not x_organization_id:
        raise AppHeaderMissing()
    try:
        org_id = uuid.UUID(x_organization_id)
    except ValueError:
        raise NotFound("Organization not found") from None
    row = db.execute(
        select(Membership, Organization)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(
            Membership.organization_id == org_id,
            Membership.user_id == principal.user.id,
            Membership.status == "ACTIVE",
        )
    ).first()
    if row is None:
        raise NotFound("Organization not found")
    membership, org = row
    if org.status == "ARCHIVED":
        raise Forbidden("Organization is archived", code="organization_inactive")
    assignments = [
        (Role(r), d)
        for r, d in db.execute(
            select(RoleAssignment.role, RoleAssignment.department_id).where(
                RoleAssignment.organization_id == org.id,
                RoleAssignment.membership_id == membership.id,
            )
        )
    ]
    return TenantContext(
        user=principal.user,
        organization=org,
        membership=membership,
        assignments=assignments,
        correlation_id=getattr(request.state, "correlation_id", None),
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
def my_access(ctx: Tenant, db: DbSession):
    return _access(db, ctx)


@router.post("/organizations/current/my-access/verify", response_model=MyAccessOut)
def verify_access(ctx: Tenant, db: DbSession):
    """Same answer as GET, but as an unsafe method it passes the session CSRF check.
    Services that sit behind the same origin (the AI service) call it before acting
    on a state-changing request, because only the platform can verify the token."""
    return _access(db, ctx)


def _access(db, ctx: TenantContext) -> dict:
    if ctx.token_scopes is not None:
        org_perms = sorted(perm_name(p) for p in ctx.token_scopes)
        dept: dict[uuid.UUID, set[str]] = {}
        roles: list[dict] = []
    else:
        org_perms = sorted(
            {p for r, s in ctx.assignments if s is None for p in role_permissions(r)}
        )
        dept = {}
        for r, s in ctx.assignments:
            if s is not None:
                dept.setdefault(s, set()).update(role_permissions(r))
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
        "enabled_modules": modules.enabled_modules(db, ctx.org_id),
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


@router.post("/organizations/current/status", response_model=OrganizationOut)
def set_organization_status(
    body: OrganizationStatusUpdate,
    ctx: Annotated[TenantContext, Depends(_get_tenant_allow_suspended)],
    db: DbSession,
):
    ctx.require(Perm.ORGANIZATION_MANAGE)
    org = ctx.organization
    before = org.status
    org.status = body.status
    _audit(
        db,
        ctx,
        "organization.status_changed",
        "organization",
        org.id,
        {"from": before, "to": body.status, "reason": body.reason},
    )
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


def _check_parent(db: Session, ctx: TenantContext, d: Department, parent_id: uuid.UUID) -> None:
    """The parent exists and is not the department itself or one of its descendants."""
    if parent_id == d.id:
        raise UnprocessableEntity("Department cannot be its own parent", code="department_cycle")
    _department(db, ctx, parent_id)
    cursor: uuid.UUID | None = parent_id
    seen = {d.id}
    while cursor is not None:
        if cursor in seen:
            raise UnprocessableEntity(
                "Department hierarchy cannot contain a cycle", code="department_cycle"
            )
        seen.add(cursor)
        cursor = db.scalar(
            select(Department.parent_id).where(
                Department.organization_id == ctx.org_id, Department.id == cursor
            )
        )


@router.patch("/departments/{department_id}", response_model=DepartmentOut)
def update_department(department_id: uuid.UUID, body: DepartmentUpdate, ctx: Tenant, db: DbSession):
    ctx.require(Perm.ORGANIZATION_MANAGE)
    d = db.scalar(
        select(Department)
        .where(Department.organization_id == ctx.org_id, Department.id == department_id)
        .with_for_update()
    )
    if d is None:
        raise NotFound("Department not found")
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes:
        if body.name is None:
            raise UnprocessableEntity("name cannot be null")
    if "parent_id" in changes:
        if body.parent_id is not None:
            _check_parent(db, ctx, d, body.parent_id)
        d.parent_id = body.parent_id
    # Set last: the parent checks above query, and their autoflush would send a taken name
    # to the database outside the handler below.
    if body.name is not None:
        d.name = body.name
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Department name already exists", code="department_exists") from None
    _audit(
        db,
        ctx,
        "department.updated",
        "department",
        d.id,
        {k: str(v) if v is not None else None for k, v in changes.items()},
    )
    db.commit()
    return d


@router.delete("/departments/{department_id}", status_code=204)
def delete_department(department_id: uuid.UUID, ctx: Tenant, db: DbSession):
    ctx.require(Perm.ORGANIZATION_MANAGE)
    d = db.scalar(
        select(Department)
        .where(Department.organization_id == ctx.org_id, Department.id == department_id)
        .with_for_update()
    )
    if d is None:
        raise NotFound("Department not found")
    child_count = db.scalar(
        select(func.count())
        .select_from(Department)
        .where(Department.organization_id == ctx.org_id, Department.parent_id == d.id)
    )
    if child_count:
        raise Conflict(
            "Department has child departments",
            code="department_in_use",
            details={"child_departments": child_count},
        )
    member_count = db.scalar(
        select(func.count())
        .select_from(Membership)
        .where(
            Membership.organization_id == ctx.org_id,
            Membership.department_id == d.id,
            Membership.status == "ACTIVE",
        )
    )
    if member_count:
        raise Conflict(
            "Department still has active members",
            code="department_in_use",
            details={"active_members": member_count},
        )
    name = d.name
    try:
        db.delete(d)
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict(
            "Department is still referenced by historical records", code="department_in_use"
        ) from None
    _audit(db, ctx, "department.deleted", "department", department_id, {"name": name})
    db.commit()
    return Response(status_code=204)


def _department(db, ctx: TenantContext, department_id: uuid.UUID) -> Department:
    return require_department(db, ctx.org_id, department_id)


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
    if ctx.token_scopes is not None and not any(
        ctx.has_any_scope(p) for p in _TOKEN_DIRECTORY_PERMS
    ):
        raise Forbidden("Missing permission to view member directory", code="permission_denied")
    privileged = any(ctx.has_any_scope(p) for p in _PRIVILEGED_DIRECTORY_PERMS)
    stmt = (
        select(Membership, User)
        .join(User, User.id == Membership.user_id)
        .where(Membership.organization_id == ctx.org_id, Membership.kind == "MEMBER")
    )
    if not privileged:
        stmt = stmt.where(Membership.status == "ACTIVE")
    if department_id:
        stmt = stmt.where(Membership.department_id == department_id)
    if q:
        like = f"%{q.replace('%', r'\%').replace('_', r'\_')}%"
        stmt = stmt.where(User.full_name.ilike(like) | User.email.ilike(like))
    result, total = fetch_page(
        db, stmt.order_by(User.full_name, Membership.id), paging.limit, paging.offset
    )
    rows = result.all()
    roles = _roles_of(db, [m.id for m, _ in rows]) if privileged else {}
    return Page(
        items=[_member_out(m, u, roles.get(m.id, []) if privileged else []) for m, u in rows],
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
        if a.role not in DEPARTMENT_SCOPED_ROLES and a.department_id is not None:
            raise UnprocessableEntity(
                f"Role {a.role} cannot be scoped to a department",
                code="role_not_department_scoped",
            )
        if a.department_id is not None:
            _department(db, ctx, a.department_id)
        # No privilege escalation: you cannot grant permissions you do not hold org-wide.
        missing = [p for p in role_permissions(a.role) if not ctx.has_org_wide(p)]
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
            RoleAssignment.department_id.is_(None),
            Membership.status == "ACTIVE",
            Membership.kind == "MEMBER",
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
    if u is None:
        raise NotFound("User not found")
    return _member_out(m, u, _roles_of(db, [m.id])[m.id])


@router.post("/organizations/current/members/{membership_id}/revoke-sessions")
def revoke_member_sessions(membership_id: uuid.UUID, ctx: Tenant, db: DbSession) -> dict[str, int]:
    ctx.require(Perm.USERS_ASSIGN_ROLES)
    m = _membership(db, ctx, membership_id)
    now = datetime.now(UTC)
    revoked = int(
        getattr(
            db.execute(
                update(UserSession)
                .where(UserSession.user_id == m.user_id, UserSession.revoked_at.is_(None))
                .values(revoked_at=now)
            ),
            "rowcount",
            0,
        )
        or 0
    )
    _audit(
        db,
        ctx,
        "member.sessions_revoked",
        "membership",
        m.id,
        {"user_id": str(m.user_id), "revoked": revoked},
    )
    db.commit()
    return {"revoked": revoked}


def _offboard(db, ctx: TenantContext, m: Membership) -> None:
    """Revoke a just-deactivated member's access and let modules release what they hold.
    Runs inside the caller's transaction."""
    from app.core import mailer, telegram

    # The account is global: sessions and Telegram go only with the last membership.
    remaining_active = db.scalar(
        select(func.count())
        .select_from(Membership)
        .where(Membership.user_id == m.user_id, Membership.status == "ACTIVE")
    )
    sessions_revoked, telegram_unlinked = 0, False
    emails_suppressed = mailer.suppress_pending_for_user(db, ctx.org_id, m.user_id)
    telegram_suppressed = telegram.suppress_pending_for_user(db, ctx.org_id, m.user_id)
    if remaining_active == 0:
        sessions_revoked = db.execute(
            update(UserSession)
            .where(UserSession.user_id == m.user_id, UserSession.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC))
        ).rowcount
        telegram_unlinked = telegram.unlink(db, m.user_id, ctx.user_id, ctx.correlation_id)
    payload = {
        "organization_id": ctx.org_id,
        "user_id": m.user_id,
        "membership_id": m.id,
        "actor_user_id": ctx.user_id,
        "correlation_id": ctx.correlation_id,
    }
    domain_events.publish(db, domain_events.MEMBER_DEACTIVATED, payload)
    outbox.emit(
        db,
        organization_id=ctx.org_id,
        event_type=domain_events.MEMBER_DEACTIVATED,
        payload={"user_id": str(m.user_id), "membership_id": str(m.id)},
        correlation_id=ctx.correlation_id,
    )
    # Reactivation must not silently bring back elevated roles.
    db.execute(delete(RoleAssignment).where(RoleAssignment.membership_id == m.id))
    db.add(RoleAssignment(organization_id=ctx.org_id, membership_id=m.id, role=Role.EMPLOYEE))
    _audit(
        db,
        ctx,
        "member.offboarded",
        "membership",
        m.id,
        {
            "user_id": str(m.user_id),
            "sessions_revoked": sessions_revoked,
            "telegram_unlinked": telegram_unlinked,
            "emails_suppressed": emails_suppressed,
            "telegram_suppressed": telegram_suppressed,
        },
    )


@router.post("/organizations/current/members/{membership_id}/offboard", response_model=MemberOut)
def offboard_member(membership_id: uuid.UUID, ctx: Tenant, db: DbSession):
    """Deactivate and offboard. Repeating it for a deactivated member changes nothing."""
    return update_member(membership_id, MemberUpdate(status="DEACTIVATED"), ctx, db)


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
    deactivated = False
    if body.status is not None and body.status != m.status:
        if body.status == "DEACTIVATED" and _admin_count(db, ctx, excluding=m.id) == 0:
            raise Conflict("Organization must keep at least one administrator", code="last_admin")
        m.status = body.status
        deactivated = body.status == "DEACTIVATED"
    db.flush()

    if deactivated:
        _offboard(db, ctx, m)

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
    if u is None:
        raise NotFound("User not found")
    return _member_out(m, u, _roles_of(db, [m.id])[m.id])


# ------------------------------------------------------------------ invitations


def _expire_stale_invitations(db, org_id: uuid.UUID, email: str | None = None) -> int:
    stmt = (
        update(Invitation)
        .where(
            Invitation.organization_id == org_id,
            Invitation.status == "PENDING",
            Invitation.expires_at <= datetime.now(UTC),
        )
        .values(status="EXPIRED")
    )
    if email is not None:
        stmt = stmt.where(Invitation.email == email)
    return db.execute(stmt).rowcount


@router.get("/organizations/current/invitations", response_model=list[InvitationOut])
def list_invitations(
    ctx: Tenant,
    db: DbSession,
    status: Annotated[str | None, Query(pattern="^(PENDING|ACCEPTED|REVOKED|EXPIRED)$")] = None,
):
    ctx.require(Perm.USERS_INVITE)
    if _expire_stale_invitations(db, ctx.org_id):
        db.commit()
    stmt = select(Invitation).where(Invitation.organization_id == ctx.org_id)
    if status:
        stmt = stmt.where(Invitation.status == status)
    rows = db.scalars(stmt.order_by(Invitation.created_at.desc())).all()
    return [
        InvitationOut(
            id=inv.id,
            email=inv.email,
            status=inv.status,
            expires_at=inv.expires_at,
            department_id=inv.department_id,
            created_at=inv.created_at,
        )
        for inv in rows
    ]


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
    # Auto-expire any stale PENDING invitation for this email so it never causes lockout.
    _expire_stale_invitations(db, ctx.org_id, body.email)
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
        locale=ctx.organization.locale,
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
        id=inv.id,
        email=inv.email,
        status=inv.status,
        expires_at=inv.expires_at,
        department_id=inv.department_id,
        created_at=inv.created_at,
        token=token,
    )


@router.post(
    "/organizations/current/invitations/{invitation_id}/revoke", response_model=InvitationOut
)
def revoke_invitation(invitation_id: uuid.UUID, ctx: Tenant, db: DbSession):
    ctx.require(Perm.USERS_INVITE)
    inv = db.scalar(
        select(Invitation)
        .where(Invitation.organization_id == ctx.org_id, Invitation.id == invitation_id)
        .with_for_update()
    )
    if inv is None:
        raise NotFound("Invitation not found")
    if inv.status != "PENDING":
        raise Conflict(
            f"Invitation in status {inv.status} cannot be revoked", code="invitation_not_pending"
        )
    inv.status = "REVOKED"
    _audit(db, ctx, "invitation.revoked", "invitation", inv.id, {"email": inv.email})
    db.commit()
    return InvitationOut(
        id=inv.id,
        email=inv.email,
        status=inv.status,
        expires_at=inv.expires_at,
        department_id=inv.department_id,
        created_at=inv.created_at,
    )


@router.post("/invitations/accept", response_model=OrganizationOut)
def accept_invitation(
    body: InvitationAccept, principal: CurrentPrincipal, db: DbSession, request: Request
):
    check_auth_rate_limit(request, "invite_accept")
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
    for raw_a in inv.roles:
        a: dict[str, Any] = raw_a  # type: ignore[assignment]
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


# ------------------------------------------------------------------ roles, modules & AI tools


@router.get("/roles", response_model=list[RoleOut])
def list_roles(ctx: Tenant):
    return [{"role": r.value, "permissions": sorted(role_permissions(r))} for r in Role]


def _module_out(db, ctx: TenantContext, spec: modules.ModuleSpec) -> ModuleOut:
    return ModuleOut(
        id=spec.id,
        version=spec.version,
        description=spec.description,
        enabled=modules.is_enabled(db, ctx.org_id, spec.id),
        lifecycle_state=modules.lifecycle_state(db, ctx.org_id, spec.id),
        depends_on=list(spec.compatibility.depends_on),
        capabilities=list(spec.capabilities),
        permissions=sorted(perm_name(p) for p in spec.access.permissions),
        settings=modules.module_settings(db, ctx.org_id, spec.id).model_dump(mode="json"),
        settings_schema=spec.settings_model.model_json_schema(),
        business_events=list(spec.events.emits),
        frontend_routes=list(spec.frontend_routes),
        ai_tools=list(spec.ai_tools),
    )


@router.get("/modules", response_model=list[ModuleOut])
@router.get("/organizations/current/modules", response_model=list[ModuleOut])
def list_modules(ctx: Tenant, db: DbSession):
    return [_module_out(db, ctx, s) for s in modules.registered()]


@router.get("/modules/manifest", response_model=ManifestOut)
@router.get("/organizations/current/modules/manifest", response_model=ManifestOut)
def get_modules_manifest(ctx: Tenant, db: DbSession):
    return modules.manifest_for_org(db, ctx)


# ------------------------------------------------------------------ org units (CO-05)


@router.get("/organizations/current/org-units", response_model=list[OrgUnitOut])
def list_org_units(
    ctx: Tenant,
    db: DbSession,
    unit_type: Annotated[str | None, Query(pattern=r"^(BRANCH|OFFICE|FLOOR|TEAM)$")] = None,
):
    stmt = select(OrgUnit).where(OrgUnit.organization_id == ctx.org_id)
    if unit_type:
        stmt = stmt.where(OrgUnit.unit_type == unit_type)
    return list(db.scalars(stmt.order_by(OrgUnit.unit_type, OrgUnit.name)).all())


@router.post("/organizations/current/org-units", status_code=201, response_model=OrgUnitOut)
def create_org_unit(body: OrgUnitCreate, ctx: Tenant, db: DbSession):
    ctx.require(Perm.ORGANIZATION_MANAGE)
    if body.parent_id is not None:
        parent = db.scalar(
            select(OrgUnit).where(
                OrgUnit.organization_id == ctx.org_id, OrgUnit.id == body.parent_id
            )
        )
        if parent is None:
            raise NotFound("Parent organizational unit not found")
    unit = OrgUnit(organization_id=ctx.org_id, **body.model_dump())
    db.add(unit)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Organizational unit already exists", code="org_unit_exists") from None
    _audit(
        db,
        ctx,
        "org_unit.created",
        "org_unit",
        unit.id,
        {"type": unit.unit_type, "name": unit.name},
    )
    db.commit()
    return unit


def _check_unit_parent(
    db: Session, ctx: TenantContext, unit: OrgUnit, parent_id: uuid.UUID
) -> None:
    """The parent exists and is not the unit itself or one of the units below it."""
    units = db.scalars(select(OrgUnit).where(OrgUnit.organization_id == ctx.org_id))
    parents = {u.id: u.parent_id for u in units}
    if parent_id not in parents:
        raise NotFound("Parent organizational unit not found")
    cursor: uuid.UUID | None = parent_id
    seen = {unit.id}
    while cursor is not None:
        if cursor in seen:
            raise Conflict("Unit cannot be placed below itself", code="org_unit_cycle")
        seen.add(cursor)
        cursor = parents[cursor]


@router.patch("/organizations/current/org-units/{unit_id}", response_model=OrgUnitOut)
def update_org_unit(unit_id: uuid.UUID, body: OrgUnitUpdate, ctx: Tenant, db: DbSession):
    ctx.require(Perm.ORGANIZATION_MANAGE)
    unit = db.scalar(
        select(OrgUnit)
        .where(OrgUnit.organization_id == ctx.org_id, OrgUnit.id == unit_id)
        .with_for_update()
    )
    if unit is None:
        raise NotFound("Organizational unit not found")
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes and body.name is None:
        raise UnprocessableEntity("name cannot be null")
    if "parent_id" in changes and changes["parent_id"] is not None:
        _check_unit_parent(db, ctx, unit, changes["parent_id"])
    for k, v in changes.items():
        setattr(unit, k, v)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Organizational unit name already taken", code="org_unit_exists") from None
    _audit(
        db,
        ctx,
        "org_unit.updated",
        "org_unit",
        unit.id,
        body.model_dump(exclude_unset=True, mode="json"),
    )
    db.commit()
    return unit


@router.delete("/organizations/current/org-units/{unit_id}", status_code=204)
def delete_org_unit(unit_id: uuid.UUID, ctx: Tenant, db: DbSession):
    ctx.require(Perm.ORGANIZATION_MANAGE)
    unit = db.scalar(
        select(OrgUnit)
        .where(OrgUnit.organization_id == ctx.org_id, OrgUnit.id == unit_id)
        .with_for_update()
    )
    if unit is None:
        raise NotFound("Organizational unit not found")
    has_children = db.scalar(
        select(OrgUnit.id).where(
            OrgUnit.organization_id == ctx.org_id, OrgUnit.parent_id == unit.id
        )
    )
    if has_children is not None:
        raise Conflict("Organizational unit has child units", code="org_unit_has_children")
    db.delete(unit)
    _audit(db, ctx, "org_unit.deleted", "org_unit", unit_id, {"name": unit.name})
    db.commit()
    return Response(status_code=204)


@router.get(
    "/organizations/current/org-units/{unit_id}/members",
    response_model=list[OrgUnitMemberOut],
)
def list_org_unit_members(unit_id: uuid.UUID, ctx: Tenant, db: DbSession):
    unit = db.scalar(
        select(OrgUnit).where(OrgUnit.organization_id == ctx.org_id, OrgUnit.id == unit_id)
    )
    if unit is None:
        raise NotFound("Organizational unit not found")
    rows = db.execute(
        select(OrgUnitMember, User.full_name)
        .join(User, User.id == OrgUnitMember.user_id)
        .where(
            OrgUnitMember.organization_id == ctx.org_id,
            OrgUnitMember.org_unit_id == unit.id,
        )
        .order_by(User.full_name)
    ).all()
    return [
        OrgUnitMemberOut(
            org_unit_id=m.org_unit_id,
            user_id=m.user_id,
            full_name=name,
            role_in_unit=m.role_in_unit,
            created_at=m.created_at,
        )
        for m, name in rows
    ]


@router.post(
    "/organizations/current/org-units/{unit_id}/members",
    status_code=201,
    response_model=OrgUnitMemberOut,
)
def add_org_unit_member(unit_id: uuid.UUID, body: OrgUnitMemberIn, ctx: Tenant, db: DbSession):
    ctx.require(Perm.ORGANIZATION_MANAGE)
    unit = db.scalar(
        select(OrgUnit).where(OrgUnit.organization_id == ctx.org_id, OrgUnit.id == unit_id)
    )
    if unit is None:
        raise NotFound("Organizational unit not found")
    member = db.scalar(
        select(Membership).where(
            Membership.organization_id == ctx.org_id,
            Membership.user_id == body.user_id,
            Membership.status == "ACTIVE",
            Membership.kind == "MEMBER",
        )
    )
    if member is None:
        raise NotFound("Member not found")
    existing = db.get(OrgUnitMember, (unit.id, body.user_id))
    if existing is None:
        existing = OrgUnitMember(
            organization_id=ctx.org_id,
            org_unit_id=unit.id,
            user_id=body.user_id,
            role_in_unit=body.role_in_unit,
        )
        db.add(existing)
    else:
        existing.role_in_unit = body.role_in_unit
    db.flush()
    user = db.get(User, body.user_id)
    _audit(
        db,
        ctx,
        "org_unit.member_added",
        "org_unit",
        unit.id,
        {"user_id": str(body.user_id), "role_in_unit": body.role_in_unit},
    )
    db.commit()
    return OrgUnitMemberOut(
        org_unit_id=existing.org_unit_id,
        user_id=existing.user_id,
        full_name=user.full_name if user else "",
        role_in_unit=existing.role_in_unit,
        created_at=existing.created_at,
    )


@router.delete("/organizations/current/org-units/{unit_id}/members/{user_id}", status_code=204)
def remove_org_unit_member(unit_id: uuid.UUID, user_id: uuid.UUID, ctx: Tenant, db: DbSession):
    ctx.require(Perm.ORGANIZATION_MANAGE)
    m = db.scalar(
        select(OrgUnitMember).where(
            OrgUnitMember.organization_id == ctx.org_id,
            OrgUnitMember.org_unit_id == unit_id,
            OrgUnitMember.user_id == user_id,
        )
    )
    if m is None:
        raise NotFound("Organizational unit member not found")
    db.delete(m)
    _audit(db, ctx, "org_unit.member_removed", "org_unit", unit_id, {"user_id": str(user_id)})
    db.commit()
    return Response(status_code=204)


@router.patch("/modules/{module_id}", response_model=ModuleOut)
def configure_module(module_id: str, body: ModuleUpdate, ctx: Tenant, db: DbSession):
    ctx.require(Perm.MODULES_CONFIGURE)
    spec = modules.get_spec(module_id)
    try:
        modules.configure(
            db,
            ctx,
            module_id,
            body.enabled,
            body.settings,
            target_state=body.lifecycle_state,
            confirm=body.confirm,
        )
    except ValueError as e:  # pydantic ValidationError is a ValueError
        raise UnprocessableEntity(
            "Invalid module settings", code="invalid_settings", details=str(e)
        ) from None
    _audit(db, ctx, "module.configured", "module", module_id, body.model_dump(exclude_unset=True))
    db.commit()
    return _module_out(db, ctx, spec)


@router.post("/modules/{module_id}/lifecycle", response_model=ModuleOut)
def transition_module_lifecycle(
    module_id: str, body: ModuleLifecycleIn, ctx: Tenant, db: DbSession
):
    ctx.require(Perm.MODULES_CONFIGURE)
    spec = modules.get_spec(module_id)
    modules.configure(
        db,
        ctx,
        module_id,
        None,
        None,
        target_state=body.lifecycle_state,
        confirm=body.confirm,
    )
    _audit(
        db,
        ctx,
        "module.lifecycle_changed",
        "module",
        module_id,
        {"lifecycle_state": body.lifecycle_state},
    )
    db.commit()
    return _module_out(db, ctx, spec)


@router.get("/organizations/current/ai-tools", response_model=list[AiToolOut])
def list_ai_tools(ctx: Tenant, db: DbSession):
    return modules.ai_tools_for_org(db, ctx)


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
    return paginate(db, stmt.order_by(AuditEvent.id.desc()), paging)
