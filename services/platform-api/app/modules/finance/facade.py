"""Finance's side of `app.core.contracts`."""

import uuid
from datetime import date

from sqlalchemy.orm import Session

from app.core.context import TenantContext
from app.modules.finance import service
from app.modules.finance.schemas import RequestCreate
from app.modules.finance.service import (
    cancel_linked_request,
    check_linked_spend,
    record_linked_adjustment,
    record_linked_expense,
)

__all__ = [
    "cancel_linked_request",
    "check_linked_spend",
    "record_linked_adjustment",
    "record_linked_expense",
    "request_approval",
    "require_category",
]


def require_category(db: Session, org_id: uuid.UUID, category_id: uuid.UUID) -> None:
    service.get_active_category(db, org_id, category_id)


def request_approval(
    db: Session,
    ctx: TenantContext,
    *,
    title: str,
    description: str,
    category_id: uuid.UUID,
    department_id: uuid.UUID | None,
    event_id: uuid.UUID | None,
    amount_minor: int,
    expected_on: date,
) -> uuid.UUID:
    r = service.create_request(
        db,
        ctx,
        RequestCreate(
            title=title[:200],
            description=description,
            category_id=category_id,
            department_id=department_id,
            event_id=event_id,
            estimated_amount_minor=amount_minor,
            expected_on=expected_on,
        ),
    )
    service.submit(db, ctx, r.id)
    return r.id
