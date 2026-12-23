from app.core.modules import (
    AccessContract,
    AiTool,
    EventContract,
    FrontendRoute,
    LifecycleHooks,
    ModuleSpec,
)
from app.core.permissions import Perm
from app.modules.events.schemas import EventsSettings


def _router():
    from app.modules.events.router import build_router

    return build_router()


def _on_member_deactivated(db, payload: dict) -> None:
    from app.modules.events.service import on_member_deactivated

    on_member_deactivated(db, payload)


def _on_register():
    from app.core import contracts
    from app.modules.events import facade, jobs, notifications

    contracts.provide("events", facade)
    notifications.register()
    jobs.register()


SPEC = ModuleSpec(
    id="events",
    version="1.0.0",
    description=(
        "Universal HR & events: templates, lifecycle with approvals, "
        "invitations, RSVP, waitlists, guests"
    ),
    router_factory=_router,
    capabilities=(
        "rsvp",
        "waitlist",
        "external_guests",
        "recurring_series",
        "attendance",
        "qr_check_in",
        "agenda",
    ),
    settings_model=EventsSettings,
    access=AccessContract(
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
    ),
    events=EventContract(
        emits=(
            "events.event_published",
            "events.event_cancelled",
            "events.event_reminder",
            "events.event_updated",
            "events.event_started",
            "events.event_completed",
            "events.waitlist_promoted",
            "events.participants_invited",
            "events.event_submitted",
            "events.event_approved",
            "events.event_rejected",
        ),
        default_group_events=("events.event_published", "events.event_cancelled"),
    ),
    frontend_routes=(
        FrontendRoute(
            path="/events",
            label="Events",
            icon="calendar",
        ),
        FrontendRoute(
            path="/events/templates",
            label="Event Templates",
            icon="template",
        ),
    ),
    ai_tools=(
        AiTool(
            name="list_events",
            description="List upcoming organization or department events",
            method="GET",
            path="/api/v1/events",
        ),
        AiTool(
            name="create_event",
            description="Create a new event draft",
            method="POST",
            path="/api/v1/events",
            required_permission=Perm.EVENTS_CREATE.value,
        ),
    ),
    hooks=LifecycleHooks(
        on_register=_on_register,
        on_member_deactivated=_on_member_deactivated,
    ),
)
