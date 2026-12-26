"""What the bot does with a verified update: private commands, menus, group connection.

Domain channels register their commands and buttons here at the composition boundary
(`app.channels.register`); Core owns the transport, identity and navigation only.
"""

import hashlib
import hmac
import re
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core import audit, modules, telegram, telegram_ai_jobs, telegram_callbacks
from app.core import telegram_group_announcements as announcements
from app.core import telegram_profile_grants as profiles
from app.core.config import get_settings
from app.core.context import resolve_tenant_context
from app.core.errors import AppError
from app.core.l10n import T, resolve
from app.core.models import Organization, User
from app.core.permissions import Perm
from app.core.telegram import reply
from app.core.telegram_models import (
    TelegramAccount,
    TelegramDestination,
    TelegramLinkCode,
    TelegramUpdate,
    digest,
)

_COMMAND = re.compile(r"^/([a-z_]+)(?:@(\w+))?(?:\s+(\S+))?\s*$", re.IGNORECASE)
# Private business commands accept structured multi-word values.
_PRIVATE_COMMAND = re.compile(r"^/([a-z_]+)(?:@(\w+))?(?:[ \t]+([^\r\n]{1,1500}))?$", re.IGNORECASE)
_ASK_COMMAND = re.compile(r"^/ask(?:@(\w+))?(?:\s+(.+))?$", re.IGNORECASE | re.DOTALL)
MAX_MESSAGE = 1600

# ------------------------------------------------------------------ registry

NativeCommand = Callable[[Session, TelegramAccount, User, str, str, str | None], str]
NativeCallback = Callable[[Session, dict[str, Any]], str]
AiCallback = Callable[[Session, dict[str, Any], int], str]


@dataclass(frozen=True)
class AiAction:
    """A command that lets the assistant propose one change on a card with its own buttons."""

    handler: AiCallback
    configured: Callable[[], bool]
    unavailable: T
    usage: T


_native_commands: dict[str, NativeCommand] = {}
_native_callbacks: dict[str, NativeCallback] = {}
_ai_actions: dict[str, AiAction] = {}
_ai_callbacks: dict[str, AiCallback] = {}
_finance_approvals_visible: Callable[[Session, TelegramAccount], bool] | None = None


def register_native_command(command: str, handler: NativeCommand) -> None:
    _native_commands[command] = handler


def register_native_callback(prefix: str, handler: NativeCallback) -> None:
    _native_callbacks[prefix] = handler


def register_ai_action(command: str, prefix: str, action: AiAction) -> None:
    _ai_actions[command] = action
    _ai_callbacks[prefix] = action.handler


def register_finance_approvals_visibility(rule: Callable[[Session, TelegramAccount], bool]) -> None:
    global _finance_approvals_visible
    _finance_approvals_visible = rule


# ------------------------------------------------------------------ menu

_PRIVATE_SECTIONS = {
    "profile": T("Account / role", "Акаунт / роль"),
    "events": T("Events", "Події"),
    "bookings": T("Bookings", "Бронювання"),
    "food": T("Food", "Харчування"),
    "finance": T("Finance", "Фінанси"),
    "approvals": T("Financial approvals", "Фінансові погодження"),
    "activity": T("Inbox", "Сповіщення"),
    "ai": T("AI assistant", "AI-асистент"),
}
_SECTION_MODULES = {
    "events": "events",
    "bookings": "booking",
    "food": "food",
    "finance": "finance",
}
# Sections answered in the chat; the others open the Mini App.
_SECTION_COMMANDS = {
    "profile": "profile",
    "events": "events_chat",
    "bookings": "bookings_chat",
    "food": "food_chat",
    "finance": "finance_chat",
    "approvals": "approvals_chat",
}
_MAIN_MENU = T("Main menu", "Головне меню")
_FRESH_MENU = T(
    "This button expired or was already used. Choose a fresh menu item.",
    "Кнопка прострочена або вже використана. Оберіть пункт оновленого меню.",
)
_MENU_BUTTON = re.compile(r"p:([a-z]+):([0-9a-f]{24})")
# Buttons sent before the persistent menu. They lived ten minutes and only refresh now.
_LEGACY_MENU_BUTTON = re.compile(r"m:([a-z]+):([0-9]{1,10}):([0-9a-f]{12}):([0-9a-f]{24})")


