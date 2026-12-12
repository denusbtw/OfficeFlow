"""Finance & approvals domain logic. Services flush, the HTTP layer commits.

Request lifecycle (all transitions explicit):

  DRAFT --submit--> PENDING_APPROVAL --approve(step 1 of n>1)--> PARTIALLY_APPROVED
  PENDING_APPROVAL | PARTIALLY_APPROVED --approve(last step)--> APPROVED
  PENDING_APPROVAL | PARTIALLY_APPROVED --reject--> REJECTED --revise--> DRAFT
  APPROVED --complete (>=1 expense record)--> COMPLETED
  DRAFT | PENDING_APPROVAL | PARTIALLY_APPROVED | APPROVED(no records) --cancel--> CANCELLED

The spec's SUBMITTED state is not modelled: submission selects the policy and
creates the approval steps in the same transaction, so it would never be
observable.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import String, and_, case, cast, exists, false, func, or_, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import audit, domain_events, modules, outbox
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
from app.core.permissions import ROLE_PERMISSIONS, Perm, Role
from app.modules.finance.models import (
    ApprovalPolicy,
    ApprovalPolicyStep,
    ApprovalStep,
    Budget,
    Category,
    Delegation,
    ExpenseRecord,
    ExpenseRequest,
)
from app.modules.finance.schemas import (
    BudgetCreate,
    CategoryCreate,
    CategoryUpdate,
    DelegationCreate,
    ExpenseRecordIn,
    FinanceSettings,
    PolicyCreate,
    PolicyUpdate,
    RequestCreate,
    RequestUpdate,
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
# In-process, same transaction: lets other modules react to final decisions.
DECIDED = "finance.request_decided"


def _settings(db, ctx) -> FinanceSettings:
    return modules.module_settings(db, ctx.org_id, MODULE_ID)  # type: ignore[return-value]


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
        if Perm.FINANCE_APPROVE not in ROLE_PERMISSIONS[s.role]:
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


def create_budget(db, ctx, body: BudgetCreate) -> Budget:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    if body.category_id:
        _category(db, ctx, body.category_id)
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
    """Users who could act on `step` right now (holders and their active delegates),
    excluding the requester. Used for notifications and for the submit sanity check."""
    scope_ok = RoleAssignment.department_id.is_(None)
    if step.scope == "REQUEST_DEPARTMENT" and req.department_id is not None:
        scope_ok = or_(scope_ok, RoleAssignment.department_id == req.department_id)
    holders = set(
        db.scalars(
            select(Membership.user_id)
            .join(RoleAssignment, RoleAssignment.membership_id == Membership.id)
            .where(
                Membership.organization_id == org_id,
                Membership.status == "ACTIVE",
                RoleAssignment.role == step.role,
                scope_ok,
            )
        )
    )
    now = datetime.now(UTC)
    delegates = set()
    if holders:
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
                    Delegation.delegator_user_id.in_(holders - {req.requester_user_id}),
                    Delegation.revoked_at.is_(None),
                    Delegation.starts_at <= now,
                    Delegation.ends_at > now,
                    Membership.status == "ACTIVE",
                )
            )
        )
    return (holders | delegates) - {req.requester_user_id}


def create_delegation(db, ctx, body: DelegationCreate) -> Delegation:
    if not ctx.has_any_scope(Perm.FINANCE_APPROVE):
        raise Forbidden("Only approvers can delegate approval authority", code="permission_denied")
    if body.delegate_user_id == ctx.user_id:
        raise UnprocessableEntity("Cannot delegate to yourself", code="self_delegation")
    if (
        db.scalar(
            select(Membership.id).where(
                Membership.organization_id == ctx.org_id,
                Membership.user_id == body.delegate_user_id,
                Membership.status == "ACTIVE",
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
    # SUM(bigint) is NUMERIC in PostgreSQL; money stays an exact integer.
    return int(
        db.scalar(
            select(func.coalesce(func.sum(ExpenseRecord.amount_minor), 0)).where(
                ExpenseRecord.request_id == request_id
            )
        )
    )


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
        settings = _settings(db, ctx)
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
    if not modules.is_enabled(db, ctx.org_id, "events"):
        raise UnprocessableEntity("Events module is disabled", code="module_disabled")
    from app.modules.events import service as events

    ev = events.get_visible(db, ctx, event_id)
    if not events.can_link_resources(ctx, ev):
        raise Forbidden(
            "Only the event organizer can request budget for it", code="permission_denied"
        )
    if ev.status in ("CANCELLED", "COMPLETED", "REJECTED"):
        raise InvalidState(f"Cannot request budget for an event in status {ev.status}")
    if "finance" not in ev.capabilities:
        raise InvalidState(
            "Event does not have the finance capability", code="finance_capability_missing"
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
    r = ExpenseRequest(
        organization_id=ctx.org_id,
        requester_user_id=ctx.user_id,
        department_id=dept,
        category_id=body.category_id,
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
        _category(db, ctx, body.category_id)
    for k, v in changes.items():
        if v is None and k != "description":
            raise UnprocessableEntity(f"{k} cannot be null")
        setattr(r, k, v)
    db.flush()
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
    if not eligible_users(db, ctx.org_id, r, steps[0]):
        raise Conflict(
            "Nobody is able to approve this request under the current policy",
            code="no_eligible_approver",
            details={"role": steps[0].role},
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
    auth, reason = pick_authority(db, ctx, r, step, _settings(db, ctx))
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


def _budget_check(db, ctx, r: ExpenseRequest) -> None:
    budgets = db.scalars(
        select(Budget)
        .where(
            Budget.organization_id == ctx.org_id,
            Budget.currency == r.currency,
            Budget.period_start <= r.expected_on,
            Budget.period_end > r.expected_on,
            or_(Budget.department_id.is_(None), Budget.department_id == r.department_id),
            or_(Budget.category_id.is_(None), Budget.category_id == r.category_id),
        )
        .order_by(Budget.id)
        .with_for_update()  # serialises concurrent final approvals
    ).all()
    for b in budgets:
        used = budget_usage(db, b)["used_minor"]
        if used + r.estimated_amount_minor > b.limit_minor:
            raise Conflict(
                "Approving this request would exceed a budget",
                code="budget_exceeded",
                details={
                    "budget_id": str(b.id),
                    "limit_minor": b.limit_minor,
                    "used_minor": used,
                    "requested_minor": r.estimated_amount_minor,
                },
            )


def approve(db, ctx, request_id, comment=None) -> ExpenseRequest:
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
        nxt.status = "PENDING"
        r.status = "PARTIALLY_APPROVED"
        db.flush()
        _emit(db, ctx, EV_STEP_PENDING, {"request_id": str(r.id), "step_id": str(nxt.id)})
    else:
        if _settings(db, ctx).enforce_budgets:
            _budget_check(db, ctx, r)
        r.status = "APPROVED"
        r.approved_amount_minor = r.estimated_amount_minor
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
            "on_behalf_of": str(auth.on_behalf_of) if auth.on_behalf_of else None,
            "status": r.status,
        },
    )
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
    tol = _settings(db, ctx).overspend_tolerance_percent
    ceiling = r.approved_amount_minor * (100 + tol) // 100
    total = actual_amount(db, r.id) + body.amount_minor
    if total > ceiling:
        raise Conflict(
            "Recorded expenses would exceed the approved amount",
            code="overspend",
            details={
                "approved_minor": r.approved_amount_minor,
                "ceiling_minor": ceiling,
                "total_minor": total,
            },
        )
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
        {"amount_minor": rec.amount_minor, "external_ref": rec.external_ref},
    )
    return rec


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

_ACTUAL = (
    select(ExpenseRecord.request_id, func.sum(ExpenseRecord.amount_minor).label("amt"))
    .group_by(ExpenseRecord.request_id)
    .subquery()
)


def budget_usage(db, b: Budget) -> dict[str, int]:
    actual = func.coalesce(_ACTUAL.c.amt, 0)
    row = db.execute(
        select(
            func.coalesce(
                func.sum(
                    case(
                        (ExpenseRequest.status == "APPROVED", ExpenseRequest.approved_amount_minor),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(case((ExpenseRequest.status == "COMPLETED", actual), else_=0)), 0
            ),
            func.coalesce(func.sum(actual), 0),
        )
        .select_from(ExpenseRequest)
        .outerjoin(_ACTUAL, _ACTUAL.c.request_id == ExpenseRequest.id)
        .where(
            ExpenseRequest.organization_id == b.organization_id,
            ExpenseRequest.currency == b.currency,
            ExpenseRequest.status.in_(("APPROVED", "COMPLETED")),
            ExpenseRequest.expected_on >= b.period_start,
            ExpenseRequest.expected_on < b.period_end,
            ExpenseRequest.department_id == b.department_id if b.department_id else true(),
            ExpenseRequest.category_id == b.category_id if b.category_id else true(),
        )
    ).one()
    committed, completed_actual, actual_all = (int(x) for x in row)
    # An approved request with partial actuals still reserves its whole approved amount.
    return {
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
    actual = func.coalesce(_ACTUAL.c.amt, 0)
    stmt = (
        select(
            key.label("key"),
            ExpenseRequest.currency,
            func.count(),
            func.sum(ExpenseRequest.estimated_amount_minor),
            func.coalesce(func.sum(ExpenseRequest.approved_amount_minor), 0),
            func.sum(actual),
        )
        .select_from(ExpenseRequest)
        .join(Category, Category.id == ExpenseRequest.category_id)
        .outerjoin(Department, Department.id == ExpenseRequest.department_id)
        .outerjoin(_ACTUAL, _ACTUAL.c.request_id == ExpenseRequest.id)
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
    ctx.require(Perm.FINANCE_VIEW_REPORTS)
    stmt = select(
        ExpenseRequest.status,
        func.count(),
        func.avg(func.extract("epoch", ExpenseRequest.decided_at - ExpenseRequest.submitted_at)),
    ).where(ExpenseRequest.organization_id == ctx.org_id, ExpenseRequest.submitted_at.isnot(None))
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
