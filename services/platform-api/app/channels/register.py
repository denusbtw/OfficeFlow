"""Wire Telegram channel adapters at the application composition boundary."""

from app.channels import (
    telegram_booking_cancel,
    telegram_finance_native,
    telegram_food_native,
    telegram_group_entry,
    telegram_native,
    telegram_profiles_native,
    telegram_rsvp_rpc,
)
from app.core import telegram_bot as bot
from app.core.l10n import T

_COMMANDS = {
    "events_chat": telegram_native.events_menu,
    "group_entry": telegram_group_entry.open_entry,
    "bookings_chat": telegram_native.booking_menu,
    "book_room": telegram_native.booking_menu,
    **dict.fromkeys(telegram_profiles_native.COMMANDS, telegram_profiles_native.profile_command),
    **dict.fromkeys(telegram_food_native.COMMANDS, telegram_food_native.food_command),
    **dict.fromkeys(telegram_finance_native.COMMANDS, telegram_finance_native.finance_command),
}
_CALLBACKS = {
    "r": telegram_native.rsvp_callback,
    "b": telegram_native.booking_callback,
    "c": telegram_native.booking_callback,
    "f": telegram_food_native.food_callback,
    "tf": telegram_finance_native.finance_callback,
}


def register() -> None:
    bot.register_finance_approvals_visibility(telegram_finance_native.approvals_visible)
    for command, handler in _COMMANDS.items():
        bot.register_native_command(command, handler)
    for prefix, callback in _CALLBACKS.items():
        bot.register_native_callback(prefix, callback)
    bot.register_ai_action(
        "ai_cancel_booking",
        "acb",
        bot.AiAction(
            handler=telegram_booking_cancel.handle,
            configured=telegram_booking_cancel.configured,
            unavailable=T(
                "AI booking cancellation is unavailable.",
                "Скасування бронювань через AI зараз недоступне.",
            ),
            usage=T(
                "Use /ai_cancel_booking followed by a resource name and time.",
                "Після /ai_cancel_booking вкажіть назву ресурсу та час бронювання.",
            ),
        ),
    )
    bot.register_ai_action(
        "ai_rsvp",
        "ar",
        bot.AiAction(
            handler=telegram_rsvp_rpc.handle_callback,
            configured=telegram_rsvp_rpc.configured,
            unavailable=T("AI RSVP is unavailable.", "AI RSVP недоступний."),
            usage=T(
                "Use /ai_rsvp followed by the event and your answer.",
                "Після /ai_rsvp вкажіть подію та свою відповідь.",
            ),
        ),
    )
