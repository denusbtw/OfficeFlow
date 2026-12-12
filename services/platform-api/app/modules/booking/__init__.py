from app.core.modules import ModuleSpec
from app.core.permissions import Perm
from app.modules.booking.schemas import BookingSettings


def _router():
    from app.modules.booking.router import build_router

    return build_router()


def _subscribe():
    from app.core import domain_events
    from app.modules.booking.service import on_event_cancelled

    domain_events.subscribe("events.event_cancelled", on_event_cancelled)
    from app.modules.booking import sync

    sync.register()


# Booking works without Events (ordinary room reservations); linking a booking to
# an event additionally requires the events module to be enabled.
SPEC = ModuleSpec(
    id="booking",
    version="0.2.0",
    description="Workplace booking: rooms and equipment with collision-safe reservations",
    router_factory=_router,
    permissions=frozenset({Perm.BOOKINGS_CREATE, Perm.BOOKINGS_MANAGE_RESOURCES,
                           Perm.CALENDARS_MANAGE}),
    settings_model=BookingSettings,
    on_register=_subscribe,
)
