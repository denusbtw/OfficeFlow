"""Finance & approvals domain logic. Services flush, the HTTP layer commits.

Request lifecycle (all transitions explicit):

  DRAFT --submit--> PENDING_APPROVAL --approve(step 1 of n>1)--> PARTIALLY_APPROVED
  PENDING_APPROVAL | PARTIALLY_APPROVED --approve(last step)--> APPROVED
  PENDING_APPROVAL | PARTIALLY_APPROVED --reject--> REJECTED --revise--> DRAFT
  APPROVED --complete (>=1 expense record)--> COMPLETED
  DRAFT | PENDING_APPROVAL | PARTIALLY_APPROVED | APPROVED(no records) --cancel--> CANCELLED
"""

import csv
import io
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import String, and_, case, cast, exists, false, func, or_, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.core import audit, contracts, csvio, domain_events, modules, outbox
from app.core.context import TenantContext
from app.core.errors import (
    Conflict,
    Forbidden,
    InvalidState,
    NotFound,
    PreconditionFailed,
    UnprocessableEntity,
)
from app.core.models import Department, Membership, RoleAssignment
from app.core.money import parse_major
from app.core.permissions import Perm, Role, role_permissions
from app.modules.finance.models import (
    ApprovalPolicy,
    ApprovalPolicyStep,
    ApprovalStep,
    Budget,
    Category,
    Delegation,
    ExpenseAdjustment,
    ExpenseRecord,
    ExpenseRequest,
    TaxRule,
)
from app.modules.finance.schemas import (
    AdjustmentCreate,
    BudgetCreate,
    BudgetUpdate,
    CategoryCreate,
    CategoryUpdate,
    DelegationCreate,
    ExpenseRecordIn,
    FinanceSettings,
    PolicyCreate,
    PolicyUpdate,
    ReassignIn,
    RequestCreate,
    RequestUpdate,
    TaxCalculateIn,
    TaxRuleCreate,
)

MODULE_ID = "finance"
OPEN = ("PENDING_APPROVAL", "PARTIALLY_APPROVED")
CANCELLABLE = ("DRAFT", "PENDING_APPROVAL", "PARTIALLY_APPROVED", "APPROVED")
# Built-in fallback when no configured policy matches: one organization-wide admin step.
FALLBACK_STEPS = [(Role.ORG_ADMIN.value, "ORGANIZATION")]

EV_SUBMITTED = "finance.request_submitted"
EV_STEP_PENDING = "finance.approval_step_pending"
EV_APPROVED = "finance.request_approved"
EV_REJECTED = "finance.request_rejected"
EV_CANCELLED = "finance.request_cancelled"
EV_DEADLOCKED = "finance.approval_deadlocked"
EV_EVENT_CANCELLED_WITH_SPEND = "finance.event_cancelled_with_spend"
# In-process, same transaction: lets other modules react to final decisions.
DECIDED = "finance.request_decided"
CANCELLED_EVENT = "finance.request_cancelled"


def _settings(db, org_id: uuid.UUID) -> FinanceSettings:
    return modules.module_settings(db, org_id, MODULE_ID)  # type: ignore[return-value]


def _audit(db, ctx, action, entity_type, entity_id, data=None):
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


def _emit(db, ctx, event_type, payload):
    outbox.emit(
        db,
        organization_id=ctx.org_id,
        event_type=event_type,
        payload=payload,
        correlation_id=ctx.correlation_id,
    )


# ------------------------------------------------------------------ public cross-module API


def get_active_category(db: Session, org_id: uuid.UUID, category_id: uuid.UUID) -> Category:
    """Public contract for other modules validating a finance category."""
    c = db.scalar(
        select(Category).where(Category.organization_id == org_id, Category.id == category_id)
    )
    if c is None or c.archived:
        raise UnprocessableEntity("Unknown category", code="unknown_category")
    return c


def cancel_linked_request(
    db: Session,
    org_id: uuid.UUID,
    request_id: uuid.UUID,
    reason: str,
    *,
    actor_user_id: uuid.UUID | None = None,
    correlation_id: str | None = None,
) -> bool:
    """Public contract for sibling modules (e.g. food) cancelling a linked request."""
    r = db.scalar(
        select(ExpenseRequest)
        .where(ExpenseRequest.organization_id == org_id, ExpenseRequest.id == request_id)
        .with_for_update()
    )
    if r is None or not _cancel(db, r, reason):
        return False
    db.flush()
    audit.record(
        db,
        action="finance.request_cancelled",
        entity_type="finance_request",
        entity_id=r.id,
        organization_id=org_id,
        actor_user_id=actor_user_id,
        correlation_id=correlation_id,
        data={"reason": reason},
    )
    outbox.emit(
        db,
        organization_id=org_id,
        event_type=EV_CANCELLED,
        payload={"request_id": str(r.id), "reason": reason},
        correlation_id=correlation_id,
    )
    domain_events.publish(
        db,
        CANCELLED_EVENT,
        {"organization_id": org_id, "request_id": r.id, "reason": reason},
    )
    return True


def check_linked_spend(
    db: Session, org_id: uuid.UUID, request_id: uuid.UUID, total_minor: int
) -> None:
    """Public contract: refuse a change that would push a linked request's spend
    past its approved amount (plus tolerance) or past a budget."""
    r = db.scalar(
        select(ExpenseRequest)
        .where(ExpenseRequest.organization_id == org_id, ExpenseRequest.id == request_id)
        .with_for_update()
    )
    if r is None or r.status != "APPROVED" or r.approved_amount_minor is None:
        return
    settings = _settings(db, org_id)
    approved = r.approved_amount_minor
    ceiling = approved * (100 + settings.overspend_tolerance_percent) // 100
    if total_minor > ceiling:
        raise Conflict(
            "This would exceed the approved amount; a new approval is needed",
            code="overspend",
            details={"ceiling_minor": ceiling, "total_minor": total_minor},
        )
    if settings.enforce_budgets:
        _budget_check(db, org_id, r, max(0, total_minor - approved))


def record_linked_expense(
    db: Session,
    org_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    amount_minor: int,
    currency: str,
    incurred_on: date,
    note: str,
    external_ref: str | None,
    actor_user_id: uuid.UUID,
    correlation_id: str | None = None,
    auto_complete: bool = False,
) -> ExpenseRecord | None:
    """Public contract for sibling modules recording actual spend on a linked request."""
    if amount_minor <= 0:
        return None
    r = db.scalar(
        select(ExpenseRequest)
        .where(ExpenseRequest.organization_id == org_id, ExpenseRequest.id == request_id)
        .with_for_update()
    )
    if r is None or r.status != "APPROVED" or r.currency != currency:
        return None
    rec = ExpenseRecord(
        organization_id=org_id,
        request_id=r.id,
        amount_minor=amount_minor,
        currency=currency,
        incurred_on=incurred_on,
        note=note[:500],
        external_ref=external_ref,
        recorded_by_user_id=actor_user_id,
    )
    db.add(rec)
    db.flush()
    audit.record(
        db,
        action="finance.expense_recorded",
        entity_type="finance_request",
        entity_id=r.id,
        organization_id=org_id,
        actor_user_id=actor_user_id,
        correlation_id=correlation_id,
        data={"amount_minor": rec.amount_minor, "external_ref": rec.external_ref},
    )
    if auto_complete:
        r.status = "COMPLETED"
        db.flush()
        audit.record(
            db,
            action="finance.request_completed",
            entity_type="finance_request",
            entity_id=r.id,
            organization_id=org_id,
            actor_user_id=actor_user_id,
            correlation_id=correlation_id,
            data={"actual_minor": actual_amount(db, r.id)},
        )
    return rec