def _navigation_markup(locale: str | None, section: str) -> dict | None:
    url = get_settings().telegram_mini_app_url
    if not url:
        return None
    parts = urlsplit(url)
    params = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k not in {"startapp", "tgWebAppStartParam"}
    ]
    params.append(("startapp", section))
    target = urlunsplit(parts._replace(query=urlencode(params)))
    label = _PRIVATE_SECTIONS[section].render(locale)
    return {"inline_keyboard": [[{"text": label, "web_app": {"url": target}}]]}


def _account_sections(db: Session, account: TelegramAccount) -> set[str]:
    org_ids = profiles.member_orgs(db, account)
    if not org_ids:
        return {"profile"}
    sections = {"profile", "activity", "ai"}
    for section, module in _SECTION_MODULES.items():
        if any(modules.is_enabled(db, org_id, module) for org_id in org_ids):
            sections.add(section)
    # The private native queue handles Finance, not event approvals. Its own adapter
    # checks the selected membership and any current delegated authority.
    if "finance" in sections and len(org_ids) == 1 and _finance_approvals_visible is not None:
        if _finance_approvals_visible(db, account):
            sections.add("approvals")
    return sections


def _menu_mac(payload: str) -> str:
    return hmac.new(telegram.bot_token().encode(), payload.encode(), hashlib.sha256).hexdigest()[
        :24
    ]


def _legacy_menu_signature(acc: TelegramAccount, section: str, expires: int, nonce: str) -> str:
    return _menu_mac(
        f"officeflow:telegram-menu:v1:{acc.id}:{acc.telegram_user_id}:{section}:{expires}:{nonce}"
    )


def _menu_signature(acc: TelegramAccount, section: str) -> str:
    # Navigation is read-only and never a session or business authorization.
    return _menu_mac(f"officeflow:telegram-navigation:v2:{acc.id}:{acc.telegram_user_id}:{section}")


def _menu_button(acc: TelegramAccount, section: str, label: T, locale: str | None) -> dict:
    return telegram_callbacks.button(
        label.render(locale), f"p:{section}:{_menu_signature(acc, section)}"
    )


def refresh_menu(db: Session, acc: TelegramAccount, locale: str | None, text: T) -> None:
    sections = _account_sections(db, acc)
    rows = [
        [_menu_button(acc, section, label, locale)]
        for section, label in _PRIVATE_SECTIONS.items()
        if section in sections
    ]
    reply(
        db,
        acc.telegram_user_id,
        text,
        locale,
        {"inline_keyboard": rows},
        user_id=acc.user_id,
    )


def _back_markup(acc: TelegramAccount, locale: str | None) -> dict:
    labels = (("back", T("Back", "Назад")), ("main", _MAIN_MENU))
    return {
        "inline_keyboard": [[_menu_button(acc, target, label, locale) for target, label in labels]]
    }


def _menu_callback(db: Session, callback: dict[str, Any]) -> str:
    pressed = telegram_callbacks.parse(callback)
    if pressed is None:
        return "ignored"
    current = _MENU_BUTTON.fullmatch(pressed.data)
    legacy = _LEGACY_MENU_BUTTON.fullmatch(pressed.data)
    person = telegram_callbacks.linked(db, pressed.tg_id) if current or legacy else None
    if person is None:
        return "ignored"
    acc, owner = person
    if legacy is not None:
        section, expires, nonce, signature = legacy.groups()
        expected = _legacy_menu_signature(acc, section, int(expires), nonce)
        return "callback_expired" if hmac.compare_digest(signature, expected) else "ignored"
    if current is None:
        return "ignored"
    section, signature = current.groups()
    if not hmac.compare_digest(signature, _menu_signature(acc, section)):
        return "ignored"
    locale = resolve(owner.locale, pressed.language_code)
    if section in ("back", "main"):
        refresh_menu(db, acc, locale, _MAIN_MENU)
        return "callback_navigation"
    if section not in _account_sections(db, acc):
        gone = T(
            "That section is no longer available. Choose another.",
            "Цей розділ більше недоступний. Оберіть інший.",
        )
        refresh_menu(db, acc, locale, gone)
        return "callback_unavailable"
    command = _SECTION_COMMANDS.get(section, section)
    handler = _native_commands.get(command)
    if handler is not None:
        handler(db, acc, owner, locale, command, None)
    else:
        _private(db, callback["from"], section, None)
    reply(
        db,
        pressed.tg_id,
        T("Navigation", "Навігація"),
        locale,
        _back_markup(acc, locale),
        user_id=acc.user_id,
    )
    return "callback_navigation"


