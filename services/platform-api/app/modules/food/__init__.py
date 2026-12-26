from app.core.modules import (
    AccessContract,
    AiTool,
    EventContract,
    FrontendRoute,
    LifecycleHooks,
    ModuleSpec,
)
from app.core.permissions import Perm
from app.modules.food.schemas import FoodSettings


def _router():
    from app.modules.food.router import build_router

    return build_router()


def _on_member_deactivated(db, payload: dict) -> None:
    from app.modules.food.service import on_member_deactivated

    on_member_deactivated(db, payload)


def _on_register():
    from app.core import domain_events
    from app.modules.food import jobs, notifications
    from app.modules.food.service import (
        on_event_cancelled,
        on_event_rescheduled,
        on_finance_cancelled,
        on_finance_decided,
        on_person_erased,
    )

    domain_events.subscribe("events.event_cancelled", on_event_cancelled)
    domain_events.subscribe("events.event_rescheduled", on_event_rescheduled)
    domain_events.subscribe("finance.request_decided", on_finance_decided)
    domain_events.subscribe("finance.request_cancelled", on_finance_cancelled)
    domain_events.subscribe(domain_events.PERSON_ERASED, on_person_erased)
    notifications.register()
    jobs.register()


SPEC = ModuleSpec(
    id="food",
    version="1.0.0",
    description=(
        "Group food orders: vendors, menus with allergens, shared items, "
        "per-vendor fulfillment, subsidies"
    ),
    router_factory=_router,
    capabilities=(
        "vendors_menus",
        "allergens",
        "shared_items",
        "per_vendor_fulfillment",
        "substitutions_refunds",
        "monthly_subsidy_limit",
    ),
    settings_model=FoodSettings,
    access=AccessContract(
        permissions=frozenset(
            {Perm.FOOD_CREATE_SESSION, Perm.FOOD_MANAGE_SESSION, Perm.FOOD_MANAGE_VENDORS}
        ),
    ),
    events=EventContract(
        emits=(
            "food.session_opened",
            "food.public_participation_milestone",
            "food.public_deadline_reminder",
            "food.session_locked",
            "food.group_dropped",
            "food.group_submitted",
        ),
    ),
    frontend_routes=(
        FrontendRoute(
            path="/food",
            label="Food Orders",
            icon="utensils",
        ),
        FrontendRoute(
            path="/food/vendors",
            label="Vendors",
            icon="store",
        ),
    ),
    ai_tools=(
        AiTool(
            name="list_food_sessions",
            description="List open or recent group food ordering sessions",
            method="GET",
            path="/api/v1/food/sessions",
        ),
        AiTool(
            name="list_food_vendors",
            description="List active food vendors",
            method="GET",
            path="/api/v1/food/vendors",
        ),
    ),
    hooks=LifecycleHooks(
        on_register=_on_register,
        on_member_deactivated=_on_member_deactivated,
    ),
)
