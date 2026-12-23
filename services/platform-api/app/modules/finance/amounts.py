"""What was spent and what is spoken for."""

import uuid

from sqlalchemy import case, func, select, true

from app.modules.finance.models import (
    OPEN,
    Budget,
    ExpenseAdjustment,
    ExpenseRecord,
    ExpenseRequest,
    Invoice,
)

RECORDED = (
    select(ExpenseRecord.request_id, func.sum(ExpenseRecord.amount_minor).label("amt"))
    .group_by(ExpenseRecord.request_id)
    .subquery()
)
ADJUSTED = (
    select(ExpenseAdjustment.request_id, func.sum(ExpenseAdjustment.amount_minor).label("amt"))
    .group_by(ExpenseAdjustment.request_id)
    .subquery()
)


def net_actual():
    """Needs outer joins to RECORDED and ADJUSTED."""
    return func.coalesce(RECORDED.c.amt, 0) + func.coalesce(ADJUSTED.c.amt, 0)


def budget_usage(db, b: Budget, *, reserve_pending: bool = False) -> dict[str, int]:
    actual = net_actual()
    row = db.execute(
        select(
            func.coalesce(
                func.sum(
                    case(
                        (
                            ExpenseRequest.status == "APPROVED",
                            func.greatest(ExpenseRequest.approved_amount_minor, actual),
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(case((ExpenseRequest.status == "COMPLETED", actual), else_=0)), 0
            ),
            func.coalesce(
                func.sum(
                    case(
                        (ExpenseRequest.status.in_(("APPROVED", "COMPLETED")), actual),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (ExpenseRequest.status.in_(OPEN), ExpenseRequest.estimated_amount_minor),
                        else_=0,
                    )
                ),
                0,
            ),
        )
        .select_from(ExpenseRequest)
        .outerjoin(RECORDED, RECORDED.c.request_id == ExpenseRequest.id)
        .outerjoin(ADJUSTED, ADJUSTED.c.request_id == ExpenseRequest.id)
        .where(
            ExpenseRequest.organization_id == b.organization_id,
            ExpenseRequest.currency == b.currency,
            ExpenseRequest.status.in_(("APPROVED", "COMPLETED") + OPEN),
            ExpenseRequest.expected_on >= b.period_start,
            ExpenseRequest.expected_on < b.period_end,
            ExpenseRequest.department_id == b.department_id if b.department_id else true(),
            ExpenseRequest.category_id == b.category_id if b.category_id else true(),
            ExpenseRequest.cost_center_id == b.cost_center_id if b.cost_center_id else true(),
            ExpenseRequest.project_id == b.project_id if b.project_id else true(),
        )
    ).one()
    committed, completed_actual, actual_all, pending = (int(x) for x in row)
    # Actual spend on open approvals is already part of committed. Only the
    # unused portion of those commitments is added to actual spend.
    outstanding = committed + completed_actual - actual_all
    reserved = pending if reserve_pending else 0
    return {
        "pending_minor": pending,
        "reserved_pending_minor": reserved,
        "outstanding_minor": outstanding,
        "committed_minor": committed,
        "actual_minor": actual_all,
        "used_minor": reserved + outstanding + actual_all,
    }


def actual_amounts(db, request_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    """Expenses plus adjustments of each request, in two queries however many there are."""
    out: dict[uuid.UUID, int] = dict.fromkeys(request_ids, 0)
    if request_ids:
        for model in (ExpenseRecord, ExpenseAdjustment):
            for request_id, amount in db.execute(
                select(model.request_id, func.sum(model.amount_minor))
                .where(model.request_id.in_(request_ids))
                .group_by(model.request_id)
            ):
                out[request_id] += int(amount)
    return out


def actual_amount(db, request_id: uuid.UUID) -> int:
    return actual_amounts(db, [request_id])[request_id]


def unsettled_invoices(db, request_id: uuid.UUID) -> dict[str, int]:
    """Invoices not paid or voided yet: how many, and how much of them is approved."""
    count, reserved = db.execute(
        select(
            func.count(),
            func.coalesce(
                func.sum(case((Invoice.status == "APPROVED", Invoice.amount_minor), else_=0)), 0
            ),
        ).where(Invoice.request_id == request_id, Invoice.status.not_in(("PAID", "VOID")))
    ).one()
    return {"count": count, "reserved_minor": int(reserved)}