def record_linked_adjustment(
    db: Session,
    org_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    kind: str,
    amount_minor: int,
    currency: str,
    reason: str,
    actor_user_id: uuid.UUID,
    correlation_id: str | None = None,
) -> ExpenseAdjustment | None:
    """Public contract for sibling modules recording a refund/adjustment on a linked request."""
    if amount_minor == 0:
        return None
    r = db.scalar(
        select(ExpenseRequest)
        .where(ExpenseRequest.organization_id == org_id, ExpenseRequest.id == request_id)
        .with_for_update()
    )
    if r is None or r.status not in ("APPROVED", "COMPLETED") or r.currency != currency:
        return None
    signed = -abs(amount_minor) if kind == "REFUND" else amount_minor
    cur = actual_amount(db, r.id)
    if cur + signed < 0:
        signed = -cur
    if signed == 0:
        return None
    adj = ExpenseAdjustment(
        organization_id=org_id,
        request_id=r.id,
        kind=kind,
        amount_minor=signed,
        currency=currency,
        reason=reason[:500],
        recorded_by_user_id=actor_user_id,
    )
    db.add(adj)
    db.flush()
    audit.record(
        db,
        action="finance.expense_adjusted",
        entity_type="finance_request",
        entity_id=r.id,
        organization_id=org_id,
        actor_user_id=actor_user_id,
        correlation_id=correlation_id,
        data={"kind": kind, "amount_minor": signed, "reason": reason},
    )
    return adj


# ------------------------------------------------------------------ configuration


def _category(db, ctx, category_id, *, allow_archived=False) -> Category:
    c = db.scalar(
        select(Category).where(Category.organization_id == ctx.org_id, Category.id == category_id)
    )
    if c is None or (c.archived and not allow_archived):
        raise UnprocessableEntity("Unknown category", code="unknown_category")
    return c


def _department(db, ctx, department_id) -> None:
    if (
        department_id is not None
        and db.scalar(
            select(Department.id).where(
                Department.organization_id == ctx.org_id, Department.id == department_id
            )
        )
        is None
    ):
        raise UnprocessableEntity("Unknown department", code="unknown_department")


def list_categories(db, ctx, include_archived=False):
    stmt = select(Category).where(Category.organization_id == ctx.org_id)
    if not include_archived:
        stmt = stmt.where(Category.archived.is_(False))
    return db.scalars(stmt.order_by(Category.name)).all()


def create_category(db, ctx, body: CategoryCreate) -> Category:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    c = Category(organization_id=ctx.org_id, name=body.name)
    db.add(c)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Category already exists", code="category_exists") from None
    _audit(db, ctx, "finance.category_created", "finance_category", c.id, {"name": c.name})
    return c


def update_category(db, ctx, category_id, body: CategoryUpdate) -> Category:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    c = _category(db, ctx, category_id, allow_archived=True)
    for k, v in body.model_dump(exclude_unset=True).items():
        if v is None:
            raise UnprocessableEntity(f"{k} cannot be null")
        setattr(c, k, v)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Category already exists", code="category_exists") from None
    _audit(db, ctx, "finance.category_updated", "finance_category", c.id)
    return c


def policy_steps(db, policy_id) -> list[ApprovalPolicyStep]:
    return db.scalars(
        select(ApprovalPolicyStep)
        .where(ApprovalPolicyStep.policy_id == policy_id)
        .order_by(ApprovalPolicyStep.position)
    ).all()


def policy_steps_map(db, policy_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[ApprovalPolicyStep]]:
    out: dict[uuid.UUID, list[ApprovalPolicyStep]] = {pid: [] for pid in policy_ids}
    if not policy_ids:
        return out
    for s in db.scalars(
        select(ApprovalPolicyStep)
        .where(ApprovalPolicyStep.policy_id.in_(policy_ids))
        .order_by(ApprovalPolicyStep.policy_id, ApprovalPolicyStep.position)
    ):
        out[s.policy_id].append(s)
    return out


def list_policies(db, ctx):
    return db.scalars(
        select(ApprovalPolicy)
        .where(ApprovalPolicy.organization_id == ctx.org_id)
        .order_by(ApprovalPolicy.priority.desc())
    ).all()


def create_policy(db, ctx, body: PolicyCreate) -> ApprovalPolicy:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    if body.category_id:
        _category(db, ctx, body.category_id)
    _department(db, ctx, body.department_id)
    for s in body.steps:
        if Perm.FINANCE_APPROVE.value not in role_permissions(s.role):
            raise UnprocessableEntity(
                f"Role {s.role} cannot approve finance requests", code="role_cannot_approve"
            )
    p = ApprovalPolicy(
        organization_id=ctx.org_id, **body.model_dump(exclude={"steps"}, mode="json")
    )
    db.add(p)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Another policy has this priority", code="priority_taken") from None
    for i, s in enumerate(body.steps, start=1):
        db.add(ApprovalPolicyStep(policy_id=p.id, position=i, role=s.role, scope=s.scope))
    db.flush()
    _audit(db, ctx, "finance.policy_created", "finance_policy", p.id, body.model_dump(mode="json"))
    return p


def update_policy(db, ctx, policy_id, body: PolicyUpdate) -> ApprovalPolicy:
    """Only name and active flag are mutable; thresholds and steps are replaced by
    creating a new policy, which keeps the decision history interpretable."""
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    p = db.scalar(
        select(ApprovalPolicy).where(
            ApprovalPolicy.organization_id == ctx.org_id, ApprovalPolicy.id == policy_id
        )
    )
    if p is None:
        raise NotFound("Policy not found")
    for k, v in body.model_dump(exclude_unset=True).items():
        if v is None:
            raise UnprocessableEntity(f"{k} cannot be null")
        setattr(p, k, v)
    p.version += 1
    db.flush()
    _audit(
        db,
        ctx,
        "finance.policy_updated",
        "finance_policy",
        p.id,
        body.model_dump(exclude_unset=True),
    )
    return p


# ------------------------------------------------------------------ budgets


def list_budgets(db, ctx, on: date | None = None) -> list[Budget]:
    if not (ctx.has_any_scope(Perm.FINANCE_VIEW_REPORTS) or ctx.has(Perm.FINANCE_MANAGE_POLICIES)):
        raise Forbidden("Missing permission: finance.view_reports", code="permission_denied")
    stmt = select(Budget).where(Budget.organization_id == ctx.org_id)
    if not (
        ctx.has_org_wide(Perm.FINANCE_VIEW_REPORTS)
        or ctx.has_org_wide(Perm.FINANCE_MANAGE_POLICIES)
    ):
        scoped = ctx.scoped_departments(Perm.FINANCE_VIEW_REPORTS)
        stmt = stmt.where(Budget.department_id.in_(scoped))
    if on:
        stmt = stmt.where(Budget.period_start <= on, Budget.period_end > on)
    return list(db.scalars(stmt.order_by(Budget.period_start, Budget.name)))


def create_budget(db, ctx, body: BudgetCreate) -> Budget:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    if body.category_id:
        _category(db, ctx, body.category_id)
    if body.cost_center_id is not None:
        from app.modules.finance import extensions

        extensions.require_cost_center(db, ctx.org_id, body.cost_center_id)
    if body.project_id is not None:
        from app.modules.finance import extensions

        extensions.require_project(db, ctx.org_id, body.project_id)
    _department(db, ctx, body.department_id)
    b = Budget(organization_id=ctx.org_id, **body.model_dump(mode="json"))
    db.add(b)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict(
            "A budget with this scope and start already exists", code="budget_exists"
        ) from None
    _audit(db, ctx, "finance.budget_created", "finance_budget", b.id, body.model_dump(mode="json"))
    return b


