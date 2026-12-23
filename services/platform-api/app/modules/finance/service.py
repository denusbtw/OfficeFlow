"""Finance & approvals domain logic. Services flush, the HTTP layer commits.

Request lifecycle (all transitions explicit):

  DRAFT --submit--> PENDING_APPROVAL --approve(step 1 of n>1)--> PARTIALLY_APPROVED
  PENDING_APPROVAL | PARTIALLY_APPROVED --approve(last step)--> APPROVED
  PENDING_APPROVAL | PARTIALLY_APPROVED --reject--> REJECTED --revise--> DRAFT
  APPROVED --complete (>=1 expense record)--> COMPLETED
  DRAFT | PENDING_APPROVAL | PARTIALLY_APPROVED | APPROVED(no records) --cancel--> CANCELLED
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import and_, exists, false, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.core import audit, contracts, csvio, domain_events, modules, outbox
from app.core.clock import local_today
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
from app.core.paging import fetch_page
from app.core.permissions import DEPARTMENT_SCOPED_ROLES, Perm, Role, role_permissions
from app.modules.finance import dimensions
from app.modules.finance.amounts import actual_amount, budget_usage, unsettled_invoices
from app.modules.finance.models import (
    OPEN,
    ApprovalPolicy,
    ApprovalPolicyStep,
    ApprovalStep,
    Budget,
    Category,
    Delegation,
    ExpenseAdjustment,
    ExpenseRecord,
    ExpenseRequest,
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
    StepScope,
)
from app.modules.finance.tax import refresh_tax

MODULE_ID = "finance"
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
    if r is not None and r.status == "APPROVED":
        require_within_approval(db, org_id, r, total_minor)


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
    if auto_complete and not unsettled_invoices(db, r.id)["count"]:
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
    audit.record_by(db, ctx, "finance.category_created", "finance_category", c.id, {"name": c.name})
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
    audit.record_by(db, ctx, "finance.category_updated", "finance_category", c.id)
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


def _require_approver_role(role: Role, scope: StepScope) -> None:
    """Somebody can hold the role and act on the step. A department role is always held for
    one department, so a step for the whole organization would wait for nobody."""
    if Perm.FINANCE_APPROVE.value not in role_permissions(role):
        raise UnprocessableEntity(
            f"Role {role} cannot approve finance requests", code="role_cannot_approve"
        )
    if role in DEPARTMENT_SCOPED_ROLES and scope != StepScope.REQUEST_DEPARTMENT:
        raise UnprocessableEntity(
            f"Role {role} approves for its department; use the scope REQUEST_DEPARTMENT",
            code="role_needs_department",
        )


def create_policy(db, ctx, body: PolicyCreate) -> ApprovalPolicy:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    if body.category_id:
        _category(db, ctx, body.category_id)
    _department(db, ctx, body.department_id)
    for s in body.steps:
        _require_approver_role(s.role, s.scope)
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
    audit.record_by(
        db, ctx, "finance.policy_created", "finance_policy", p.id, body.model_dump(mode="json")
    )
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
    audit.record_by(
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
        dimensions.require_cost_center(db, ctx.org_id, body.cost_center_id)
    if body.project_id is not None:
        dimensions.require_project(db, ctx.org_id, body.project_id)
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
    audit.record_by(
        db, ctx, "finance.budget_created", "finance_budget", b.id, body.model_dump(mode="json")
    )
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
    audit.record_by(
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
    audit.record_by(db, ctx, "finance.budget_deleted", "finance_budget", budget_id, {"name": name})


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


def _deciders(steps: Iterable[ApprovalStep]) -> set[uuid.UUID]:
    return {
        x
        for s in steps
        if s.status == "APPROVED"
        for x in (s.decided_by_user_id, s.on_behalf_of_user_id)
        if x
    }


def _round_steps(db: Session, requests: list[ExpenseRequest]) -> dict[uuid.UUID, list]:
    """The steps of the current approval round of each request, in order."""
    out: dict[uuid.UUID, list[ApprovalStep]] = {r.id: [] for r in requests}
    for step in db.scalars(
        select(ApprovalStep)
        .join(
            ExpenseRequest,
            and_(
                ExpenseRequest.id == ApprovalStep.request_id,
                ExpenseRequest.approval_round == ApprovalStep.round,
            ),
        )
        .where(ApprovalStep.request_id.in_(out))
        .order_by(ApprovalStep.position)
    ):
        out[step.request_id].append(step)
    return out


def pick_authority(
    db: Session,
    ctx: TenantContext,
    req: ExpenseRequest,
    step: ApprovalStep,
    settings: FinanceSettings,
) -> tuple[Authority | None, str | None]:
    """Returns (authority, None) or (None, reason_code)."""
    decided = _deciders(_round_steps(db, [req])[req.id])
    return _pick(ctx, authorities(db, ctx), req, step, decided, settings)


def _pick(
    ctx: TenantContext,
    held: list[Authority],
    req: ExpenseRequest,
    step: ApprovalStep,
    decided: set[uuid.UUID],
    settings: FinanceSettings,
) -> tuple[Authority | None, str | None]:
    """`decided` are the users who already approved a step of this round."""
    candidates = [a for a in held if _covers(a, step, req)]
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
        candidates = [
            a for a in candidates if ctx.user_id not in decided and a.on_behalf_of not in decided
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
    audit.record_by(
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
        audit.record_by(db, ctx, "finance.delegation_revoked", "finance_delegation", d.id)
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
        held = authorities(db, ctx)
        rounds = _round_steps(db, rows)
        ready = [
            r
            for r in rows
            if (step := next((s for s in rounds[r.id] if s.status == "PENDING"), None))
            and _pick(ctx, held, r, step, _deciders(rounds[r.id]), settings)[0]
        ]
        return ready[offset : offset + limit], len(ready)
    ordered = stmt.order_by(ExpenseRequest.created_at.desc(), ExpenseRequest.id)
    rows, total = fetch_page(db, ordered, limit, offset)
    return rows.scalars().all(), total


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
        dimensions.require_cost_center(db, ctx.org_id, body.cost_center_id)
    if body.project_id is not None:
        dimensions.require_project(db, ctx.org_id, body.project_id)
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
    audit.record_by(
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


def _set_fields(db, ctx, r: ExpenseRequest, body: RequestUpdate) -> dict:
    changes = body.model_dump(exclude_unset=True)
    # FN4: guard all NOT NULL fields (including description).
    for k, v in changes.items():
        if v is None and k not in ("cost_center_id", "project_id"):
            raise UnprocessableEntity(f"{k} cannot be null")
    if body.category_id is not None:
        _category(db, ctx, body.category_id)
    if body.cost_center_id is not None:
        dimensions.require_cost_center(db, ctx.org_id, body.cost_center_id)
    if body.project_id is not None:
        dimensions.require_project(db, ctx.org_id, body.project_id)
    for k, v in changes.items():
        setattr(r, k, v)
    return changes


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
    changes = _set_fields(db, ctx, r, body)
    if changes.keys() & {"estimated_amount_minor", "currency", "expected_on"}:
        refresh_tax(db, r)
    try:
        db.flush()
    except StaleDataError:
        raise PreconditionFailed("Request was modified by someone else") from None
    audit.record_by(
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
    if r.expected_on < local_today(ctx.organization.timezone) and r.kind == "PURCHASE":
        raise UnprocessableEntity(
            "Purchase date is in the past; use a reimbursement", code="expected_date_in_past"
        )
    if reserves_pending(db, ctx.org_id):
        _budget_check(db, ctx.org_id, r, r.estimated_amount_minor)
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
    audit.record_by(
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
    outbox.emit_by(db, ctx, EV_SUBMITTED, {"request_id": str(r.id), "step_id": str(steps[0].id)})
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


def require_not_requester(ctx: TenantContext, r: ExpenseRequest) -> None:
    """Separation of duties: nobody settles the money of their own request."""
    if r.requester_user_id == ctx.user_id:
        raise Forbidden("Someone else has to settle your own request", code="permission_denied")


def require_within_approval(
    db: Session, org_id: uuid.UUID, r: ExpenseRequest, total_minor: int
) -> None:
    """May the request spend `total_minor` in all? Approved invoices count as spent, and
    what goes past the approved amount (within the tolerance) must still fit the budgets."""
    settings = _settings(db, org_id)
    approved = r.approved_amount_minor or 0
    ceiling = approved * (100 + settings.overspend_tolerance_percent) // 100
    total = total_minor + unsettled_invoices(db, r.id)["reserved_minor"]
    if total > ceiling:
        raise Conflict(
            "This would exceed the approved amount; a new approval is needed",
            code="overspend",
            details={"approved_minor": approved, "ceiling_minor": ceiling, "total_minor": total},
        )
    if settings.enforce_budgets:
        actual = actual_amount(db, r.id)
        counted = max(approved, actual) if r.status == "APPROVED" else actual
        _budget_check(db, org_id, r, total - counted)


def reserves_pending(db, org_id: uuid.UUID) -> bool:
    settings = _settings(db, org_id)
    return settings.enforce_budgets and settings.reserve_pending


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
            or_(Budget.cost_center_id.is_(None), Budget.cost_center_id == r.cost_center_id),
            or_(Budget.project_id.is_(None), Budget.project_id == r.project_id),
        )
        .order_by(Budget.id)
        .with_for_update()  # serialises concurrent final approvals & expense recordings
    ).all()
    reserved = reserves_pending(db, org_id)
    for b in budgets:
        used = budget_usage(db, b, reserve_pending=reserved)["used_minor"]
        # Final approval replaces this request's pending reservation.
        if reserved and r.status in ("PENDING_APPROVAL", "PARTIALLY_APPROVED"):
            used -= r.estimated_amount_minor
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
        outbox.emit_by(db, ctx, EV_STEP_PENDING, {"request_id": str(r.id), "step_id": str(nxt.id)})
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
        refresh_tax(db, r)
        r.decided_at = datetime.now(UTC)
        db.flush()
        outbox.emit_by(db, ctx, EV_APPROVED, {"request_id": str(r.id)})
        domain_events.publish(
            db, DECIDED, {"organization_id": ctx.org_id, "request_id": r.id, "status": "APPROVED"}
        )
    audit.record_by(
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
    _require_approver_role(body.role, body.scope)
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
    audit.record_by(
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
    outbox.emit_by(db, ctx, EV_STEP_PENDING, {"request_id": str(r.id), "step_id": str(step.id)})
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
    audit.record_by(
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
    outbox.emit_by(db, ctx, EV_REJECTED, {"request_id": str(r.id), "comment": comment})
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
    audit.record_by(db, ctx, "finance.request_revised", "finance_request", r.id)
    return r


def _money_moved(db, r: ExpenseRequest) -> bool:
    """Spent already, or a vendor waits for the payment."""
    return actual_amount(db, r.id) > 0 or unsettled_invoices(db, r.id)["count"] > 0


def _require_invoices_settled(db, r: ExpenseRequest) -> None:
    count = unsettled_invoices(db, r.id)["count"]
    if count:
        raise InvalidState(
            "Pay or void the invoices of this request first",
            code="open_invoices",
            details={"invoices": count},
        )


def _cancel(db, r: ExpenseRequest, reason: str) -> bool:
    if r.status not in CANCELLABLE:
        return False
    if r.status == "APPROVED" and _money_moved(db, r):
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
    _require_invoices_settled(db, r)
    if not _cancel(db, r, reason or "cancelled"):
        raise InvalidState(
            f"Request in status {r.status} cannot be cancelled"
            + (" (expenses already recorded)" if r.status == "APPROVED" else "")
        )
    db.flush()
    audit.record_by(
        db, ctx, "finance.request_cancelled", "finance_request", r.id, {"reason": reason}
    )
    # FN3: emit outbox & domain event so linked modules (food) react cleanly.
    outbox.emit_by(db, ctx, EV_CANCELLED, {"request_id": str(r.id), "reason": reason})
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
    require_within_approval(db, ctx.org_id, r, actual_amount(db, r.id) + body.amount_minor)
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
    audit.record_by(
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
    require_not_requester(ctx, r)
    if not ctx.has_org_wide(Perm.FINANCE_MANAGE_POLICIES):
        raise Forbidden("Only finance staff can record adjustments", code="permission_denied")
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
    if signed > 0:
        require_within_approval(db, ctx.org_id, r, new_total)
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
    audit.record_by(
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
    _require_invoices_settled(db, r)
    if actual_amount(db, r.id) == 0:
        raise InvalidState(
            "Record at least one expense before completing", code="no_expenses_recorded"
        )
    r.status = "COMPLETED"
    db.flush()
    audit.record_by(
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


# ------------------------------------------------------------------ subscriptions


def _cancel_for_event(db: Session, r: ExpenseRequest) -> bool:
    """False if the money is spent, or another module still owes it (an order at a vendor)."""
    reason = "event cancelled"
    try:
        with db.begin_nested():
            if not _cancel(db, r, reason):
                return False
            db.flush()
            domain_events.publish(
                db,
                CANCELLED_EVENT,
                {"organization_id": r.organization_id, "request_id": r.id, "reason": reason},
            )
    except InvalidState:
        return False
    return True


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
        cancelled = _cancel_for_event(db, r)
        if not cancelled:
            outbox.emit(
                db,
                organization_id=r.organization_id,
                event_type=EV_EVENT_CANCELLED_WITH_SPEND,
                payload={"request_id": str(r.id)},
                correlation_id=payload.get("correlation_id"),
            )
        if cancelled:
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
