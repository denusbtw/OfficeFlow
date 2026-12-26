"""Public group links only navigate. Authorize and confirm in the private chat."""

from datetime import UTC, datetime

from app.channels import telegram_food_native, telegram_native
from app.core import telegram
from app.core import telegram_group_announcements as group
from app.core.errors import AppError
from app.core.l10n import T
from app.core.telegram_callbacks import (
    encode_id,
    private_context,
    reply,
)
from app.modules.events import service as events
from app.modules.food import service as food


def open_entry(db, acc, owner, locale, command, arg):
    decoded = group.decode_entry(arg)
    if (
        command != "group_entry"
        or decoded is None
        or acc.user_id != owner.id
        or acc.blocked_at is not None
        or owner.status != "ACTIVE"
    ):
        return "ignored"
    action, key = decoded
    ctx = private_context(db, acc, owner, "food" if action == "f" else "events")
    if ctx is None:
        text = T("No eligible organization.", "Немає доступної організації.")
        telegram.reply(db, acc.telegram_user_id, text, locale, user_id=acc.user_id)
        return "native_org_required"
    try:
        if action == "f":
            return _open_food(db, ctx, acc, owner, locale, key)
        return _open_event(db, ctx, acc, locale, action, key)
    except AppError:
        return _unavailable(db, ctx, acc, locale)


def _open_food(db, ctx, acc, owner, locale, key):
    session = food.get_session(db, ctx, key)
    if session.audience != "ORGANIZATION" or session.event_id is not None:
        return _unavailable(db, ctx, acc, locale)
    return telegram_food_native.food_command(db, acc, owner, locale, "food_menu", encode_id(key))


def _open_event(db, ctx, acc, locale, action, key):
    event = events.get_visible(db, ctx, key)
    if (
        event.visibility != "ORGANIZATION"
        or event.published_at is None
        or event.archived_at is not None
        or event.status not in ("SCHEDULED", "ACTIVE")
    ):
        return _unavailable(db, ctx, acc, locale)
    card = telegram_native.event_card(event)
    if action == "e":
        reply(db, ctx, acc, card)
        return "group_event_detail"
    events._require_open_registration(event, datetime.now(UTC))
    label = (
        T("Confirm attendance", "Підтвердити участь")
        if action == "y"
        else T("Confirm decline", "Підтвердити відмову")
    )
    button = telegram_native.rsvp_button(acc, ctx, event, action, label.render(locale))
    reply(db, ctx, acc, card, {"inline_keyboard": [[button]]})
    return "group_rsvp_preview"


def _unavailable(db, ctx, acc, locale):
    text = T("This action is unavailable.", "Ця дія вже недоступна.")
    reply(db, ctx, acc, text.render(locale))
    return "group_unavailable"
