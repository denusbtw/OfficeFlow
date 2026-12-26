from app.core.modules import (
    AccessContract,
    AiTool,
    BacklogMetric,
    EventContract,
    FrontendRoute,
    LifecycleHooks,
    ModuleSpec,
    Operations,
)
from app.core.permissions import Perm
from app.modules.booking.schemas import BookingSettings


def _router():
    from app.modules.booking.router import build_router

    return build_router()


def _reencrypt_calendar_connections(db, batch_size: int) -> int:
    from app.modules.booking.calendar_admin import reencrypt_connections

    return reencrypt_connections(db, batch_size)


def _on_member_deactivated(db, payload: dict) -> None:
    from app.modules.booking.service import on_member_deactivated

    on_member_deactivated(db, payload)


def _subscribe():
    from datetime import timedelta

    from app.core import domain_events
    from app.core.scheduler import Job, register_job
    from app.modules.booking import notifications, sync
    from app.modules.booking.service import (
        noshow_release_job,
        on_event_cancelled,
        on_event_rescheduled,
    )

    domain_events.subscribe("events.event_cancelled", on_event_cancelled)
    domain_events.subscribe("events.event_rescheduled", on_event_rescheduled)
    notifications.register()
    sync.register()
    register_job(Job("booking.noshow", timedelta(minutes=1), noshow_release_job))


# Booking works without Events (ordinary room reservations); linking a booking to
# an event additionally requires the events module to be enabled.
SPEC = ModuleSpec(
    id="booking",
    version="1.0.0",
    description=(
        "Workplace booking: rooms, desks, parking, equipment, floor plans, waitlists, calendar sync"
    ),
    router_factory=_router,
    capabilities=(
        "exclusive_booking",
        "shared_capacity",
        "floor_plans",
        "checkin_noshow",
        "waitlist",
        "recurring_bookings",
        "calendar_sync",
    ),
    settings_model=BookingSettings,
    access=AccessContract(
        permissions=frozenset(
            {Perm.BOOKINGS_CREATE, Perm.BOOKINGS_MANAGE_RESOURCES, Perm.CALENDARS_MANAGE}
        ),
    ),
    events=EventContract(
        emits=(
            "booking.external_confirmed",
            "booking.external_rejected",
            "booking.sync_failed",
            "booking.changed_externally",
            "booking.waitlist_promoted",
            "booking.no_show_released",
            "booking.event_rescheduled_booking",
            "booking.resource_unavailable",
            "booking.approved",
            "booking.rejected",
            "booking.cancelled",
            "booking.rescheduled",
        ),
    ),
    frontend_routes=(
        FrontendRoute(
            path="/booking",
            label="Bookings",
            icon="door",
        ),
        FrontendRoute(
            path="/booking/floor-plans",
            label="Office Map",
            icon="map",
        ),
    ),
    ai_tools=(
        AiTool(
            name="check_resource_availability",
            description="Find available rooms, desks, parking, or equipment for a time range",
            method="GET",
            path="/api/v1/resources/availability",
        ),
        AiTool(
            name="create_booking",
            description="Reserve an available resource",
            method="POST",
            path="/api/v1/bookings",
            required_permission=Perm.BOOKINGS_CREATE.value,
        ),
    ),
    operations=Operations(
        backlog_metrics=(
            BacklogMetric(
                name="officeflow_calendar_sync_issues_open",
                help="Open calendar synchronization issues",
                sql="SELECT count(*) FROM booking.calendar_sync_issues WHERE status = 'OPEN'",
            ),
        ),
        secret_reencryptors=(_reencrypt_calendar_connections,),
    ),
    hooks=LifecycleHooks(
        on_register=_subscribe,
        on_member_deactivated=_on_member_deactivated,
    ),
)
