"""Shared core organization helpers callable by business modules without importing routers."""

import uuid

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.core import modules
from app.core.context import TenantContext
from app.core.db import session_factory
from app.core.errors import UnprocessableEntity
from app.core.models import Department, Membership
from app.core.permissions import perm_name, role_permissions


def require_department(db: Session, org_id: uuid.UUID, department_id: uuid.UUID) -> Department:
    d = db.scalar(
        select(Department).where(
            Department.organization_id == org_id, Department.id == department_id
        )
    )
    if d is None:
        raise UnprocessableEntity(
            "Unknown department",
            code="unknown_department",
            details={"department_id": str(department_id)},
        )
    return d


def active_elsewhere(user_id: uuid.UUID, org_id: uuid.UUID) -> bool:
    """Whether another organization still has this person as an active member.

    Row-level security hides other organizations' memberships from a tenant request, so
    this asks in a session of its own instead of the caller's.
    """
    with session_factory()() as own:
        return bool(
            own.scalar(
                select(
                    exists().where(
                        Membership.user_id == user_id,
                        Membership.organization_id != org_id,
                        Membership.status == "ACTIVE",
                    )
                )
            )
        )


def access_snapshot(db: Session, ctx: TenantContext) -> dict:
    """What the caller may do here, as the AI service and the web app receive it."""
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
