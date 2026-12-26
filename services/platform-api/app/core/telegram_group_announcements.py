"""Group-safe announcements shared by registered domain modules.

The module owning the data decides what a linked group may see. The group CTA
only opens a private bot chat; it contains no user identifier and is
never a write callback. Telegram Web App buttons are not supported in group
messages. Private routing must redo account/tenant and business authorization.
"""

import base64
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import outbox
from app.core.config import get_settings
from app.core.l10n import T
from app.core.models import Organization
from app.core.telegram_models import TelegramDestination


@dataclass(frozen=True)
class GroupAnnouncement:
    text: str
    reply_markup: dict[str, Any] | None = None


CONSUMER = "telegram.group"
Renderer = Callable[[Session, outbox.OutboxEvent], GroupAnnouncement | None]
_renderers: dict[str, Renderer] = {}

# These encoded UUIDs identify the public business object only. They never
# authorize opening or changing it, even if a link is forwarded to someone else.
_ACTIONS = {
    "y": T("Attend", "Беру участь"),
    "n": T("Decline", "Не беру участі"),
    "e": T("Event details", "Деталі події"),
    "f": T("Menu and ordering", "Меню та замовлення"),
}


def decode_entry(arg: str | None) -> tuple[str, uuid.UUID] | None:
    match = re.fullmatch(r"ofg_([ynef])_([A-Za-z0-9_-]{22})", arg or "")
    if not match:
        return None
    action, text = match.groups()
    raw = base64.urlsafe_b64decode(text + "==")
    if base64.urlsafe_b64encode(raw).decode().rstrip("=") != text:
        return None
    return action, uuid.UUID(bytes=raw)


def object_markup(
    obj_id: uuid.UUID, actions: tuple[str, ...], locale: str | None
) -> dict[str, Any] | None:
    username = get_settings().telegram_bot_username or ""
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", username):
        return None
    key = base64.urlsafe_b64encode(obj_id.bytes).decode().rstrip("=")
    buttons = [
        {
            "text": _ACTIONS[action].render(locale),
            "url": f"https://t.me/{username}?start=ofg_{action}_{key}",
        }
        for action in actions
    ]
    return {"inline_keyboard": [buttons[:2], buttons[2:]] if len(buttons) > 2 else [buttons]}


def entity_id(event: outbox.OutboxEvent, key: str) -> uuid.UUID | None:
    """A missing/stale/malformed entity identifier never becomes a notification."""
    value = event.payload.get(key) if isinstance(event.payload, dict) else None
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def public_org(db: Session, event: outbox.OutboxEvent, module_id: str) -> Organization | None:
    from app.core import modules  # its registry loads telegram, which loads this file

    org = db.get(Organization, event.organization_id)
    if org is None or org.status != "ACTIVE" or not modules.is_enabled(db, org.id, module_id):
        return None
    return org


def public_title(title: str) -> str:
    # Titles are already organization-visible. Flatten control whitespace and
    # bound the announcement; no descriptions/notes or other free-text fields.
    return " ".join(title.split())[:200]


def register(event_type: str, renderer: Renderer) -> None:
    """Offer an event type to groups. A destination still has to opt in to it."""
    _renderers[event_type] = renderer
    outbox.subscribe(CONSUMER, event_type)


def event_types() -> list[str]:
    return sorted(_renderers)


def render(db: Session, event: outbox.OutboxEvent) -> GroupAnnouncement | None:
    renderer = _renderers.get(event.event_type)
    return renderer(db, event) if renderer else None


def current_message(db: Session, message: Any) -> GroupAnnouncement | None:
    """Re-evaluate opt-in and public domain state for a queued group announcement.

    Called immediately before sending a GROUP row backed by its transactional
    outbox delivery. Lock the destination during this transaction so an opt-out
    or revoke is serialized with a send. The caller suppresses the row if this
    returns None, and otherwise replaces its text/markup with this current value.
    """
    if (
        message.kind != "GROUP"
        or message.destination_id is None
        or message.organization_id is None
        or message.user_id is not None
        or message.source_delivery_id is None
    ):
        return None
    destination = db.scalar(
        select(TelegramDestination)
        .where(
            TelegramDestination.id == message.destination_id,
            TelegramDestination.organization_id == message.organization_id,
            TelegramDestination.chat_id == message.chat_id,
            TelegramDestination.status == "ACTIVE",
            TelegramDestination.chat_type.in_(("group", "supergroup")),
        )
        .with_for_update()
    )
    if destination is None:
        return None
    delivery = db.get(outbox.OutboxDelivery, message.source_delivery_id)
    if (
        delivery is None
        or delivery.consumer != CONSUMER
        or delivery.organization_id != message.organization_id
    ):
        return None
    event = db.get(outbox.OutboxEvent, delivery.event_id)
    if (
        event is None
        or event.organization_id != message.organization_id
        or event.event_type not in destination.event_types
    ):
        return None
    return render(db, event)
