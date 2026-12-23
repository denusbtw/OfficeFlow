from app.core.modules import (
    AccessContract,
    AiTool,
    EventContract,
    FrontendRoute,
    LifecycleHooks,
    ModuleSpec,
)
from app.core.permissions import Perm
from app.modules.finance.schemas import FinanceSettings


def _router():
    from app.modules.finance.router import build_router

    return build_router()


def _on_register():
    from app.core import contracts, domain_events
    from app.modules.finance import facade, notifications
    from app.modules.finance.service import on_event_cancelled

    contracts.provide("finance", facade)
    domain_events.subscribe("events.event_cancelled", on_event_cancelled)
    notifications.register()


def _on_member_deactivated(db, payload: dict) -> None:
    from app.modules.finance.service import on_member_deactivated

    on_member_deactivated(db, payload)


# Finance works without Events; linking a request to an event additionally
# requires the events module to be enabled.
SPEC = ModuleSpec(
    id="finance",
    version="1.0.0",
    description=(
        "Internal spending: expense requests, multi-stage approvals, "
        "budgets, adjustments, tax adapters, reports"
    ),
    router_factory=_router,
    capabilities=(
        "expense_requests",
        "multi_stage_approvals",
        "delegations",
        "budgets",
        "adjustments_refunds",
        "tax_adapters",
        "accounting_export",
    ),
    settings_model=FinanceSettings,
    access=AccessContract(
        permissions=frozenset(
            {
                Perm.FINANCE_CREATE_REQUEST,
                Perm.FINANCE_APPROVE,
                Perm.FINANCE_VIEW_REPORTS,
                Perm.FINANCE_MANAGE_POLICIES,
            }
        ),
    ),
    events=EventContract(
        emits=(
            "finance.request_submitted",
            "finance.approval_step_pending",
            "finance.request_approved",
            "finance.request_rejected",
            "finance.request_cancelled",
            "finance.approval_deadlocked",
        ),
    ),
    frontend_routes=(
        FrontendRoute(
            path="/finance",
            label="Finance",
            icon="wallet",
        ),
        FrontendRoute(
            path="/finance/budgets",
            label="Budgets",
            icon="chart",
        ),
        FrontendRoute(
            path="/finance/tax",
            label="Tax Rules",
            icon="scale",
        ),
    ),
    ai_tools=(
        AiTool(
            name="list_finance_requests",
            description="List expense requests visible to the user",
            method="GET",
            path="/api/v1/finance/requests",
        ),
        AiTool(
            name="create_expense_request",
            description="Create a draft expense request",
            method="POST",
            path="/api/v1/finance/requests",
            required_permission=Perm.FINANCE_CREATE_REQUEST.value,
        ),
        AiTool(
            name="calculate_tax",
            description="Calculate tax using effective-dated decimal tax rules",
            method="POST",
            path="/api/v1/finance/tax/calculate",
        ),
    ),
    hooks=LifecycleHooks(
        on_register=_on_register,
        on_member_deactivated=_on_member_deactivated,
    ),
)