# ------------------------------------------------------------------ updates


def handle_update(db: Session, update: dict) -> str:
    """Process one verified update. Idempotent by update_id."""
    uid = update.get("update_id")
    if not isinstance(uid, int):
        return "ignored"
    fresh = db.execute(
        insert(TelegramUpdate)
        .values(update_id=uid)
        .on_conflict_do_nothing()
        .returning(TelegramUpdate.update_id)
    ).scalar()
    if fresh is None:
        return "duplicate"
    if "callback_query" in update:
        return _on_callback(db, update["callback_query"], uid)
    if "my_chat_member" in update:
        return _on_membership(db, update["my_chat_member"])
    return _on_message(db, update.get("message"), uid)


def _on_callback(db: Session, callback: Any, uid: int) -> str:
    if not isinstance(callback, dict) or not isinstance(callback.get("data"), str):
        return "ignored"
    prefix = callback["data"].partition(":")[0]
    ai_handler = _ai_callbacks.get(prefix)
    if ai_handler is not None:
        return ai_handler(db, callback, uid)
    handler = _CORE_CALLBACKS.get(prefix) or _native_callbacks.get(prefix)
    if handler is None:
        return "ignored"
    result = handler(db, callback)
    if result in ("callback_expired", "callback_replayed"):
        pressed = telegram_callbacks.parse(callback)
        person = telegram_callbacks.linked(db, pressed.tg_id) if pressed is not None else None
        if pressed is not None and person is not None:
            acc, owner = person
            refresh_menu(db, acc, resolve(owner.locale, pressed.language_code), _FRESH_MENU)
    return result


def _bot_matches(bot: str | None) -> bool:
    return not bot or bot.lower() == (get_settings().telegram_bot_username or "").lower()


def _on_message(db: Session, message: Any, uid: int) -> str:
    if not isinstance(message, dict) or not isinstance(message.get("text"), str):
        return "ignored"
    chat, sender = message.get("chat") or {}, message.get("from") or {}
    if type(chat.get("id")) is not int or type(sender.get("id")) is not int:
        return "ignored"
    raw = message["text"].strip()
    if chat.get("type") == "private":
        if chat["id"] != sender["id"]:
            return "ignored"
        return _on_private_message(db, uid, chat, sender, raw)
    return _on_group_message(db, chat, sender, raw)


def _on_private_message(db: Session, uid: int, chat: dict, sender: dict, raw: str) -> str:
    ask = _ASK_COMMAND.fullmatch(raw)
    if ask is not None:
        bot, arg = ask.group(1), ask.group(2)
        if not _bot_matches(bot):
            return "ignored"
        if len(raw) > MAX_MESSAGE:
            return _reply_ai_limit(db, chat, sender)
        question = arg.strip() if arg else None
        if question:
            return _ask_ai(db, uid, chat, sender, question)
        return _private(db, sender, "ask", None)
    if len(raw) > MAX_MESSAGE:
        if not raw.startswith("/") and telegram_ai_jobs.enabled():
            return _reply_ai_limit(db, chat, sender)
        return "ignored"
    found = _PRIVATE_COMMAND.fullmatch(raw)
    if found is None:
        if raw and not raw.startswith("/") and telegram_ai_jobs.enabled():
            return _ask_ai(db, uid, chat, sender, raw)
        return "ignored"
    command, bot, arg = found.group(1).lower(), found.group(2), found.group(3)
    if not _bot_matches(bot):
        return "ignored"
    return _on_private_command(db, uid, chat, sender, command, arg)


def _on_group_message(db: Session, chat: dict, sender: dict, raw: str) -> str:
    if len(raw) > MAX_MESSAGE or chat.get("type") not in ("group", "supergroup"):
        return "ignored"
    found = _COMMAND.fullmatch(raw)
    if found is None:
        return "ignored"
    command, bot, arg = found.group(1).lower(), found.group(2), found.group(3)
    if not _bot_matches(bot):
        return "ignored"  # addressed to another bot in a group
    if command == "connect" and arg:
        return _connect_group(db, chat, sender, arg)
    return "ignored"  # nothing else is answered in groups: no data leaks there


def _reply_ai_limit(db: Session, chat: dict, sender: dict) -> str:
    code = "private_ai_too_long" if telegram_ai_jobs.enabled() else "private_ai_disabled"
    reply(db, chat["id"], _AI_FEEDBACK[code], telegram.reader_locale(db, sender))
    return code


