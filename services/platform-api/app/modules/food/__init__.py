from app.core.modules import ModuleSpec
from app.core.permissions import Perm


def _router():
    from app.modules.food.router import build_router

    return build_router()


def _on_register():
    from app.core import domain_events
    from app.modules.food import jobs, notifications
    from app.modules.food.service import on_event_cancelled, on_finance_decided

    domain_events.subscribe("events.event_cancelled", on_event_cancelled)
    domain_events.subscribe("finance.request_decided", on_finance_decided)
    notifications.register()
    jobs.register()


SPEC = ModuleSpec(
    id="food",
    version="0.1.0",
    description="Group food orders: vendors, menus, shared items, per-vendor fulfillment",
    router_factory=_router,
    permissions=frozenset({Perm.FOOD_CREATE_SESSION, Perm.FOOD_MANAGE_SESSION,
                           Perm.FOOD_MANAGE_VENDORS}),
    business_events=("food.session_locked", "food.group_dropped", "food.group_submitted"),
    on_register=_on_register,
)