def update_budget(db, ctx, budget_id: uuid.UUID, body: BudgetUpdate) -> Budget:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    b = db.scalar(
        select(Budget)
        .where(Budget.organization_id == ctx.org_id, Budget.id == budget_id)
        .with_for_update()
    )
    if b is None:
        raise NotFound("Budget not found")
    changes = body.model_dump(exclude_unset=True)
    for k, v in changes.items():
        if v is None:
            raise UnprocessableEntity(f"{k} cannot be null")
        setattr(b, k, v)
    if b.period_end <= b.period_start:
        raise UnprocessableEntity("period_end must be after period_start")
    db.flush()
    _audit(
        db,
        ctx,
        "finance.budget_updated",
        "finance_budget",
        b.id,
        {k: str(v) for k, v in changes.items()},
    )
    return b


def delete_budget(db, ctx, budget_id: uuid.UUID) -> None:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    b = db.scalar(
        select(Budget)
        .where(Budget.organization_id == ctx.org_id, Budget.id == budget_id)
        .with_for_update()
    )
    if b is None:
        raise NotFound("Budget not found")
    name = b.name
    db.delete(b)
    db.flush()
    _audit(db, ctx, "finance.budget_deleted", "finance_budget", budget_id, {"name": name})


# ------------------------------------------------------------------ authority


@dataclass(frozen=True)
class Authority:
    role: str
    department_id: uuid.UUID | None
    on_behalf_of: uuid.UUID | None  # None = own authority


def authorities(db, ctx: TenantContext, now: datetime | None = None) -> list[Authority]:
    now = now or datetime.now(UTC)
    own = [Authority(r.value, d, None) for r, d in ctx.assignments]
    rows = db.execute(
        select(Delegation.delegator_user_id, RoleAssignment.role, RoleAssignment.department_id)
        .join(
            Membership,
            and_(
                Membership.organization_id == Delegation.organization_id,
                Membership.user_id == Delegation.delegator_user_id,
            ),
        )
        .join(RoleAssignment, RoleAssignment.membership_id == Membership.id)
        .where(
            Delegation.organization_id == ctx.org_id,
            Delegation.delegate_user_id == ctx.user_id,
            Delegation.revoked_at.is_(None),
            Delegation.starts_at <= now,
            Delegation.ends_at > now,
            Membership.status == "ACTIVE",
        )
    ).all()
    return own + [Authority(r, d, u) for u, r, d in rows]


def _covers(a: Authority, step: ApprovalStep, req: ExpenseRequest) -> bool:
    if a.role != step.role:
        return False
    if a.department_id is None:
        return True
    return step.scope == "REQUEST_DEPARTMENT" and a.department_id == req.department_id


def _round_deciders(db, req: ExpenseRequest) -> set[uuid.UUID]:
    out: set[uuid.UUID] = set()
    for by, of in db.execute(
        select(ApprovalStep.decided_by_user_id, ApprovalStep.on_behalf_of_user_id).where(
            ApprovalStep.request_id == req.id,
            ApprovalStep.round == req.approval_round,
            ApprovalStep.status == "APPROVED",
        )
    ):
        out |= {x for x in (by, of) if x}
    return out


def pick_authority(
    db, ctx, req: ExpenseRequest, step: ApprovalStep, settings: FinanceSettings
) -> tuple[Authority | None, str | None]:
    """Returns (authority, None) or (None, reason_code)."""
    candidates = [a for a in authorities(db, ctx) if _covers(a, step, req)]
    if not candidates:
        return None, "not_an_approver"
    if not settings.allow_self_approval:
        candidates = [
            a
            for a in candidates
            if ctx.user_id != req.requester_user_id and a.on_behalf_of != req.requester_user_id
        ]
        if not candidates:
            return None, "self_approval_forbidden"
    if settings.distinct_approvers:
        used = _round_deciders(db, req)
        candidates = [
            a for a in candidates if ctx.user_id not in used and a.on_behalf_of not in used
        ]
        if not candidates:
            return None, "approver_already_decided"
    candidates.sort(key=lambda a: a.on_behalf_of is not None)  # own authority first
    return candidates[0], None


def eligible_users(
    db: Session, org_id: uuid.UUID, req: ExpenseRequest, step: ApprovalStep
) -> set[uuid.UUID]:
    """Users who could act on `step` right now (holders and their active delegates).
    FN5: respects `allow_self_approval` setting."""
    settings = _settings(db, org_id)
    scope_ok: Any = RoleAssignment.department_id.is_(None)
    if step.scope == "REQUEST_DEPARTMENT" and req.department_id is not None:
        scope_ok = or_(scope_ok, RoleAssignment.department_id == req.department_id)
    holders = set(
        db.scalars(
            select(Membership.user_id)
            .join(RoleAssignment, RoleAssignment.membership_id == Membership.id)
            .where(
                Membership.organization_id == org_id,
                Membership.status == "ACTIVE",
                Membership.kind == "MEMBER",
                RoleAssignment.role == step.role,
                scope_ok,
            )
        )
    )
    now = datetime.now(UTC)
    delegators = holders if settings.allow_self_approval else (holders - {req.requester_user_id})
    delegates: set[uuid.UUID] = set()
    if delegators:
        delegates = set(
            db.scalars(
                select(Delegation.delegate_user_id)
                .join(
                    Membership,
                    and_(
                        Membership.organization_id == Delegation.organization_id,
                        Membership.user_id == Delegation.delegate_user_id,
                    ),
                )
                .where(
                    Delegation.organization_id == org_id,
                    Delegation.delegator_user_id.in_(delegators),
                    Delegation.revoked_at.is_(None),
                    Delegation.starts_at <= now,
                    Delegation.ends_at > now,
                    Membership.status == "ACTIVE",
                    Membership.kind == "MEMBER",
                )
            )
        )
    users = holders | delegates
    if not settings.allow_self_approval:
        users -= {req.requester_user_id}
    return users


def create_delegation(db, ctx, body: DelegationCreate) -> Delegation:
    if not ctx.has_any_scope(Perm.FINANCE_APPROVE):
        raise Forbidden("Only approvers can delegate approval authority", code="permission_denied")
    if body.delegate_user_id == ctx.user_id:
        raise UnprocessableEntity("Cannot delegate to yourself", code="self_delegation")
    # FN9: reject delegating to SERVICE accounts.
    if (
        db.scalar(
            select(Membership.id).where(
                Membership.organization_id == ctx.org_id,
                Membership.user_id == body.delegate_user_id,
                Membership.status == "ACTIVE",
                Membership.kind == "MEMBER",
            )
        )
        is None
    ):
        raise UnprocessableEntity("Delegate is not a member", code="unknown_users")
    d = Delegation(organization_id=ctx.org_id, delegator_user_id=ctx.user_id, **body.model_dump())
    db.add(d)
    db.flush()
    _audit(
        db,
        ctx,
        "finance.delegation_created",
        "finance_delegation",
        d.id,
        body.model_dump(mode="json"),
    )
    return d


def list_delegations(db, ctx):
    return db.scalars(
        select(Delegation)
        .where(
            Delegation.organization_id == ctx.org_id,
            or_(
                Delegation.delegator_user_id == ctx.user_id,
                Delegation.delegate_user_id == ctx.user_id,
            ),
        )
        .order_by(Delegation.starts_at)
    ).all()