def _on_private_command(
    db: Session, uid: int, chat: dict, sender: dict, command: str, arg: str | None
) -> str:
    if command == "ask" and arg:
        return _ask_ai(db, uid, chat, sender, arg)
    action = _ai_actions.get(command)
    if action is None:
        return _private(db, sender, command, arg)
    if arg and action.configured():
        return _ask_ai(db, uid, chat, sender, f"/{command} {arg}")
    available = action.configured()
    text = action.usage if available else action.unavailable
    reply(db, chat["id"], text, telegram.reader_locale(db, sender))
    return "private_ai_invalid" if available else "private_ai_unavailable"


_AI_FEEDBACK = {
    "private_ai_queued": T(
        "Working on your question. This can take a moment.",
        "Опрацьовую запит. Це може зайняти трохи часу.",
    ),
    "private_ai_busy": T(
        "Please wait for the previous answer.", "Зачекайте на попередню відповідь."
    ),
    "private_ai_link_required": T(
        "Link your OfficeFlow account first.", "Спочатку прив'яжіть обліковий запис OfficeFlow."
    ),
    "private_ai_invalid": T("Enter a short question.", "Введіть коротке запитання."),
    "private_ai_too_long": T(
        "Your question is too long (maximum 1,600 characters).",
        "Запитання занадто довге (максимум 1600 символів).",
    ),
    "private_ai_disabled": T(
        "Native AI is unavailable. Use OfficeFlow.",
        "AI у Telegram недоступний. Відкрийте OfficeFlow.",
    ),
    "private_ai_unavailable": T(
        "AI access is unavailable for this account.", "AI недоступний для цього акаунта."
    ),
}


def _ask_ai(db: Session, update_id: int, chat: dict, sender: dict, question: str) -> str:
    result = telegram_ai_jobs.enqueue_private_question(
        db, update_id=update_id, chat=chat, sender=sender, question=question
    )
    feedback = _AI_FEEDBACK.get(result)
    if feedback is not None:
        reply(db, chat["id"], feedback, telegram.reader_locale(db, sender))
    return result


# ------------------------------------------------------------------ private commands


@dataclass(frozen=True)
class _Visitor:
    """Who writes in a private chat. Without a linked account, only the Telegram id is known."""

    tg_id: int
    account: TelegramAccount | None
    owner: User | None
    # Before an account is linked, the language of the Telegram app is all we know.
    locale: str
    username: str | None
    first_name: str | None

    def say(self, db: Session, text: T, markup: dict | None = None) -> None:
        user_id = self.account.user_id if self.account is not None else None
        reply(db, self.tg_id, text, self.locale, markup, user_id=user_id)


def _private(db: Session, sender: dict, command: str, arg: str | None) -> str:
    acc = profiles.lookup(db, sender["id"])
    owner = db.get(User, acc.user_id) if acc is not None else None
    who = _Visitor(
        tg_id=sender["id"],
        account=acc,
        owner=owner,
        locale=resolve(owner.locale if owner else None, sender.get("language_code")),
        username=sender.get("username") or None,
        first_name=sender.get("first_name") or None,
    )
    open_command = _OPEN_COMMANDS.get(command)
    if open_command is not None:
        outcome = open_command(db, who, command, arg)
        if outcome is not None:
            return outcome
    if acc is None:
        who.say(
            db,
            T(
                "To use OfficeFlow here, link your account: OfficeFlow web app, "
                "Profile, Telegram, then open the link it gives you.",
                "Щоб користуватися OfficeFlow тут, під’єднайте обліковий запис: вебзастосунок "
                "OfficeFlow, Профіль, Telegram, а потім відкрийте отримане посилання.",
            ),
        )
        return "help_unlinked"
    if owner is None or owner.status != "ACTIVE":
        who.say(
            db, T("OfficeFlow account is unavailable.", "Обліковий запис OfficeFlow недоступний.")
        )
        return "account_inactive"
    handler = _native_commands.get(command)
    if handler is not None:
        return handler(db, acc, owner, who.locale, command, arg)
    return _navigate(db, who, acc, "ai" if command == "assistant" else command, arg)


