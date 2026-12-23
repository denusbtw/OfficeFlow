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

from app.core import modules, outbox
from app.core.config import get_settings
from app.core.l10n import T
from app.core.models import Organization


@dataclass(frozen=True)
class GroupAnnouncement:
    text: str
    reply_markup: dict[str, Any] | None = None


Renderer = Callable[[Session, outbox.OutboxEvent], GroupAnnouncement | None]
_renderers: dict[str, Renderer] = {}

# These are navigation-only private entry points, not user-link codes or
# authorization. Reserve their exact values in the verified private /start
# handler. A group button never submits an RSVP, order or other business action.
PRIVATE_EVENTS = "of_group_events"
PRIVATE_FOOD = "of_group_food"
_PRIVATE_ENTRY_LABELS = {
    PRIVATE_EVENTS: T("Open events privately", "Відкрити події приватно"),
    PRIVATE_FOOD: T("Open food orders privately", "Відкрити замовлення їжі приватно"),
}


def private_entry_markup(section: str, locale: str | None) -> dict[str, Any] | None:
    label = _PRIVATE_ENTRY_LABELS.get(section)
    username = get_settings().telegram_bot_username or ""
    # Only the configured bot name, with the exact reserved navigation payload.
    # Never construct an arbitrary URL from a title, outbox payload or group.
    if label is None or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", username):
        return None
    return {
        "inline_keyboard": [
            [
                {
                    "text": label.render(locale),
                    "url": f"https://t.me/{username}?start={section}",
                }
            ]
        ]
    }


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
    org = db.get(Organization, event.organization_id)
    if org is None or org.status != "ACTIVE" or not modules.is_enabled(db, org.id, module_id):
        return None
    return org


def public_title(title: str) -> str:
    # Titles are already organization-visible. Flatten control whitespace and
    # bound the announcement; no descriptions/notes or other free-text fields.
    return " ".join(title.split())[:200]


def register(event_type: str, renderer: Renderer) -> None:
    """Preserve the existing opt-in destination/event registry and outbox consumer."""
    from app.core import telegram

    _renderers[event_type] = renderer

    def text_renderer(db: Session, event: outbox.OutboxEvent) -> str | None:
        message = renderer(db, event)
        return message.text if message else None

    telegram.register_group_renderer(event_type, text_renderer)


def handles(event_type: str) -> bool:
    return event_type in _renderers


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
    from app.core import telegram

    if (
        message.kind != "GROUP"
        or message.destination_id is None
        or message.organization_id is None
        or message.user_id is not None
        or message.source_delivery_id is None
    ):
        return None
    destination = db.scalar(
        select(telegram.TelegramDestination)
        .where(
            telegram.TelegramDestination.id == message.destination_id,
            telegram.TelegramDestination.organization_id == message.organization_id,
            telegram.TelegramDestination.chat_id == message.chat_id,
            telegram.TelegramDestination.status == "ACTIVE",
            telegram.TelegramDestination.chat_type.in_(("group", "supergroup")),
        )
        .with_for_update()
    )
    if destination is None:
        return None
    delivery = db.get(outbox.OutboxDelivery, message.source_delivery_id)
    if (
        delivery is None
        or delivery.consumer != telegram.GROUP_CONSUMER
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
    if handles(event.event_type):
        return render(db, event)

    # Previously registered third-party/domain safe text renderers keep their
    # existing text-only behavior but still recheck destination opt-in.
    legacy = telegram._group_renderers.get(event.event_type)
    text = legacy(db, event) if legacy else None
    return GroupAnnouncement(text) if text else None
