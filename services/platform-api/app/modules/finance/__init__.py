from app.core.modules import ModuleSpec
from app.core.permissions import Perm
from app.modules.finance.schemas import FinanceSettings


def _router():
    from app.modules.finance.router import build_router

    return build_router()


def _on_register():
    from app.core import domain_events
    from app.modules.finance import notifications
    from app.modules.finance.service import on_event_cancelled

    domain_events.subscribe("events.event_cancelled", on_event_cancelled)
    notifications.register()


# Finance works without Events; linking a request to an event additionally
# requires the events module to be enabled.
SPEC = ModuleSpec(
    id="finance",
    version="0.1.0",
    description="Internal spending: expense requests, multi-stage approvals, budgets, reports",
    router_factory=_router,
    permissions=frozenset(
        {
            Perm.FINANCE_CREATE_REQUEST,
            Perm.FINANCE_APPROVE,
            Perm.FINANCE_VIEW_REPORTS,
            Perm.FINANCE_MANAGE_POLICIES,
        }
    ),
    settings_model=FinanceSettings,
    business_events=(
        "finance.request_submitted",
        "finance.approval_step_pending",
        "finance.request_approved",
        "finance.request_rejected",
    ),
    on_register=_on_register,
)