def _navigate(
    db: Session, who: _Visitor, acc: TelegramAccount, command: str, arg: str | None
) -> str:
    if command == "ai" and arg is None and telegram_ai_jobs.enabled():
        who.say(
            db,
            T(
                "Ask a question here. I can look up approved corporate knowledge.",
                "Запитуйте тут. Можу знайти затверджені корпоративні знання.",
            ),
        )
        return "native_ai_ready"
    if command in _PRIVATE_SECTIONS and arg is None:
        allowed = command in _account_sections(db, acc)
        markup = _navigation_markup(who.locale, command) if allowed else None
        text = (
            T(
                "Open this section in OfficeFlow. "
                "Your organization and permissions are checked there.",
                "Відкрийте розділ OfficeFlow. Організація та права перевіряються в застосунку.",
            )
            if markup
            else T("Mini App is unavailable.", "Mini App недоступний.")
        )
        who.say(db, text, markup)
        return "navigation"
    if command in ("organization", "organizations"):
        who.say(
            db,
            T(
                "Open OfficeFlow and choose your organization at the top.",
                "Відкрийте OfficeFlow та виберіть організацію вгорі.",
            ),
            telegram.mini_app_markup(who.locale),
        )
        return "organization"
    refresh_menu(
        db,
        acc,
        who.locale,
        T(
            "OfficeFlow: /events_chat, /bookings_chat, /book_room, "
            "/food_chat, /finance_chat, /approvals_chat; "
            "or send /events, /bookings, /food, /finance, "
            "/approvals, /activity, /ai, /organization. Notifications: /notifications_on, "
            "/notifications_off. Unlink: /unlink.",
            "OfficeFlow: /events_chat, /bookings_chat, /book_room, "
            "/food_chat, /finance_chat, /approvals_chat; "
            "або надішліть /events, /bookings, /food, /finance, "
            "/approvals, /activity, /ai, /organization. Сповіщення: /notifications_on, "
            "/notifications_off. Від’єднати: /unlink.",
        ),
    )
    return "help"


def _start(db: Session, who: _Visitor, _command: str, arg: str | None) -> str | None:
    if not arg:
        return None
    # Generic group links carry no object. New announcements link to one directly.
    generic = {"of_group_events": "events_chat", "of_group_food": "food_chat"}.get(arg)
    if generic is None and announcements.decode_entry(arg) is None:
        return _claim_link(db, who, arg)
    if who.account is None or who.owner is None or who.owner.status != "ACTIVE":
        who.say(db, _AI_FEEDBACK["private_ai_link_required"])
        return "help_unlinked"
    command = generic or "group_entry"
    handler = _native_commands.get(command)
    if handler is None:
        return "ignored"
    return handler(
        db, who.account, who.owner, who.locale, command, None if generic is not None else arg
    )


def _claim_link(db: Session, who: _Visitor, token: str) -> str:
    scope, _ = profiles.transport(db, who.tg_id)
    proof = db.get(profiles.Proof, digest(token)) if profiles.switching_enabled() else None
    # Another profile joins a chat that already has one only with a password-session proof.
    additional = (
        scope is not None
        and proof is not None
        and not proof.used
        and proof.expires_at > datetime.now(UTC)
    )
    if (who.account is not None or scope is not None) and not additional:
        who.say(
            db,
            T(
                "This Telegram account is already linked. Send /unlink first.",
                "Цей обліковий запис Telegram уже під’єднано. Спершу надішліть /unlink.",
            ),
        )
        return "already_linked"
    code = telegram.open_code(db, token, "USER")
    if code is None:
        who.say(
            db,
            T(
                "This link is invalid or expired. Create a new one in "
                "OfficeFlow: Profile, Telegram.",
                "Посилання недійсне або прострочене. Створіть нове в "
                "OfficeFlow: Профіль, Telegram.",
            ),
        )
        return "invalid_code"
    if code.claimed_at is not None and code.claimed_telegram_user_id != who.tg_id:
        # Somebody else already used this link: never let a later claim win.
        who.say(
            db,
            T(
                "This link was already used. Create a new one in OfficeFlow.",
                "Цим посиланням уже скористалися. Створіть нове в OfficeFlow.",
            ),
        )
        return "code_taken"
    if additional and proof is not None and scope is not None:
        if proof.claimed_account_id != scope.account_id:
            profiles.claim(
                db,
                verified_private_sender=who.tg_id,
                chat_id=who.tg_id,
                chat_type="private",
                token=token,
            )
    code.claimed_telegram_user_id, code.claimed_at = who.tg_id, datetime.now(UTC)
    code.claimed_username, code.claimed_first_name = who.username, who.first_name
    db.flush()
    who.say(
        db,
        T(
            "Almost done: confirm the link in the OfficeFlow web app "
            "(Profile, Telegram). Nothing is shared until you confirm.",
            "Майже готово: підтвердьте під’єднання у вебзастосунку OfficeFlow "
            "(Профіль, Telegram). До підтвердження нічого не передається.",
        ),
    )
    return "claimed"