def revoke_delegation(db, ctx, delegation_id) -> Delegation:
    d = db.scalar(
        select(Delegation).where(
            Delegation.organization_id == ctx.org_id,
            Delegation.id == delegation_id,
            Delegation.delegator_user_id == ctx.user_id,
        )
    )
    if d is None:
        raise NotFound("Delegation not found")
    if d.revoked_at is None:
        d.revoked_at = datetime.now(UTC)
        _audit(db, ctx, "finance.delegation_revoked", "finance_delegation", d.id)
    db.flush()
    return d


# ------------------------------------------------------------------ visibility


def _visibility(db, ctx: TenantContext):
    if ctx.has_org_wide(Perm.FINANCE_VIEW_REPORTS):
        return ExpenseRequest.organization_id == ctx.org_id
    scoped = ctx.scoped_departments(Perm.FINANCE_VIEW_REPORTS)
    decided = exists().where(
        ApprovalStep.request_id == ExpenseRequest.id,
        or_(
            ApprovalStep.decided_by_user_id == ctx.user_id,
            ApprovalStep.on_behalf_of_user_id == ctx.user_id,
        ),
    )
    auth_preds = []
    for a in authorities(db, ctx):
        pred = ApprovalStep.role == a.role
        if a.department_id is not None:
            pred = and_(
                pred,
                ApprovalStep.scope == "REQUEST_DEPARTMENT",
                ExpenseRequest.department_id == a.department_id,
            )
        auth_preds.append(pred)
    awaiting_me = (
        exists().where(
            ApprovalStep.request_id == ExpenseRequest.id,
            ApprovalStep.round == ExpenseRequest.approval_round,
            ApprovalStep.status == "PENDING",
            or_(*auth_preds),
        )
        if auth_preds
        else false()
    )
    return and_(
        ExpenseRequest.organization_id == ctx.org_id,
        or_(
            ExpenseRequest.requester_user_id == ctx.user_id,
            ExpenseRequest.department_id.in_(scoped) if scoped else false(),
            decided,
            awaiting_me,
        ),
    )


def get_visible(db, ctx, request_id, *, lock=False) -> ExpenseRequest:
    stmt = select(ExpenseRequest).where(ExpenseRequest.id == request_id, _visibility(db, ctx))
    if lock:
        stmt = stmt.with_for_update(of=ExpenseRequest)
    r = db.scalar(stmt)
    if r is None:
        raise NotFound("Request not found")
    return r


def steps_of(db, req: ExpenseRequest) -> list[ApprovalStep]:
    return db.scalars(
        select(ApprovalStep)
        .where(ApprovalStep.request_id == req.id)
        .order_by(ApprovalStep.round, ApprovalStep.position)
    ).all()


def actual_amount(db, request_id) -> int:
    """Net actual amount = sum(expense_records) + sum(expense_adjustments)."""
    rec_sum = int(
        db.scalar(
            select(func.coalesce(func.sum(ExpenseRecord.amount_minor), 0)).where(
                ExpenseRecord.request_id == request_id
            )
        )
    )
    adj_sum = int(
        db.scalar(
            select(func.coalesce(func.sum(ExpenseAdjustment.amount_minor), 0)).where(
                ExpenseAdjustment.request_id == request_id
            )
        )
    )
    return rec_sum + adj_sum


