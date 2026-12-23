import uuid
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from fastapi.responses import JSONResponse

from app.core.context import DbSession, TenantContext
from app.core.csvio import CsvImportIn, CsvImportOut
from app.core.errors import PreconditionFailed, PreconditionRequired
from app.core.idempotency import run_idempotent
from app.core.modules import require_enabled
from app.core.paging import Paging, paginate
from app.core.permissions import Perm
from app.core.schemas import Page
from app.modules.finance import (
    amounts,
    dimensions,
    exchange,
    invoices,
    reports,
    service,
    settlement,
    tax,
)
from app.modules.finance.models import INVOICE_STATUSES, REQUEST_STATUSES, ExpenseRequest
from app.modules.finance.schemas import (
    AdjustmentCreate,
    AdjustmentOut,
    ApplyTaxIn,
    ApprovalStats,
    BudgetCreate,
    BudgetOut,
    BudgetUpdate,
    BudgetUtilizationOut,
    CategoryCreate,
    CategoryOut,
    CategoryUpdate,
    CostCenterCreate,
    CostCenterOut,
    CostCenterUpdate,
    CurrencyConvertIn,
    CurrencyConvertOut,
    DecisionIn,
    DelegationCreate,
    DelegationOut,
    ExchangeRateCreate,
    ExchangeRateOut,
    ExpenseRecordIn,
    ExpenseRecordOut,
    InvoiceCreate,
    InvoiceOut,
    InvoiceTransitionIn,
    PayoutIn,
    PolicyCreate,
    PolicyOut,
    PolicyStepOut,
    PolicyUpdate,
    ProjectCreate,
    ProjectOut,
    ProjectUpdate,
    ReassignIn,
    ReconcileIn,
    RejectIn,
    RequestCreate,
    RequestOut,
    RequestUpdate,
    StepOut,
    SummaryRow,
    TaxCalculateIn,
    TaxCalculateOut,
    TaxRuleCreate,
    TaxRuleOut,
    VarianceRow,
)

Ctx = Annotated[TenantContext, Depends(require_enabled(service.MODULE_ID))]


