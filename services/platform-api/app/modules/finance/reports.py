"""Finance reports and the accounting export."""

import csv
import io
from datetime import date

from sqlalchemy import Date, String, case, cast, func, select

from app.core import csvio
from app.core.errors import Forbidden
from app.core.models import Department
from app.core.permissions import Perm
from app.modules.finance.amounts import ADJUSTED, RECORDED, net_actual
from app.modules.finance.models import (
    OPEN,
    Category,
    ExpenseAdjustment,
    ExpenseRecord,
    ExpenseRequest,
)


def summary(db, ctx, *, group_by: str, starts: date | None, ends: date | None):
    if not ctx.has_any_scope(Perm.FINANCE_VIEW_REPORTS):
        raise Forbidden("Missing permission: finance.view_reports", code="permission_denied")
    key = {
        "category": Category.name,
        "department": Department.name,
        "status": ExpenseRequest.status,
        "event": cast(ExpenseRequest.event_id, String),
    }[group_by]
    actual = net_actual()
    active_req = ExpenseRequest.status.not_in(("CANCELLED", "REJECTED"))
    # FN2: exclude CANCELLED and REJECTED from estimated_minor and approved_minor.
    stmt = (
        select(
            key.label("key"),
            ExpenseRequest.currency,
            func.count(),
            func.coalesce(
                func.sum(case((active_req, ExpenseRequest.estimated_amount_minor), else_=0)), 0
            ),
            func.coalesce(
                func.sum(case((active_req, ExpenseRequest.approved_amount_minor), else_=0)), 0
            ),
            func.sum(actual),
        )
        .select_from(ExpenseRequest)
        .join(Category, Category.id == ExpenseRequest.category_id)
        .outerjoin(Department, Department.id == ExpenseRequest.department_id)
        .outerjoin(RECORDED, RECORDED.c.request_id == ExpenseRequest.id)
        .outerjoin(ADJUSTED, ADJUSTED.c.request_id == ExpenseRequest.id)
        .where(ExpenseRequest.organization_id == ctx.org_id, ExpenseRequest.status != "DRAFT")
    )
    if not ctx.has_org_wide(Perm.FINANCE_VIEW_REPORTS):
        stmt = stmt.where(
            ExpenseRequest.department_id.in_(ctx.scoped_departments(Perm.FINANCE_VIEW_REPORTS))
        )
    if starts:
        stmt = stmt.where(ExpenseRequest.expected_on >= starts)
    if ends:
        stmt = stmt.where(ExpenseRequest.expected_on < ends)
    stmt = stmt.group_by(key, ExpenseRequest.currency).order_by(key, ExpenseRequest.currency)
    return [
        {
            "key": k,
            "currency": c,
            "requests": n,
            "estimated_minor": int(e),
            "approved_minor": int(a),
            "actual_minor": int(x),
        }
        for k, c, n, e, a, x in db.execute(stmt)
    ]


def approval_stats(db, ctx, starts: date | None, ends: date | None) -> dict:
    # FN10: allow department-scoped FINANCE_VIEW_REPORTS.
    if not ctx.has_any_scope(Perm.FINANCE_VIEW_REPORTS):
        raise Forbidden("Missing permission: finance.view_reports", code="permission_denied")
    stmt = select(
        ExpenseRequest.status,
        func.count(),
        func.avg(func.extract("epoch", ExpenseRequest.decided_at - ExpenseRequest.submitted_at)),
    ).where(ExpenseRequest.organization_id == ctx.org_id, ExpenseRequest.submitted_at.isnot(None))
    if not ctx.has_org_wide(Perm.FINANCE_VIEW_REPORTS):
        stmt = stmt.where(
            ExpenseRequest.department_id.in_(ctx.scoped_departments(Perm.FINANCE_VIEW_REPORTS))
        )
    if starts:
        stmt = stmt.where(ExpenseRequest.submitted_at >= starts)
    if ends:
        stmt = stmt.where(ExpenseRequest.submitted_at < ends)
    rows = {s: (n, avg) for s, n, avg in db.execute(stmt.group_by(ExpenseRequest.status))}
    decided = [
        (n, avg)
        for s, (n, avg) in rows.items()
        if s in ("APPROVED", "COMPLETED", "REJECTED") and avg is not None
    ]
    total = sum(n for n, _ in decided)
    avg_h = (sum(n * float(a) for n, a in decided) / total / 3600) if total else None
    return {
        "pending": sum(rows.get(s, (0, None))[0] for s in OPEN),
        "approved": sum(rows.get(s, (0, None))[0] for s in ("APPROVED", "COMPLETED")),
        "rejected": rows.get("REJECTED", (0, None))[0],
        "cancelled": rows.get("CANCELLED", (0, None))[0],
        "avg_hours_to_decision": round(avg_h, 2) if avg_h is not None else None,
    }


