"""Shared core organization helpers callable by business modules without importing routers."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import UnprocessableEntity
from app.core.models import Department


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