def build_router() -> APIRouter:
    r = APIRouter(prefix="/finance", tags=["finance"])

    def req_out(
        db, x: ExpenseRequest, with_steps=True, *, actual_override: int | None = None
    ) -> RequestOut:
        data = {
            c: getattr(x, c)
            for c in RequestOut.model_fields
            if c not in ("steps", "actual_amount_minor", "owed_minor")
        }
        actual = actual_override if actual_override is not None else amounts.actual_amount(db, x.id)
        return RequestOut(
            **data,
            actual_amount_minor=actual,
            owed_minor=actual - (x.paid_out_minor or 0),
            steps=[StepOut.model_validate(s) for s in service.steps_of(db, x)]
            if with_steps
            else [],
        )

    def policy_out(db, p, *, steps_override=None) -> PolicyOut:
        steps = steps_override if steps_override is not None else service.policy_steps(db, p.id)
        return PolicyOut(
            id=p.id,
            name=p.name,
            priority=p.priority,
            currency=p.currency,
            min_amount_minor=p.min_amount_minor,
            max_amount_minor=p.max_amount_minor,
            category_id=p.category_id,
            department_id=p.department_id,
            active=p.active,
            version=p.version,
            steps=[PolicyStepOut(position=s.position, role=s.role, scope=s.scope) for s in steps],
        )

    # ---------------------------------------------------------- configuration

    @r.get("/categories", response_model=list[CategoryOut])
    def list_categories(ctx: Ctx, db: DbSession, include_archived: bool = False):
        return service.list_categories(db, ctx, include_archived)

    @r.post("/categories", status_code=201, response_model=CategoryOut)
    def create_category(body: CategoryCreate, ctx: Ctx, db: DbSession):
        c = service.create_category(db, ctx, body)
        db.commit()
        return c

    @r.patch("/categories/{category_id}", response_model=CategoryOut)
    def update_category(category_id: uuid.UUID, body: CategoryUpdate, ctx: Ctx, db: DbSession):
        c = service.update_category(db, ctx, category_id, body)
        db.commit()
        return c

    @r.get("/policies", response_model=list[PolicyOut])
    def list_policies(ctx: Ctx, db: DbSession):
        ctx.require(Perm.FINANCE_MANAGE_POLICIES)
        policies = service.list_policies(db, ctx)
        smap = service.policy_steps_map(db, [p.id for p in policies])
        return [policy_out(db, p, steps_override=smap[p.id]) for p in policies]

    @r.post("/policies", status_code=201, response_model=PolicyOut)
    def create_policy(body: PolicyCreate, ctx: Ctx, db: DbSession):
        p = service.create_policy(db, ctx, body)
        db.commit()
        return policy_out(db, p)

    @r.patch("/policies/{policy_id}", response_model=PolicyOut)
    def update_policy(policy_id: uuid.UUID, body: PolicyUpdate, ctx: Ctx, db: DbSession):
        p = service.update_policy(db, ctx, policy_id, body)
        db.commit()
        return policy_out(db, p)

    @r.get("/budgets", response_model=list[BudgetOut])
    def list_budgets(ctx: Ctx, db: DbSession, on: date | None = None):
        return service.list_budgets(db, ctx, on=on)

    @r.post("/budgets", status_code=201, response_model=BudgetOut)
    def create_budget(body: BudgetCreate, ctx: Ctx, db: DbSession):
        b = service.create_budget(db, ctx, body)
        db.commit()
        return b

    @r.patch("/budgets/{budget_id}", response_model=BudgetOut)
    def update_budget(budget_id: uuid.UUID, body: BudgetUpdate, ctx: Ctx, db: DbSession):
        b = service.update_budget(db, ctx, budget_id, body)
        db.commit()
        return b

    @r.delete("/budgets/{budget_id}", status_code=204)
    def delete_budget(budget_id: uuid.UUID, ctx: Ctx, db: DbSession):
        service.delete_budget(db, ctx, budget_id)
        db.commit()
        return Response(status_code=204)

    @r.get("/delegations", response_model=list[DelegationOut])
    def list_delegations(ctx: Ctx, db: DbSession):
        return service.list_delegations(db, ctx)

    @r.post("/delegations", status_code=201, response_model=DelegationOut)
    def create_delegation(body: DelegationCreate, ctx: Ctx, db: DbSession):
        d = service.create_delegation(db, ctx, body)
        db.commit()
        return d

    @r.post("/delegations/{delegation_id}/revoke", response_model=DelegationOut)
    def revoke_delegation(delegation_id: uuid.UUID, ctx: Ctx, db: DbSession):
        d = service.revoke_delegation(db, ctx, delegation_id)
        db.commit()
        return d

    # ---------------------------------------------------------- requests

    @r.get("/requests", response_model=Page[RequestOut])
    def list_requests(
        ctx: Ctx,
        db: DbSession,
        paging: Paging,
        status: Annotated[
            str | None, Query(pattern="^(" + "|".join(REQUEST_STATUSES) + ")$")
        ] = None,
        mine: bool = False,
        awaiting_my_approval: bool = False,
        event_id: uuid.UUID | None = None,
    ):
        items, total = service.list_requests(
            db,
            ctx,
            status=status,
            mine=mine,
            awaiting_my_approval=awaiting_my_approval,
            event_id=event_id,
            limit=paging.limit,
            offset=paging.offset,
        )
        amap = amounts.actual_amounts(db, [x.id for x in items])
        return Page(
            items=[req_out(db, x, with_steps=False, actual_override=amap[x.id]) for x in items],
            total=total,
            limit=paging.limit,
            offset=paging.offset,
        )

    @r.post("/requests", status_code=201, response_model=RequestOut)
    def create_request(
        body: RequestCreate,
        ctx: Ctx,
        db: DbSession,
        idempotency_key: Annotated[str | None, Header()] = None,
    ):
        code, payload, replayed = run_idempotent(
            db,
            ctx,
            "finance.requests.create",
            idempotency_key,
            body.model_dump(mode="json"),
            lambda: req_out(db, service.create_request(db, ctx, body)),
        )
        headers = {"ETag": f'"{payload["version"]}"'}
        if replayed:
            headers["Idempotent-Replayed"] = "true"
        return JSONResponse(payload, status_code=code, headers=headers)

    @r.post("/requests/import", response_model=CsvImportOut)
    def import_requests(
        body: CsvImportIn,
        ctx: Ctx,
        db: DbSession,
        idempotency_key: Annotated[str | None, Header()] = None,
    ):
        """Idempotency-Key makes a retried upload safe: rows have no natural key."""
        code, payload, replayed = run_idempotent(
            db,
            ctx,
            "finance.requests.import",
            idempotency_key,
            body.model_dump(mode="json"),
            lambda: service.import_requests(db, ctx, body),
        )
        headers = {"Idempotent-Replayed": "true"} if replayed else {}
        return JSONResponse(payload, status_code=200, headers=headers)

    @r.get("/requests/{request_id}", response_model=RequestOut)
    def get_request(request_id: uuid.UUID, ctx: Ctx, db: DbSession, response: Response):
        x = service.get_visible(db, ctx, request_id)
        response.headers["ETag"] = f'"{x.version}"'
        return req_out(db, x)

    @r.patch("/requests/{request_id}", response_model=RequestOut)
    def update_request(
        request_id: uuid.UUID,
        body: RequestUpdate,
        ctx: Ctx,
        db: DbSession,
        response: Response,
        if_match: Annotated[str | None, Header()] = None,
    ):
        if not if_match:
            raise PreconditionRequired("If-Match header with the request ETag is required")
        try:
            version = int(if_match.strip().removeprefix("W/").strip('"'))
        except ValueError:
            raise PreconditionFailed("Malformed If-Match header") from None
        x = service.update_request(db, ctx, request_id, body, version)
        db.commit()
        response.headers["ETag"] = f'"{x.version}"'
        return req_out(db, x)

    @r.post("/requests/{request_id}/submit", response_model=RequestOut)
    def submit(request_id: uuid.UUID, ctx: Ctx, db: DbSession):
        x = service.submit(db, ctx, request_id)
        db.commit()
        return req_out(db, x)

    @r.post("/requests/{request_id}/approve", response_model=RequestOut)
    def approve(request_id: uuid.UUID, ctx: Ctx, db: DbSession, body: DecisionIn | None = None):
        x = service.approve(
            db,
            ctx,
            request_id,
            body.comment if body else None,
            approved_amount_minor=body.approved_amount_minor if body else None,
        )
        db.commit()
        return req_out(db, x)

    @r.post("/requests/{request_id}/reassign", response_model=RequestOut)
    def reassign(request_id: uuid.UUID, body: ReassignIn, ctx: Ctx, db: DbSession):
        x = service.reassign_step(db, ctx, request_id, body)
        db.commit()
        return req_out(db, x)

    @r.post("/requests/{request_id}/reject", response_model=RequestOut)
    def reject(request_id: uuid.UUID, body: RejectIn, ctx: Ctx, db: DbSession):
        x = service.reject(db, ctx, request_id, body.comment)
        db.commit()
        return req_out(db, x)

    @r.post("/requests/{request_id}/revise", response_model=RequestOut)
    def revise(request_id: uuid.UUID, ctx: Ctx, db: DbSession):
        x = service.revise(db, ctx, request_id)
        db.commit()
        return req_out(db, x)

    @r.post("/requests/{request_id}/cancel", response_model=RequestOut)
    def cancel(request_id: uuid.UUID, ctx: Ctx, db: DbSession, body: DecisionIn | None = None):
        x = service.cancel(db, ctx, request_id, body.comment if body else None)
        db.commit()
        return req_out(db, x)

    @r.post("/requests/{request_id}/complete", response_model=RequestOut)
    def complete(request_id: uuid.UUID, ctx: Ctx, db: DbSession):
        x = service.complete(db, ctx, request_id)
        db.commit()
        return req_out(db, x)

    @r.get("/requests/{request_id}/expenses", response_model=list[ExpenseRecordOut])
    def list_expenses(request_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return service.expense_records(db, service.get_visible(db, ctx, request_id))

    @r.post("/requests/{request_id}/expenses", status_code=201, response_model=ExpenseRecordOut)
    def record_expense(
        request_id: uuid.UUID,
        body: ExpenseRecordIn,
        ctx: Ctx,
        db: DbSession,
        idempotency_key: Annotated[str | None, Header()] = None,
    ):
        code, payload, replayed = run_idempotent(
            db,
            ctx,
            f"finance.expenses.{request_id}",
            idempotency_key,
            body.model_dump(mode="json"),
            lambda: ExpenseRecordOut.model_validate(
                service.record_expense(db, ctx, request_id, body)
            ),
        )
        return JSONResponse(
            payload, status_code=code, headers={"Idempotent-Replayed": "true"} if replayed else None
        )

    @r.get("/requests/{request_id}/adjustments", response_model=list[AdjustmentOut])
    def list_adjustments(request_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return service.list_adjustments(db, ctx, request_id)

    @r.post("/requests/{request_id}/adjustments", status_code=201, response_model=AdjustmentOut)
    def record_adjustment(
        request_id: uuid.UUID,
        body: AdjustmentCreate,
        ctx: Ctx,
        db: DbSession,
        idempotency_key: Annotated[str | None, Header()] = None,
    ):
        code, payload, replayed = run_idempotent(
            db,
            ctx,
            f"finance.adjustments.{request_id}",
            idempotency_key,
            body.model_dump(mode="json"),
            lambda: AdjustmentOut.model_validate(
                service.record_adjustment(db, ctx, request_id, body)
            ),
        )
        return JSONResponse(
            payload, status_code=code, headers={"Idempotent-Replayed": "true"} if replayed else None
        )

    # ---------------------------------------------------------- tax adapters

    @r.get("/tax-rules", response_model=list[TaxRuleOut])
    def list_tax_rules(
        ctx: Ctx, db: DbSession, country_code: str | None = None, regime: str | None = None
    ):
        return tax.list_tax_rules(db, ctx, country_code=country_code, regime=regime)

    @r.post("/tax-rules", status_code=201, response_model=TaxRuleOut)
    def create_tax_rule(body: TaxRuleCreate, ctx: Ctx, db: DbSession):
        rule = tax.create_tax_rule(db, ctx, body)
        db.commit()
        return rule

    @r.post("/tax/calculate", response_model=TaxCalculateOut)
    def calculate_tax(body: TaxCalculateIn, ctx: Ctx, db: DbSession):
        return tax.calculate_tax(db, ctx, body)

    @r.post("/requests/{request_id}/apply-tax", response_model=RequestOut)
    def apply_tax_to_request(request_id: uuid.UUID, body: ApplyTaxIn, ctx: Ctx, db: DbSession):
        found = service.get_visible(db, ctx, request_id, lock=True)
        req = tax.apply_tax_to_request(db, ctx, found, body)
        db.commit()
        return req_out(db, req)

    # ---------------------------------------------------------- cost centers & projects (FN-02)

    @r.get("/cost-centers", response_model=list[CostCenterOut])
    def list_cost_centers(ctx: Ctx, db: DbSession, include_archived: bool = False):
        return dimensions.list_cost_centers(db, ctx, include_archived=include_archived)

    @r.post("/cost-centers", status_code=201, response_model=CostCenterOut)
    def create_cost_center(body: CostCenterCreate, ctx: Ctx, db: DbSession):
        cc = dimensions.create_cost_center(db, ctx, body)
        db.commit()
        return cc

    @r.patch("/cost-centers/{cost_center_id}", response_model=CostCenterOut)
    def update_cost_center(
        cost_center_id: uuid.UUID, body: CostCenterUpdate, ctx: Ctx, db: DbSession
    ):
        cc = dimensions.update_cost_center(db, ctx, cost_center_id, body)
        db.commit()
        return cc

    @r.get("/projects", response_model=list[ProjectOut])
    def list_projects(ctx: Ctx, db: DbSession, include_archived: bool = False):
        return dimensions.list_projects(db, ctx, include_archived=include_archived)

    @r.post("/projects", status_code=201, response_model=ProjectOut)
    def create_project(body: ProjectCreate, ctx: Ctx, db: DbSession):
        p = dimensions.create_project(db, ctx, body)
        db.commit()
        return p

    @r.patch("/projects/{project_id}", response_model=ProjectOut)
    def update_project(project_id: uuid.UUID, body: ProjectUpdate, ctx: Ctx, db: DbSession):
        p = dimensions.update_project(db, ctx, project_id, body)
        db.commit()
        return p

    # ---------------------------------------------------------- invoices (FN-09)

    @r.get("/invoices", response_model=Page[InvoiceOut])
    def list_invoices(
        ctx: Ctx,
        db: DbSession,
        paging: Paging,
        status: Annotated[
            str | None, Query(pattern="^(" + "|".join(INVOICE_STATUSES) + ")$")
        ] = None,
        request_id: uuid.UUID | None = None,
    ):
        return paginate(db, invoices.select_invoices(ctx, status, request_id), paging)

    @r.post("/invoices", status_code=201, response_model=InvoiceOut)
    def create_invoice(body: InvoiceCreate, ctx: Ctx, db: DbSession):
        inv = invoices.create_invoice(db, ctx, body)
        db.commit()
        return inv

    @r.post("/invoices/{invoice_id}/transition", response_model=InvoiceOut)
    def transition_invoice(
        invoice_id: uuid.UUID, body: InvoiceTransitionIn, ctx: Ctx, db: DbSession
    ):
        inv = invoices.transition_invoice(db, ctx, invoice_id, body)
        db.commit()
        return inv

    @r.post("/invoices/{invoice_id}/reconcile", response_model=InvoiceOut)
    def reconcile_invoice(invoice_id: uuid.UUID, ctx: Ctx, db: DbSession):
        inv = invoices.reconcile_invoice(db, ctx, invoice_id)
        db.commit()
        return inv

    # ---------------------------------------------------------- reconciliation & payouts (FN-10/11)

    @r.post("/expenses/{expense_id}/reconcile", response_model=ExpenseRecordOut)
    def reconcile_expense(expense_id: uuid.UUID, body: ReconcileIn, ctx: Ctx, db: DbSession):
        rec = settlement.reconcile_expense_record(db, ctx, expense_id, body)
        db.commit()
        return rec

    @r.post("/requests/{request_id}/payout", response_model=RequestOut)
    def update_payout(request_id: uuid.UUID, body: PayoutIn, ctx: Ctx, db: DbSession):
        req = settlement.record_payout(db, ctx, request_id, body)
        db.commit()
        return req_out(db, req)

    # ---------------------------------------------------------- exchange rates (FN-12)

    @r.get("/exchange-rates", response_model=Page[ExchangeRateOut])
    def list_exchange_rates(
        ctx: Ctx,
        db: DbSession,
        paging: Paging,
        base_currency: str | None = None,
        quote_currency: str | None = None,
    ):
        return paginate(db, exchange.select_rates(ctx, base_currency, quote_currency), paging)

    @r.post("/exchange-rates", status_code=201, response_model=ExchangeRateOut)
    def create_exchange_rate(body: ExchangeRateCreate, ctx: Ctx, db: DbSession):
        fx = exchange.create_exchange_rate(db, ctx, body)
        db.commit()
        return fx

    @r.post("/exchange-rates/convert", response_model=CurrencyConvertOut)
    def convert_currency(body: CurrencyConvertIn, ctx: Ctx, db: DbSession):
        return exchange.convert_currency(db, ctx, body)

    # ---------------------------------------------------------- reports

    @r.get("/reports/summary", response_model=list[SummaryRow])
    def report_summary(
        ctx: Ctx,
        db: DbSession,
        group_by: Literal["category", "department", "status", "event"],
        starts: Annotated[date | None, Query(alias="from")] = None,
        ends: Annotated[date | None, Query(alias="to")] = None,
    ):
        return reports.summary(db, ctx, group_by=group_by, starts=starts, ends=ends)

    @r.get("/reports/budgets", response_model=list[BudgetUtilizationOut])
    def report_budgets(ctx: Ctx, db: DbSession, on: date | None = None):
        budgets = service.list_budgets(db, ctx, on=on)
        out = []
        reserved = service.reserves_pending(db, ctx.org_id)
        for b in budgets:
            u = amounts.budget_usage(db, b, reserve_pending=reserved)
            out.append(
                BudgetUtilizationOut.model_validate(
                    {
                        **BudgetOut.model_validate(b).model_dump(),
                        **u,
                        "remaining_minor": b.limit_minor - u["used_minor"],
                        "utilization_percent": round(100 * u["used_minor"] / b.limit_minor, 2),
                    }
                )
            )
        return out

    @r.get("/reports/approvals", response_model=ApprovalStats)
    def report_approvals(
        ctx: Ctx,
        db: DbSession,
        starts: Annotated[date | None, Query(alias="from")] = None,
        ends: Annotated[date | None, Query(alias="to")] = None,
    ):
        return reports.approval_stats(db, ctx, starts, ends)

    @r.get("/reports/variance", response_model=list[VarianceRow])
    def report_variance(
        ctx: Ctx,
        db: DbSession,
        starts: Annotated[date | None, Query(alias="from")] = None,
        ends: Annotated[date | None, Query(alias="to")] = None,
    ):
        return reports.variance_report(db, ctx, starts=starts, ends=ends)

    @r.get("/reports/export.csv", response_class=Response)
    def export_csv(
        ctx: Ctx,
        db: DbSession,
        starts: Annotated[date | None, Query(alias="from")] = None,
        ends: Annotated[date | None, Query(alias="to")] = None,
    ):
        return Response(
            reports.export_accounting_csv(db, ctx, starts=starts, ends=ends),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="finance-export.csv"'},
        )

    return r
