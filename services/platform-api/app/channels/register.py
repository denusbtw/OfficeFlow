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
from app.core import telegram


def _events(db, acc, owner, locale, command, arg):
    return telegram_native.events_menu(db, acc, owner, locale) if arg is None else "ignored"


def _booking(db, acc, owner, locale, command, arg):
    return telegram_native.booking_menu(db, acc, owner, locale, arg, create=command == "book_room")


def _finance_overview(db, acc, owner, locale, command, arg):
    if arg is not None:
        return "ignored"
    return telegram_native.business_menu(db, acc, owner, locale, command)


def register() -> None:
    telegram.register_finance_approvals_visibility(telegram_finance_native.approvals_visible)
    telegram.register_native_command("events_chat", _events)
    telegram.register_native_command("group_entry", telegram_group_entry.open_entry)
    for command in telegram_profiles_native.COMMANDS:
        telegram.register_native_command(command, telegram_profiles_native.profile_command)
    for command in ("bookings_chat", "book_room"):
        telegram.register_native_command(command, _booking)
    for command in telegram_food_native.COMMANDS:
        telegram.register_native_command(command, telegram_food_native.food_command)
    for command in telegram_finance_native.COMMANDS:
        telegram.register_native_command(command, telegram_finance_native.finance_command)
    telegram.register_native_command("finance_chat", _finance_overview)
    telegram.register_native_callback("r", telegram_native.rsvp_callback)
    telegram.register_native_callback("b", telegram_native.booking_callback)
    telegram.register_native_callback("c", telegram_native.booking_callback)
    telegram.register_native_callback("f", telegram_food_native.food_callback)
    telegram.register_native_callback("tf", telegram_finance_native.finance_callback)
    telegram.register_ai_booking_cancel(
        telegram_booking_cancel.handle, telegram_booking_cancel.configured
    )
    telegram.register_ai_rsvp(telegram_rsvp_rpc.handle_callback, telegram_rsvp_rpc.configured)