def actual_amounts_map(db, request_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    """Batch-load net actual amounts to avoid N+1 queries on list endpoints."""
    out: dict[uuid.UUID, int] = {rid: 0 for rid in request_ids}
    if not request_ids:
        return out
    for rid, amt in db.execute(
        select(ExpenseRecord.request_id, func.coalesce(func.sum(ExpenseRecord.amount_minor), 0))
        .where(ExpenseRecord.request_id.in_(request_ids))
        .group_by(ExpenseRecord.request_id)
    ):
        out[rid] += int(amt)
    for rid, amt in db.execute(
        select(
            ExpenseAdjustment.request_id,
            func.coalesce(func.sum(ExpenseAdjustment.amount_minor), 0),
        )
        .where(ExpenseAdjustment.request_id.in_(request_ids))
        .group_by(ExpenseAdjustment.request_id)
    ):
        out[rid] += int(amt)
    return out


def list_requests(
    db,
    ctx,
    *,
    status=None,
    mine=False,
    awaiting_my_approval=False,
    event_id=None,
    limit=50,
    offset=0,
):
    stmt = select(ExpenseRequest).where(_visibility(db, ctx))
    if status:
        stmt = stmt.where(ExpenseRequest.status == status)
    if mine:
        stmt = stmt.where(ExpenseRequest.requester_user_id == ctx.user_id)
    if event_id:
        stmt = stmt.where(ExpenseRequest.event_id == event_id)
    if awaiting_my_approval:
        # Exact rules (self-approval, distinct approvers) are evaluated in Python.
        settings = _settings(db, ctx.org_id)
        rows = db.scalars(
            stmt.where(ExpenseRequest.status.in_(OPEN)).order_by(
                ExpenseRequest.submitted_at, ExpenseRequest.id
            )
        ).all()
        ready = [
            r
            for r in rows
            if (s := current_step(db, r)) and pick_authority(db, ctx, r, s, settings)[0]
        ]
        return ready[offset : offset + limit], len(ready)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    items = db.scalars(
        stmt.order_by(ExpenseRequest.created_at.desc(), ExpenseRequest.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return items, total


# ------------------------------------------------------------------ requests


def _check_event(db, ctx, event_id) -> None:
    contracts.require_linkable_event(
        db, ctx, event_id, capability="finance", action="request budget for"
    )


def create_request(db, ctx, body: RequestCreate) -> ExpenseRequest:
    ctx.require(Perm.FINANCE_CREATE_REQUEST)
    _category(db, ctx, body.category_id)
    dept = body.department_id or ctx.membership.department_id
    if dept is not None and dept != ctx.membership.department_id:
        _department(db, ctx, dept)
        if not ctx.has(Perm.FINANCE_MANAGE_POLICIES, dept):
            raise Forbidden(
                "Cannot raise requests for another department", code="permission_denied"
            )
    if body.event_id:
        _check_event(db, ctx, body.event_id)
    if body.cost_center_id is not None:
        from app.modules.finance import extensions

        extensions.require_cost_center(db, ctx.org_id, body.cost_center_id)
    if body.project_id is not None:
        from app.modules.finance import extensions

        extensions.require_project(db, ctx.org_id, body.project_id)
    r = ExpenseRequest(
        organization_id=ctx.org_id,
        requester_user_id=ctx.user_id,
        department_id=dept,
        category_id=body.category_id,
        cost_center_id=body.cost_center_id,
        project_id=body.project_id,
        event_id=body.event_id,
        kind=body.kind.value,
        title=body.title,
        description=body.description,
        currency=body.currency or ctx.organization.currency,
        estimated_amount_minor=body.estimated_amount_minor,
        expected_on=body.expected_on,
    )
    db.add(r)
    db.flush()
    _audit(
        db,
        ctx,
        "finance.request_created",
        "finance_request",
        r.id,
        {"amount_minor": r.estimated_amount_minor, "currency": r.currency},
    )
    return r


IMPORT_COLUMNS = ("title", "category", "amount", "expected_on")
IMPORT_OPTIONAL = ("currency", "kind", "description")


def import_requests(db, ctx, body: csvio.CsvImportIn) -> csvio.CsvImportOut:
    """Each row becomes a DRAFT of the caller: approval rules still apply when it is
    submitted. Already spent money is not imported past an approval."""
    ctx.require(Perm.FINANCE_CREATE_REQUEST)
    categories = {
        name.casefold(): cid
        for cid, name in db.execute(
            select(Category.id, Category.name).where(
                Category.organization_id == ctx.org_id, Category.archived.is_(False)
            )
        )
    }

    def convert(row: dict[str, str]) -> RequestCreate:
        category = categories.get(row["category"].casefold())
        if category is None:
            raise ValueError(f"category: unknown category {row['category']!r}")
        currency = (row.get("currency") or ctx.organization.currency).upper()
        raw_payload: dict[str, Any] = {
            "title": row["title"],
            "description": row.get("description", ""),
            "category_id": category,
            "currency": currency,
            "estimated_amount_minor": parse_major(row["amount"], currency),
            "expected_on": row["expected_on"],
        }
        if row.get("kind"):
            raw_payload["kind"] = row["kind"].upper()
        return RequestCreate.model_validate(raw_payload)

    rows = csvio.parse(body.csv, required=IMPORT_COLUMNS, optional=IMPORT_OPTIONAL, convert=convert)
    if not body.dry_run:
        for _, request in rows:
            create_request(db, ctx, request)
    return csvio.CsvImportOut(dry_run=body.dry_run, created=len(rows))


def update_request(db, ctx, request_id, body: RequestUpdate, version: int) -> ExpenseRequest:
    r = get_visible(db, ctx, request_id, lock=True)
    if r.requester_user_id != ctx.user_id:
        raise Forbidden("Only the requester can edit the request", code="permission_denied")
    if r.version != version:
        raise PreconditionFailed(
            "Request was modified by someone else", details={"current_version": r.version}
        )
    if r.status != "DRAFT":
        raise InvalidState(f"Request in status {r.status} cannot be edited")
    changes = body.model_dump(exclude_unset=True)
    if "category_id" in changes:
        if body.category_id is None:
            raise UnprocessableEntity("category_id cannot be null")
        _category(db, ctx, body.category_id)
    if "cost_center_id" in changes and body.cost_center_id is not None:
        from app.modules.finance import extensions

        extensions.require_cost_center(db, ctx.org_id, body.cost_center_id)
    if "project_id" in changes and body.project_id is not None:
        from app.modules.finance import extensions

        extensions.require_project(db, ctx.org_id, body.project_id)
    # FN4: guard all NOT NULL fields (including description) and catch StaleDataError.
    nullable = {"cost_center_id", "project_id"}
    for k, v in changes.items():
        if v is None and k not in nullable:
            raise UnprocessableEntity(f"{k} cannot be null")
        setattr(r, k, v)
    try:
        db.flush()
    except StaleDataError:
        raise PreconditionFailed("Request was modified by someone else") from None
    _audit(
        db,
        ctx,
        "finance.request_updated",
        "finance_request",
        r.id,
        {k: str(v) for k, v in changes.items()},
    )
    return r


def match_policy(db, ctx, r: ExpenseRequest) -> ApprovalPolicy | None:
    amt = r.estimated_amount_minor
    return db.scalar(
        select(ApprovalPolicy)
        .where(
            ApprovalPolicy.organization_id == ctx.org_id,
            ApprovalPolicy.active.is_(True),
            ApprovalPolicy.currency == r.currency,
            ApprovalPolicy.min_amount_minor <= amt,
            or_(ApprovalPolicy.max_amount_minor.is_(None), ApprovalPolicy.max_amount_minor > amt),
            or_(ApprovalPolicy.category_id.is_(None), ApprovalPolicy.category_id == r.category_id),
            or_(
                ApprovalPolicy.department_id.is_(None),
                ApprovalPolicy.department_id == r.department_id,
            ),
        )
        .order_by(ApprovalPolicy.priority.desc())
        .limit(1)
    )


def current_step(db, r: ExpenseRequest) -> ApprovalStep | None:
    return db.scalar(
        select(ApprovalStep)
        .where(
            ApprovalStep.request_id == r.id,
            ApprovalStep.round == r.approval_round,
            ApprovalStep.status == "PENDING",
        )
        .order_by(ApprovalStep.position)
        .limit(1)
    )


def _require_requester(ctx, r):
    if r.requester_user_id != ctx.user_id:
        raise Forbidden("Only the requester can do this", code="permission_denied")


def submit(db, ctx, request_id) -> ExpenseRequest:
    r = get_visible(db, ctx, request_id, lock=True)
    _require_requester(ctx, r)
    if r.status != "DRAFT":
        raise InvalidState(f"Cannot submit a request in status {r.status}")
    if r.expected_on < date.today() and r.kind == "PURCHASE":
        raise UnprocessableEntity(
            "Purchase date is in the past; use a reimbursement", code="expected_date_in_past"
        )
    policy = match_policy(db, ctx, r)
    spec = [(s.role, s.scope) for s in policy_steps(db, policy.id)] if policy else FALLBACK_STEPS
    r.approval_round += 1
    steps = [
        ApprovalStep(
            organization_id=ctx.org_id,
            request_id=r.id,
            round=r.approval_round,
            position=i,
            role=role,
            scope=scope,
            status="PENDING" if i == 1 else "WAITING",
        )
        for i, (role, scope) in enumerate(spec, start=1)
    ]
    db.add_all(steps)
    db.flush()
    # FN6: validate ALL policy steps at submit, not only step 1.
    for st in steps:
        if not eligible_users(db, ctx.org_id, r, st):
            raise Conflict(
                "Nobody is able to approve this request under the current policy",
                code="no_eligible_approver",
                details={"role": st.role, "position": st.position},
            )
    r.policy_id = policy.id if policy else None
    r.status, r.status_reason = "PENDING_APPROVAL", None
    r.submitted_at, r.decided_at = datetime.now(UTC), None
    db.flush()
    _audit(
        db,
        ctx,
        "finance.request_submitted",
        "finance_request",
        r.id,
        {
            "policy_id": str(r.policy_id) if r.policy_id else "fallback",
            "steps": [s.role for s in steps],
            "round": r.approval_round,
        },
    )
    _emit(db, ctx, EV_SUBMITTED, {"request_id": str(r.id), "step_id": str(steps[0].id)})
    return r


def _decide(db, ctx, request_id, comment) -> tuple[ExpenseRequest, ApprovalStep, Authority]:
    r = get_visible(db, ctx, request_id, lock=True)
    if r.status not in OPEN:
        raise InvalidState(f"Request in status {r.status} is not awaiting approval")
    step = current_step(db, r)
    if step is None:  # pragma: no cover - invariant: open requests have a pending step
        raise InvalidState("No pending approval step")
    auth, reason = pick_authority(db, ctx, r, step, _settings(db, ctx.org_id))
    if auth is None:
        raise Forbidden(
            "You cannot decide this approval step",
            code=reason,
            details={"step_role": step.role, "step_scope": step.scope},
        )
    step.decided_by_user_id = ctx.user_id
    step.on_behalf_of_user_id = auth.on_behalf_of
    step.comment = comment
    step.decided_at = datetime.now(UTC)
    return r, step, auth


def _budget_check(db, org_id: uuid.UUID, r: ExpenseRequest, additional_minor: int) -> None:
    if additional_minor <= 0:
        return
    budgets = db.scalars(
        select(Budget)
        .where(
            Budget.organization_id == org_id,
            Budget.currency == r.currency,
            Budget.period_start <= r.expected_on,
            Budget.period_end > r.expected_on,
            or_(Budget.department_id.is_(None), Budget.department_id == r.department_id),
            or_(Budget.category_id.is_(None), Budget.category_id == r.category_id),
        )
        .order_by(Budget.id)
        .with_for_update()  # serialises concurrent final approvals & expense recordings
    ).all()
    for b in budgets:
        used = budget_usage(db, b)["used_minor"]
        if used + additional_minor > b.limit_minor:
            raise Conflict(
                "This action would exceed a budget",
                code="budget_exceeded",
                details={
                    "budget_id": str(b.id),
                    "limit_minor": b.limit_minor,
                    "used_minor": used,
                    "requested_minor": additional_minor,
                },
            )


def approve(
    db, ctx, request_id, comment=None, *, approved_amount_minor: int | None = None
) -> ExpenseRequest:
    r, step, auth = _decide(db, ctx, request_id, comment)
    step.status = "APPROVED"
    nxt = db.scalar(
        select(ApprovalStep)
        .where(
            ApprovalStep.request_id == r.id,
            ApprovalStep.round == r.approval_round,
            ApprovalStep.status == "WAITING",
        )
        .order_by(ApprovalStep.position)
        .limit(1)
    )
    if nxt is not None:
        if approved_amount_minor is not None:
            raise UnprocessableEntity(
                "approved_amount_minor can only be set on the final approval step",
                code="not_final_step",
            )
        nxt.status = "PENDING"
        r.status = "PARTIALLY_APPROVED"
        db.flush()
        _emit(db, ctx, EV_STEP_PENDING, {"request_id": str(r.id), "step_id": str(nxt.id)})
    else:
        # FN11: allow approving a reduced amount <= estimated_amount_minor.
        final_amount = r.estimated_amount_minor
        if approved_amount_minor is not None:
            if approved_amount_minor > r.estimated_amount_minor:
                raise UnprocessableEntity(
                    "approved_amount_minor cannot exceed estimated_amount_minor",
                    code="approved_exceeds_estimated",
                )
            final_amount = approved_amount_minor
        if _settings(db, ctx.org_id).enforce_budgets:
            _budget_check(db, ctx.org_id, r, final_amount)
        r.status = "APPROVED"
        r.approved_amount_minor = final_amount
        r.decided_at = datetime.now(UTC)
        db.flush()
        _emit(db, ctx, EV_APPROVED, {"request_id": str(r.id)})
        domain_events.publish(
            db, DECIDED, {"organization_id": ctx.org_id, "request_id": r.id, "status": "APPROVED"}
        )
    _audit(
        db,
        ctx,
        "finance.step_approved",
        "finance_request",
        r.id,
        {
            "step": step.position,
            "role": step.role,
            "comment": comment,
            "approved_amount_minor": r.approved_amount_minor,
            "on_behalf_of": str(auth.on_behalf_of) if auth.on_behalf_of else None,
            "status": r.status,
        },
    )
    return r


def reassign_step(db, ctx, request_id, body: ReassignIn) -> ExpenseRequest:
    """Allow ORG_ADMIN (organization.manage) to reassign a deadlocked pending step."""
    ctx.require(Perm.ORGANIZATION_MANAGE)
    if Perm.FINANCE_APPROVE.value not in role_permissions(body.role):
        raise UnprocessableEntity(
            f"Role {body.role} cannot approve finance requests", code="role_cannot_approve"
        )
    r = get_visible(db, ctx, request_id, lock=True)
    if r.status not in OPEN:
        raise InvalidState(f"Request in status {r.status} is not awaiting approval")
    step = current_step(db, r)
    if step is None:
        raise InvalidState("No pending approval step")
    old_role, old_scope = step.role, step.scope
    step.role = body.role.value
    step.scope = body.scope.value
    db.flush()
    if not eligible_users(db, ctx.org_id, r, step):
        raise Conflict(
            "No eligible approvers exist for the reassigned role/scope",
            code="no_eligible_approver",
            details={"role": step.role},
        )
    _audit(
        db,
        ctx,
        "finance.step_reassigned",
        "finance_request",
        r.id,
        {
            "step": step.position,
            "from_role": old_role,
            "from_scope": old_scope,
            "to_role": step.role,
            "to_scope": step.scope,
            "reason": body.reason,
        },
    )
    _emit(db, ctx, EV_STEP_PENDING, {"request_id": str(r.id), "step_id": str(step.id)})
    return r


def reject(db, ctx, request_id, comment: str) -> ExpenseRequest:
    r, step, auth = _decide(db, ctx, request_id, comment)
    step.status = "REJECTED"
    db.execute(
        update(ApprovalStep)
        .where(
            ApprovalStep.request_id == r.id,
            ApprovalStep.round == r.approval_round,
            ApprovalStep.status == "WAITING",
        )
        .values(status="SKIPPED")
    )
    r.status, r.status_reason, r.decided_at = "REJECTED", comment, datetime.now(UTC)
    db.flush()
    _audit(
        db,
        ctx,
        "finance.step_rejected",
        "finance_request",
        r.id,
        {
            "step": step.position,
            "role": step.role,
            "comment": comment,
            "on_behalf_of": str(auth.on_behalf_of) if auth.on_behalf_of else None,
        },
    )
    _emit(db, ctx, EV_REJECTED, {"request_id": str(r.id), "comment": comment})
    domain_events.publish(
        db, DECIDED, {"organization_id": ctx.org_id, "request_id": r.id, "status": "REJECTED"}
    )
    return r


def revise(db, ctx, request_id) -> ExpenseRequest:
    r = get_visible(db, ctx, request_id, lock=True)
    _require_requester(ctx, r)
    if r.status != "REJECTED":
        raise InvalidState(f"Cannot revise a request in status {r.status}")
    r.status = "DRAFT"
    db.flush()
    _audit(db, ctx, "finance.request_revised", "finance_request", r.id)
    return r


def _cancel(db, r: ExpenseRequest, reason: str) -> bool:
    if r.status not in CANCELLABLE:
        return False
    if r.status == "APPROVED" and actual_amount(db, r.id) > 0:
        return False
    db.execute(
        update(ApprovalStep)
        .where(ApprovalStep.request_id == r.id, ApprovalStep.status.in_(("PENDING", "WAITING")))
        .values(status="SKIPPED")
    )
    r.status, r.status_reason = "CANCELLED", reason
    return True


def cancel(db, ctx, request_id, reason=None) -> ExpenseRequest:
    r = get_visible(db, ctx, request_id, lock=True)
    if not (r.requester_user_id == ctx.user_id or ctx.has_org_wide(Perm.FINANCE_MANAGE_POLICIES)):
        raise Forbidden("Only the requester can cancel the request", code="permission_denied")
    if not _cancel(db, r, reason or "cancelled"):
        raise InvalidState(
            f"Request in status {r.status} cannot be cancelled"
            + (" (expenses already recorded)" if r.status == "APPROVED" else "")
        )
    db.flush()
    _audit(db, ctx, "finance.request_cancelled", "finance_request", r.id, {"reason": reason})
    # FN3: emit outbox & domain event so linked modules (food) react cleanly.
    _emit(db, ctx, EV_CANCELLED, {"request_id": str(r.id), "reason": reason})
    domain_events.publish(
        db,
        CANCELLED_EVENT,
        {"organization_id": ctx.org_id, "request_id": r.id, "reason": reason},
    )
    return r


def _can_record(ctx, r) -> bool:
    return r.requester_user_id == ctx.user_id or ctx.has_org_wide(Perm.FINANCE_MANAGE_POLICIES)


def record_expense(db, ctx, request_id, body: ExpenseRecordIn) -> ExpenseRecord:
    r = get_visible(db, ctx, request_id, lock=True)
    if not _can_record(ctx, r):
        raise Forbidden(
            "Only the requester or finance can record expenses", code="permission_denied"
        )
    if r.status != "APPROVED":
        raise InvalidState(f"Cannot record expenses for a request in status {r.status}")
    if body.currency != r.currency:
        raise UnprocessableEntity(
            "Expense currency must match the request currency; no conversion is performed",
            code="currency_mismatch",
        )
    settings = _settings(db, ctx.org_id)
    tol = settings.overspend_tolerance_percent
    approved = r.approved_amount_minor or 0
    ceiling = approved * (100 + tol) // 100
    current = actual_amount(db, r.id)
    total = current + body.amount_minor
    if total > ceiling:
        raise Conflict(
            "Recorded expenses would exceed the approved amount",
            code="overspend",
            details={
                "approved_minor": approved,
                "ceiling_minor": ceiling,
                "total_minor": total,
            },
        )
    # FN1: enforce Budget.limit_minor under row lock if actuals push past reserved commitment.
    if settings.enforce_budgets:
        already_counted = max(approved, current)
        delta = max(0, total - already_counted)
        if delta > 0:
            _budget_check(db, ctx.org_id, r, delta)
    rec = ExpenseRecord(
        organization_id=ctx.org_id,
        request_id=r.id,
        recorded_by_user_id=ctx.user_id,
        **body.model_dump(),
    )
    db.add(rec)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict(
            "An expense with this external reference is already recorded", code="duplicate_expense"
        ) from None
    _audit(
        db,
        ctx,
        "finance.expense_recorded",
        "finance_request",
        r.id,
        {
            "amount_minor": rec.amount_minor,
            "external_ref": rec.external_ref,
            "receipt_ref": rec.receipt_ref,
        },
    )
    return rec


def list_adjustments(db, ctx, request_id) -> list[ExpenseAdjustment]:
    r = get_visible(db, ctx, request_id)
    return list(
        db.scalars(
            select(ExpenseAdjustment)
            .where(ExpenseAdjustment.request_id == r.id)
            .order_by(ExpenseAdjustment.created_at)
        )
    )


def record_adjustment(db, ctx, request_id, body: AdjustmentCreate) -> ExpenseAdjustment:
    """Record a corrective ADJUSTMENT or REFUND while leaving original ExpenseRecord immutable."""
    r = get_visible(db, ctx, request_id, lock=True)
    # Separation of duties: corrections are made by finance, never by the requester.
    if r.requester_user_id == ctx.user_id or not ctx.has_org_wide(Perm.FINANCE_MANAGE_POLICIES):
        raise Forbidden(
            "Only finance staff other than the requester can record adjustments",
            code="permission_denied",
        )
    if r.status not in ("APPROVED", "COMPLETED"):
        raise InvalidState(f"Cannot record adjustments for a request in status {r.status}")
    if body.currency != r.currency:
        raise UnprocessableEntity(
            "Adjustment currency must match the request currency", code="currency_mismatch"
        )
    if body.expense_record_id is not None:
        rec = db.scalar(
            select(ExpenseRecord.id).where(
                ExpenseRecord.id == body.expense_record_id, ExpenseRecord.request_id == r.id
            )
        )
        if rec is None:
            raise UnprocessableEntity("Unknown expense_record_id for this request")
    signed = -abs(body.amount_minor) if body.kind == "REFUND" else body.amount_minor
    current = actual_amount(db, r.id)
    new_total = current + signed
    if new_total < 0:
        raise UnprocessableEntity(
            "Adjustment/refund cannot reduce net actual spending below zero",
            code="negative_actual_amount",
            details={"current_minor": current, "adjustment_minor": signed},
        )
    settings = _settings(db, ctx.org_id)
    if signed > 0:
        approved = r.approved_amount_minor or 0
        ceiling = approved * (100 + settings.overspend_tolerance_percent) // 100
        if new_total > ceiling:
            raise Conflict(
                "Adjustment would exceed approved amount tolerance",
                code="overspend",
                details={"ceiling_minor": ceiling, "total_minor": new_total},
            )
        if settings.enforce_budgets:
            already = max(approved, current) if r.status == "APPROVED" else current
            delta = max(0, new_total - already)
            if delta > 0:
                _budget_check(db, ctx.org_id, r, delta)
    adj = ExpenseAdjustment(
        organization_id=ctx.org_id,
        request_id=r.id,
        expense_record_id=body.expense_record_id,
        kind=body.kind,
        amount_minor=signed,
        currency=body.currency,
        reason=body.reason,
        external_ref=body.external_ref,
        recorded_by_user_id=ctx.user_id,
    )
    db.add(adj)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict(
            "An adjustment with this external reference is already recorded",
            code="duplicate_adjustment",
        ) from None
    _audit(
        db,
        ctx,
        "finance.expense_adjusted",
        "finance_request",
        r.id,
        {"kind": adj.kind, "amount_minor": adj.amount_minor, "reason": adj.reason},
    )
    return adj


def complete(db, ctx, request_id) -> ExpenseRequest:
    r = get_visible(db, ctx, request_id, lock=True)
    if not _can_record(ctx, r):
        raise Forbidden(
            "Only the requester or finance can complete the request", code="permission_denied"
        )
    if r.status != "APPROVED":
        raise InvalidState(f"Cannot complete a request in status {r.status}")
    if actual_amount(db, r.id) == 0:
        raise InvalidState(
            "Record at least one expense before completing", code="no_expenses_recorded"
        )
    r.status = "COMPLETED"
    db.flush()
    _audit(
        db,
        ctx,
        "finance.request_completed",
        "finance_request",
        r.id,
        {"actual_minor": actual_amount(db, r.id)},
    )
    return r


def expense_records(db, r) -> list[ExpenseRecord]:
    return db.scalars(
        select(ExpenseRecord)
        .where(ExpenseRecord.request_id == r.id)
        .order_by(ExpenseRecord.created_at)
    ).all()


# ------------------------------------------------------------------ reports

_REC_SUM = (
    select(ExpenseRecord.request_id, func.sum(ExpenseRecord.amount_minor).label("amt"))
    .group_by(ExpenseRecord.request_id)
    .subquery()
)
_ADJ_SUM = (
    select(ExpenseAdjustment.request_id, func.sum(ExpenseAdjustment.amount_minor).label("amt"))
    .group_by(ExpenseAdjustment.request_id)
    .subquery()
)


def _net_actual_expr():
    return func.coalesce(_REC_SUM.c.amt, 0) + func.coalesce(_ADJ_SUM.c.amt, 0)


def budget_usage(db, b: Budget) -> dict[str, int]:
    actual = _net_actual_expr()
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
        .outerjoin(_REC_SUM, _REC_SUM.c.request_id == ExpenseRequest.id)
        .outerjoin(_ADJ_SUM, _ADJ_SUM.c.request_id == ExpenseRequest.id)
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
    return {
        "pending_minor": pending,
        "committed_minor": committed,
        "actual_minor": actual_all,
        "used_minor": committed + completed_actual,
    }


def summary(db, ctx, *, group_by: str, starts: date | None, ends: date | None):
    if not ctx.has_any_scope(Perm.FINANCE_VIEW_REPORTS):
        raise Forbidden("Missing permission: finance.view_reports", code="permission_denied")
    key = {
        "category": Category.name,
        "department": Department.name,
        "status": ExpenseRequest.status,
        "event": cast(ExpenseRequest.event_id, String),
    }[group_by]
    actual = _net_actual_expr()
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
        .outerjoin(_REC_SUM, _REC_SUM.c.request_id == ExpenseRequest.id)
        .outerjoin(_ADJ_SUM, _ADJ_SUM.c.request_id == ExpenseRequest.id)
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
    actual = _net_actual_expr()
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
        .outerjoin(_REC_SUM, _REC_SUM.c.request_id == ExpenseRequest.id)
        .outerjoin(_ADJ_SUM, _ADJ_SUM.c.request_id == ExpenseRequest.id)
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
    adj_stmt = (
        select(ExpenseAdjustment, ExpenseRequest, Category.name, Department.name)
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
        adj_stmt = adj_stmt.where(ExpenseRequest.expected_on >= starts)
    if ends:
        stmt = stmt.where(ExpenseRecord.incurred_on < ends)
        adj_stmt = adj_stmt.where(ExpenseRequest.expected_on < ends)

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
    for adj, req, cat_name, dept_name in db.execute(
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
                adj.created_at.date().isoformat(),
                adj.currency,
                adj.amount_minor,
                csvio.safe(adj.external_ref or ""),
                "",
                csvio.safe(adj.reason),
            ]
        )
    return buf.getvalue()


# ------------------------------------------------------------------ tax adapters


def list_tax_rules(db, ctx, country_code: str | None = None, regime: str | None = None):
    stmt = select(TaxRule).where(TaxRule.organization_id == ctx.org_id)
    if country_code:
        stmt = stmt.where(TaxRule.country_code == country_code.upper())
    if regime:
        stmt = stmt.where(TaxRule.regime == regime)
    return list(
        db.scalars(
            stmt.order_by(
                TaxRule.country_code,
                TaxRule.regime,
                TaxRule.effective_from.desc(),
                TaxRule.version.desc(),
            )
        )
    )


def create_tax_rule(db, ctx, body: TaxRuleCreate) -> TaxRule:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    max_ver = db.scalar(
        select(func.coalesce(func.max(TaxRule.version), 0)).where(
            TaxRule.organization_id == ctx.org_id,
            TaxRule.country_code == body.country_code,
            TaxRule.regime == body.regime,
        )
    )
    rule = TaxRule(
        organization_id=ctx.org_id,
        version=int(max_ver) + 1,
        created_by_user_id=ctx.user_id,
        **body.model_dump(),
    )
    db.add(rule)
    db.flush()
    _audit(
        db,
        ctx,
        "finance.tax_rule_created",
        "finance_tax_rule",
        rule.id,
        {
            "country_code": rule.country_code,
            "regime": rule.regime,
            "version": rule.version,
            "rate_percent": str(rule.rate_percent),
            "is_verified_legal": rule.is_verified_legal,
        },
    )
    return rule


def calculate_tax(db, ctx, body: TaxCalculateIn) -> dict:
    rule = db.scalar(
        select(TaxRule)
        .where(
            TaxRule.organization_id == ctx.org_id,
            TaxRule.country_code == body.country_code,
            TaxRule.regime == body.regime,
            TaxRule.currency == body.currency,
            TaxRule.active.is_(True),
            TaxRule.effective_from <= body.on_date,
            or_(TaxRule.effective_to.is_(None), TaxRule.effective_to > body.on_date),
        )
        .order_by(TaxRule.effective_from.desc(), TaxRule.version.desc())
        .limit(1)
    )
    if rule is None:
        raise NotFound("No active tax rule matches the given country, regime, currency, and date")
    if body.official_filing and not rule.is_verified_legal:
        raise Forbidden(
            "Unverified tax rule cannot be used for official filing",
            code="unverified_tax_rule",
            details={"rule_id": str(rule.id), "version": rule.version},
        )
    # Exact Decimal arithmetic with ROUND_HALF_UP (never binary float!).
    pct_tax = (
        Decimal(body.amount_minor) * Decimal(str(rule.rate_percent)) / Decimal("100")
    ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    tax_minor = int(pct_tax) + rule.fixed_fee_minor
    warning = (
        None
        if rule.is_verified_legal
        else "WARNING: This tax rule is NOT legally verified; for internal estimation only."
    )
    return {
        "rule_id": rule.id,
        "version": rule.version,
        "country_code": rule.country_code,
        "regime": rule.regime,
        "effective_from": rule.effective_from,
        "effective_to": rule.effective_to,
        "rate_percent": str(rule.rate_percent),
        "fixed_fee_minor": rule.fixed_fee_minor,
        "taxable_minor": body.amount_minor,
        "tax_minor": tax_minor,
        "total_minor": body.amount_minor + tax_minor,
        "currency": rule.currency,
        "is_verified_legal": rule.is_verified_legal,
        "unverified_warning": warning,
    }


# ------------------------------------------------------------------ subscriptions


def on_event_cancelled(db: Session, payload: dict) -> None:
    rows = db.scalars(
        select(ExpenseRequest)
        .where(
            ExpenseRequest.organization_id == payload["organization_id"],
            ExpenseRequest.event_id == payload["event_id"],
            ExpenseRequest.status.in_(CANCELLABLE),
        )
        .with_for_update()
    ).all()
    for r in rows:
        if r.status == "APPROVED" and actual_amount(db, r.id) > 0:
            outbox.emit(
                db,
                organization_id=r.organization_id,
                event_type=EV_EVENT_CANCELLED_WITH_SPEND,
                payload={"request_id": str(r.id)},
                correlation_id=payload.get("correlation_id"),
            )
        if _cancel(db, r, "event cancelled"):
            audit.record(
                db,
                action="finance.request_cancelled",
                entity_type="finance_request",
                entity_id=r.id,
                organization_id=payload["organization_id"],
                actor_user_id=payload["actor_user_id"],
                correlation_id=payload.get("correlation_id"),
                data={"reason": "event cancelled"},
            )
    db.flush()


def on_member_deactivated(db: Session, payload: dict) -> None:
    """Offboarding: revoke active delegations and alert ORG_ADMINs on deadlocked approvals."""
    now = datetime.now(UTC)
    org_id = payload["organization_id"]
    uid = payload["user_id"]
    revoked = int(
        getattr(
            db.execute(
                update(Delegation)
                .where(
                    Delegation.organization_id == org_id,
                    Delegation.revoked_at.is_(None),
                    or_(Delegation.delegator_user_id == uid, Delegation.delegate_user_id == uid),
                )
                .values(revoked_at=now)
            ),
            "rowcount",
            0,
        )
        or 0
    )
    if revoked:
        audit.record(
            db,
            action="finance.delegations_revoked_offboarding",
            entity_type="finance_delegation",
            entity_id=None,
            organization_id=org_id,
            actor_user_id=payload.get("actor_user_id"),
            correlation_id=payload.get("correlation_id"),
            data={"user_id": str(uid), "revoked": revoked},
        )
    # Check if any open request now has a deadlocked pending step.
    open_reqs = db.scalars(
        select(ExpenseRequest).where(
            ExpenseRequest.organization_id == org_id, ExpenseRequest.status.in_(OPEN)
        )
    ).all()
    for req in open_reqs:
        step = current_step(db, req)
        if step is not None and not eligible_users(db, org_id, req, step):
            outbox.emit(
                db,
                organization_id=org_id,
                event_type=EV_DEADLOCKED,
                payload={"request_id": str(req.id), "step_id": str(step.id)},
                correlation_id=payload.get("correlation_id"),
            )
    db.flush()