def variance_report(db, ctx, starts: date | None = None, ends: date | None = None) -> list[dict]:
    if not ctx.has_any_scope(Perm.FINANCE_VIEW_REPORTS):
        raise Forbidden("Missing permission: finance.view_reports", code="permission_denied")
    actual = net_actual()
    stmt = (
        select(
            ExpenseRequest.id,
            ExpenseRequest.title,
            ExpenseRequest.currency,
            ExpenseRequest.status,
            ExpenseRequest.estimated_amount_minor,
            func.coalesce(ExpenseRequest.approved_amount_minor, 0),
            actual,
        )
        .select_from(ExpenseRequest)
        .outerjoin(RECORDED, RECORDED.c.request_id == ExpenseRequest.id)
        .outerjoin(ADJUSTED, ADJUSTED.c.request_id == ExpenseRequest.id)
        .where(
            ExpenseRequest.organization_id == ctx.org_id,
            ExpenseRequest.status.in_(("APPROVED", "COMPLETED")),
        )
    )
    if not ctx.has_org_wide(Perm.FINANCE_VIEW_REPORTS):
        stmt = stmt.where(
            ExpenseRequest.department_id.in_(ctx.scoped_departments(Perm.FINANCE_VIEW_REPORTS))
        )
    if starts:
        stmt = stmt.where(ExpenseRequest.expected_on >= starts)
    if ends:
        stmt = stmt.where(ExpenseRequest.expected_on < ends)
    out = []
    for rid, title, cur, status, est, app_amt, act in db.execute(
        stmt.order_by(ExpenseRequest.expected_on, ExpenseRequest.id)
    ):
        app_i, act_i = int(app_amt), int(act)
        var = act_i - app_i
        pct = round(100.0 * var / app_i, 2) if app_i else 0.0
        out.append(
            {
                "request_id": rid,
                "title": title,
                "currency": cur,
                "status": status,
                "estimated_minor": int(est),
                "approved_minor": app_i,
                "actual_minor": act_i,
                "variance_minor": var,
                "variance_percent": pct,
            }
        )
    return out


def export_accounting_csv(db, ctx, starts: date | None = None, ends: date | None = None) -> str:
    if not ctx.has_any_scope(Perm.FINANCE_VIEW_REPORTS):
        raise Forbidden("Missing permission: finance.view_reports", code="permission_denied")
    stmt = (
        select(ExpenseRecord, ExpenseRequest, Category.name, Department.name)
        .join(ExpenseRequest, ExpenseRequest.id == ExpenseRecord.request_id)
        .join(Category, Category.id == ExpenseRequest.category_id)
        .outerjoin(Department, Department.id == ExpenseRequest.department_id)
        .where(ExpenseRecord.organization_id == ctx.org_id)
    )
    # A correction belongs to the day it was made, in the organization's time zone.
    corrected_on = cast(
        func.timezone(ctx.organization.timezone, ExpenseAdjustment.created_at), Date
    )
    adj_stmt = (
        select(ExpenseAdjustment, corrected_on, ExpenseRequest, Category.name, Department.name)
        .join(ExpenseRequest, ExpenseRequest.id == ExpenseAdjustment.request_id)
        .join(Category, Category.id == ExpenseRequest.category_id)
        .outerjoin(Department, Department.id == ExpenseRequest.department_id)
        .where(ExpenseAdjustment.organization_id == ctx.org_id)
    )
    if not ctx.has_org_wide(Perm.FINANCE_VIEW_REPORTS):
        scoped = ctx.scoped_departments(Perm.FINANCE_VIEW_REPORTS)
        stmt = stmt.where(ExpenseRequest.department_id.in_(scoped))
        adj_stmt = adj_stmt.where(ExpenseRequest.department_id.in_(scoped))
    if starts:
        stmt = stmt.where(ExpenseRecord.incurred_on >= starts)
        adj_stmt = adj_stmt.where(corrected_on >= starts)
    if ends:
        stmt = stmt.where(ExpenseRecord.incurred_on < ends)
        adj_stmt = adj_stmt.where(corrected_on < ends)

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        [
            "entry_type",
            "entry_id",
            "request_id",
            "request_title",
            "category",
            "department",
            "date",
            "currency",
            "amount_minor",
            "external_ref",
            "receipt_ref",
            "note",
        ]
    )
    for rec, req, cat_name, dept_name in db.execute(
        stmt.order_by(ExpenseRecord.incurred_on, ExpenseRecord.created_at)
    ):
        w.writerow(
            [
                "EXPENSE",
                str(rec.id),
                str(req.id),
                csvio.safe(req.title),
                csvio.safe(cat_name),
                csvio.safe(dept_name or ""),
                rec.incurred_on.isoformat(),
                rec.currency,
                rec.amount_minor,
                csvio.safe(rec.external_ref or ""),
                csvio.safe(rec.receipt_ref or ""),
                csvio.safe(rec.note),
            ]
        )
    for adj, on, req, cat_name, dept_name in db.execute(
        adj_stmt.order_by(ExpenseAdjustment.created_at)
    ):
        w.writerow(
            [
                adj.kind,
                str(adj.id),
                str(req.id),
                csvio.safe(req.title),
                csvio.safe(cat_name),
                csvio.safe(dept_name or ""),
                on.isoformat(),
                adj.currency,
                adj.amount_minor,
                csvio.safe(adj.external_ref or ""),
                "",
                csvio.safe(adj.reason),
            ]
        )
    return buf.getvalue()
