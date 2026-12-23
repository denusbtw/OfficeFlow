"""Public group links only navigate. Authorize and confirm in the private chat."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.channels import telegram_food_native, telegram_native
from app.core import telegram
from app.core import telegram_group_announcements as group
from app.core.errors import AppError
from app.core.l10n import T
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
    ctx = telegram_native._context(db, owner, "food" if action == "f" else "events")
    if ctx is None:
        telegram._reply(
            db,
            acc.telegram_user_id,
            T("No eligible organization.", "Немає доступної організації."),
            locale,
            user_id=acc.user_id,
        )
        return "native_org_required"
    try:
        if action == "f":
            session = food.get_session(db, ctx, key)
            if session.audience != "ORGANIZATION" or session.event_id is not None:
                return _unavailable(db, ctx, acc, locale)
            return telegram_food_native.food_command(
                db, acc, owner, locale, "food_menu", telegram_food_native._code(key)
            )
        event = events.get_visible(db, ctx, key)
        if (
            event.visibility != "ORGANIZATION"
            or event.published_at is None
            or event.archived_at is not None
            or event.status not in ("SCHEDULED", "ACTIVE")
        ):
            return _unavailable(db, ctx, acc, locale)
        local = event.starts_at.astimezone(ZoneInfo(event.timezone))
        title = f"{group.public_title(event.title)}\n{local:%Y-%m-%d %H:%M} ({event.timezone})"
        if action == "e":
            telegram_native._reply(db, ctx, acc, title)
            return "group_event_detail"
        now = datetime.now(UTC)
        events._require_open_registration(event, now)
        code = telegram_food_native._code(key)
        exp = int(now.timestamp()) + telegram_native.TTL
        signature = telegram_native._signature(acc, ctx.org_id, code, action, exp)
        label = (
            T("Confirm attendance", "Підтвердити участь")
            if action == "y"
            else T("Confirm decline", "Підтвердити відмову")
        )
        button = {
            "text": label.render(locale),
            "callback_data": f"r:{code}:{action}:{exp}:{signature}",
        }
        telegram_native._reply(db, ctx, acc, title, {"inline_keyboard": [[button]]})
        return "group_rsvp_preview"
    except AppError:
        return _unavailable(db, ctx, acc, locale)


def _unavailable(db, ctx, acc, locale):
    telegram_native._reply(
        db,
        ctx,
        acc,
        T("This action is unavailable.", "Ця дія вже недоступна.").render(locale),
    )
    return "group_unavailable"