def _unlink(db: Session, who: _Visitor, _command: str, _arg: str | None) -> str:
    if who.account is None:
        who.say(
            db,
            T(
                "This Telegram account is not linked.",
                "Цей обліковий запис Telegram не під’єднано.",
            ),
        )
        return "not_linked"
    telegram.unlink(db, who.account.user_id, who.account.user_id)
    # Names no user: the binding this chat had is gone.
    reply(
        db,
        who.tg_id,
        T(
            "Unlinked. You will not receive OfficeFlow messages here.",
            "Від’єднано. Повідомлення OfficeFlow сюди більше не надходитимуть.",
        ),
        who.locale,
    )
    return "unlinked"


def _notifications(db: Session, who: _Visitor, command: str, _arg: str | None) -> str | None:
    if who.account is None:
        return None
    who.account.notifications_enabled = command == "notifications_on"
    who.say(
        db,
        T("Notifications on.", "Сповіщення ввімкнено.")
        if who.account.notifications_enabled
        else T("Notifications off.", "Сповіщення вимкнено."),
    )
    return command


# ------------------------------------------------------------------ profile selection

CHOICE_TTL = timedelta(minutes=5)


def _show_profiles(db: Session, who: _Visitor, _command: str, arg: str | None) -> str | None:
    if arg or not profiles.switching_enabled():
        return None
    choices = profiles.member_choices(db, who.tg_id)
    scope, _ = profiles.transport(db, who.tg_id)
    if not choices or scope is None:
        return None
    # At most one menu per proven transport; no click can resurrect an old
    # selection after a newer menu or a scope change.
    db.execute(
        delete(profiles.Selection).where(
            profiles.Selection.grant_id.in_(
                select(profiles.ProfileGrant.id).where(
                    profiles.ProfileGrant.account_id == scope.account_id
                )
            )
        )
    )
    rows = []
    for grant, owner, org in choices:
        token = secrets.token_urlsafe(18)
        db.add(
            profiles.Selection(
                digest=digest(token),
                grant_id=grant.id,
                organization_id=org.id,
                epoch=scope.epoch,
                expires_at=datetime.now(UTC) + CHOICE_TTL,
            )
        )
        label = f"{_one_line(owner.full_name, 70)} · {_one_line(org.name, 70)}"
        rows.append([telegram_callbacks.button(label, f"pf:{token}")])
    who.say(
        db,
        T(
            "Select a verified account and organization to activate.",
            "Виберіть підтверджений обліковий запис і організацію для активації.",
        ),
        {"inline_keyboard": rows},
    )
    return "profile_choices"


def _one_line(text: str, limit: int) -> str:
    return " ".join(text.split())[:limit]


def _choose_profile(db: Session, callback: dict[str, Any]) -> str:
    pressed = telegram_callbacks.parse(callback)
    if pressed is None or not pressed.declared_human or not profiles.switching_enabled():
        return "ignored"
    scope, _ = profiles.transport(db, pressed.tg_id)
    if not re.fullmatch(r"pf:[A-Za-z0-9_-]{24}", pressed.data) or scope is None:
        return "ignored"
    selection = db.scalar(
        select(profiles.Selection)
        .join(profiles.ProfileGrant, profiles.ProfileGrant.id == profiles.Selection.grant_id)
        .where(
            profiles.Selection.digest == digest(pressed.data[3:]),
            profiles.ProfileGrant.account_id == scope.account_id,
            profiles.Selection.epoch == scope.epoch,
            profiles.Selection.expires_at > datetime.now(UTC),
        )
        .with_for_update()
    )
    if selection is None:
        return "profile_choice_expired"
    try:
        with db.begin_nested():
            chosen = profiles.switch(
                db,
                verified_private_sender=pressed.tg_id,
                chat_id=pressed.tg_id,
                chat_type="private",
                grant_id=selection.grant_id,
                org_id=selection.organization_id,
                expected_epoch=selection.epoch,
            )
    except AppError as error:
        legacy = error.code == "profile_legacy_sessions"
        return "profile_legacy_sessions" if legacy else "profile_unavailable"
    db.delete(selection)
    acc = db.get_one(TelegramAccount, chosen.account_id)
    owner = db.get_one(User, chosen.user_id)
    org = db.get_one(Organization, chosen.org_id)
    refresh_menu(
        db,
        acc,
        resolve(owner.locale, pressed.language_code),
        T(
            "Active: {name} · {org}. /profile shows your current role.",
            "Активний профіль: {name} · {org}. /profile показує поточну роль.",
            name=_one_line(owner.full_name, 120),
            org=_one_line(org.name, 120),
        ),
    )
    return "profile_switched"


