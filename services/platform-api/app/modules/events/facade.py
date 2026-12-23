"""Events' side of `app.core.contracts`."""

import uuid
from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import TenantContext
from app.core.contracts import EventRef
from app.core.permissions import Perm
from app.modules.events import service
from app.modules.events.models import Event, EventParticipant


def ref(db: Session, ctx: TenantContext, event_id: uuid.UUID) -> EventRef:
    ev = service.get_visible(db, ctx, event_id)
    return EventRef(
        id=ev.id,
        status=ev.status,
        capabilities=frozenset(ev.capabilities),
        can_link=service.can_link_resources(ctx, ev),
    )


def hidden(db: Session, ctx: TenantContext, event_ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
    if not event_ids or ctx.has_org_wide(Perm.EVENTS_VIEW_ORGANIZATION):
        return set()
    invited = (
        select(EventParticipant.id)
        .where(
            EventParticipant.event_id == Event.id,
            EventParticipant.user_id == ctx.user_id,
            EventParticipant.rsvp_status != "CANCELLED",
        )
        .exists()
    )
    return set(
        db.scalars(
            select(Event.id).where(
                Event.organization_id == ctx.org_id,
                Event.id.in_(event_ids),
                Event.visibility == "INVITE_ONLY",
                Event.organizer_user_id != ctx.user_id,
                ~invited,
            )
        )
    )
