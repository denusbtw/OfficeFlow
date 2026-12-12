from app.core.modules import ModuleSpec
from app.core.permissions import Perm
from app.modules.events.schemas import EventsSettings


def _router():
    from app.modules.events.router import build_router

    return build_router()


def _on_register():
    from app.modules.events import jobs, notifications

    notifications.register()
    jobs.register()


SPEC = ModuleSpec(
    id="events",
    version="0.1.0",
    description="Universal HR & events: templates, lifecycle with approvals, invitations, RSVP",
    router_factory=_router,
    permissions=frozenset(
        {
            Perm.EVENTS_CREATE,
            Perm.EVENTS_UPDATE,
            Perm.EVENTS_PUBLISH,
            Perm.EVENTS_CANCEL,
            Perm.EVENTS_APPROVE,
            Perm.EVENTS_VIEW_DEPARTMENT,
            Perm.EVENTS_VIEW_ORGANIZATION,
            Perm.EVENTS_MANAGE_TEMPLATES,
        }
    ),
    settings_model=EventsSettings,
    business_events=(
        "events.event_published",
        "events.event_cancelled",
        "events.event_reminder",
        "events.event_updated",
    ),
    on_register=_on_register,
)