# Commands that also make sense without a linked account. None: not handled, go on.
_OpenCommand = Callable[[Session, _Visitor, str, str | None], str | None]
_OPEN_COMMANDS: dict[str, _OpenCommand] = {
    "start": _start,
    "profiles": _show_profiles,
    "unlink": _unlink,
    "notifications_on": _notifications,
    "notifications_off": _notifications,
}
_CORE_CALLBACKS: dict[str, NativeCallback] = {
    "p": _menu_callback,
    "m": _menu_callback,
    "pf": _choose_profile,
}


# ------------------------------------------------------------------ groups


def _still_authorized(db: Session, code: TelegramLinkCode, org_id: uuid.UUID) -> bool:
    author = db.get(User, code.user_id)
    if author is None:
        return False
    try:
        resolve_tenant_context(db, author, org_id).require(Perm.TELEGRAM_MANAGE)
    except AppError:
        return False
    return True


def _connect_group(db: Session, chat: dict, sender: dict, token: str) -> str:
    language = sender.get("language_code")
    code = telegram.open_code(db, token, "GROUP")
    # Read before the session is confined to the code's organization: the chat may
    # belong to another one.
    connected = db.scalar(
        select(TelegramDestination.id).where(
            TelegramDestination.chat_id == chat["id"], TelegramDestination.status == "ACTIVE"
        )
    )
    org_id = code.organization_id if code is not None else None
    if code is not None and connected is not None:
        reply(
            db,
            chat["id"],
            T(
                "This chat is already connected to an organization.",
                "Цей чат уже під’єднано до організації.",
            ),
            language,
        )
        return "already_connected"
    if code is None or org_id is None or not _still_authorized(db, code, org_id):
        reply(
            db,
            chat["id"],
            T(
                "This connection code is invalid or expired.",
                "Код під’єднання недійсний або прострочений.",
            ),
            language,
        )
        return "invalid_code"
    org = db.get_one(Organization, org_id)
    destination = TelegramDestination(
        organization_id=org_id,
        chat_id=chat["id"],
        title=(chat.get("title") or "")[:300],
        chat_type=chat["type"],
        event_types=list(telegram.default_group_events() & set(announcements.event_types())),
        created_by_user_id=code.user_id,
    )
    db.add(destination)
    code.used_at = datetime.now(UTC)
    db.flush()
    audit.record(
        db,
        action="telegram.destination_connected",
        entity_type="telegram_destination",
        entity_id=destination.id,
        organization_id=org_id,
        actor_user_id=code.user_id,
        data={"chat_id": chat["id"], "by_telegram_user_id": sender["id"]},
    )
    reply(
        db,
        chat["id"],
        T(
            "Connected to {org}. This chat will receive public announcements only.",
            "Під’єднано до {org}. Сюди надходитимуть лише загальні оголошення.",
            org=org.name,
        ),
        org.locale,
    )
    return "connected"


def _on_membership(db: Session, update: dict) -> str:
    chat = update.get("chat") or {}
    status = (update.get("new_chat_member") or {}).get("status")
    gone = status in ("left", "kicked")
    if not gone and (status != "member" or chat.get("type") != "private"):
        return "ignored"
    now = datetime.now(UTC)
    if chat.get("type") == "private":
        for row in profiles.transport(db, chat.get("id")):
            if row is not None:
                row.blocked_at = now if gone else None
        return "blocked" if gone else "unblocked"
    for destination in db.scalars(
        select(TelegramDestination).where(
            TelegramDestination.chat_id == chat.get("id"),
            TelegramDestination.status == "ACTIVE",
        )
    ):
        destination.status, destination.revoked_at = "REVOKED", now
    return "removed"
