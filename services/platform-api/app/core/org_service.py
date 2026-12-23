"""Shared core organization helpers callable by business modules without importing routers."""

import uuid

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.core.db import session_factory
from app.core.errors import UnprocessableEntity
from app.core.models import Department, Membership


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
