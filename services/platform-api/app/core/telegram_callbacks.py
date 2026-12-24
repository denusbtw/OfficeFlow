"""The steps that every private bot button shares: envelope, person, tenant, signature, one use.

A channel adapter adds the shape of its own `callback_data` and the business call. Text that
came back from Telegram is only trusted where a signature made here covers it.
"""

import base64
import hashlib
import hmac
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core import modules, telegram
from app.core import telegram_profile_grants as profiles
from app.core.config import get_settings
from app.core.context import TenantContext, resolve_tenant_context
from app.core.l10n import T, resolve
from app.core.models import User
from app.core.telegram_models import TelegramAccount, TelegramAuthReplay, digest

MAX_DATA_BYTES = 64  # Bot API limit of callback_data


@dataclass(frozen=True)
class PrivateCallback:
    tg_id: int
    data: str
    message_id: int | None
    # Telegram said so, as opposed to left it out.
    declared_human: bool
    language_code: str | None


@dataclass(frozen=True)
class Click:
    """A button pressed by a linked person in an organization where they may use the module."""

    account: TelegramAccount
    owner: User
    ctx: TenantContext
    locale: str


def _positive(value: Any) -> bool:
    return type(value) is int and value > 0


def parse(callback: Any) -> PrivateCallback | None:
    """The envelope of a button pressed by a person in their own private chat."""
    if not isinstance(callback, dict):
        return None
    sender, message, data = callback.get("from"), callback.get("message"), callback.get("data")
    if not isinstance(sender, dict) or not isinstance(message, dict) or not isinstance(data, str):
        return None
    chat, tg_id = message.get("chat"), sender.get("id")
    if not isinstance(chat, dict) or chat.get("type") != "private":
        return None
    if not _positive(tg_id) or type(chat.get("id")) is not int or chat["id"] != tg_id:
        return None
    if sender.get("is_bot") is True or len(data.encode()) > MAX_DATA_BYTES:
        return None
    message_id = message.get("message_id")
    return PrivateCallback(
        tg_id=tg_id,
        data=data,
        message_id=message_id if _positive(message_id) else None,
        declared_human=sender.get("is_bot") is False,
        language_code=sender.get("language_code"),
    )


def linked(db: Session, tg_id: int) -> tuple[TelegramAccount, User] | None:
    """The active person behind a Telegram id. Holds the profile lock until the commit, so
    nobody can switch or unlink the profile while the button takes effect."""
    account = profiles.lookup(db, tg_id)
    if account is None or account.blocked_at is not None:
        return None
    owner = db.get(User, account.user_id, populate_existing=True)
    return (account, owner) if owner is not None and owner.status == "ACTIVE" else None


def private_context(
    db: Session, account: TelegramAccount, owner: User, module: str
) -> TenantContext | None:
    """The organization a private command works in: the selected one, or the only one.
    An ambiguous choice, or an organization without the module, gives no context."""
    orgs = profiles.member_orgs(db, account)
    if len(orgs) != 1 or not modules.is_enabled(db, orgs[0], module):
        return None
    return resolve_tenant_context(db, owner, orgs[0])


def authorize(db: Session, callback: PrivateCallback, module: str) -> Click | None:
    """Who pressed the button and what they may do now, not when the card was sent."""
    person = linked(db, callback.tg_id)
    if person is None:
        return None
    account, owner = person
    ctx = private_context(db, account, owner, module)
    if ctx is None:
        return None
    return Click(account, owner, ctx, resolve(owner.locale, callback.language_code))


def sign(domain: str, account: TelegramAccount, body: str, length: int) -> str:
    """Bind a button to the account, its current profile and `body`. The result is cut to fit
    callback_data; 80 bits or more remain, and every guess costs one verified update."""
    secret = get_settings().telegram_webhook_secret
    if secret is None:
        raise RuntimeError("Telegram webhook is not configured")
    message = (
        f"officeflow:telegram-{domain}:v1:{profiles.signature_scope(account)}:"
        f"{account.telegram_user_id}:{body}"
    )
    return hmac.new(
        secret.get_secret_value().encode(), message.encode(), hashlib.sha256
    ).hexdigest()[:length]


def claim(db: Session, key: str, expires: int) -> bool:
    """Use a button up, in the transaction of its effect. False if it was already used.
    `expires` is the last second in which the button is valid."""
    kept_until = datetime.fromtimestamp(expires, UTC) + timedelta(minutes=1)
    return (
        db.execute(
            insert(TelegramAuthReplay)
            .values(digest=digest(key), expires_at=kept_until)
            .on_conflict_do_nothing()
            .returning(TelegramAuthReplay.digest)
        ).scalar()
        is not None
    )


def reply(
    db: Session, ctx: TenantContext, account: TelegramAccount, text: str, markup=None
) -> None:
    telegram.queue(
        db,
        chat_id=account.telegram_user_id,
        user_id=account.user_id,
        organization_id=ctx.org_id,
        kind="REPLY",
        text=text,
        reply_markup=markup,
    )


def organization_required(db: Session, account: TelegramAccount, locale: str | None) -> str:
    telegram.reply(
        db,
        account.telegram_user_id,
        T(
            "Choose an organization in OfficeFlow first.",
            "Спершу оберіть організацію в OfficeFlow.",
        ),
        locale,
        telegram.mini_app_markup(locale),
        user_id=account.user_id,
    )
    return "native_org_required"


def button(text: str, data: str) -> dict[str, str]:
    if len(data.encode()) > MAX_DATA_BYTES:
        raise ValueError("Callback is too long")
    return {"text": text, "callback_data": data}


def base36(number: int) -> str:
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while number:
        number, remainder = divmod(number, 36)
        out = alphabet[remainder] + out
    return out or "0"


def encode_id(value: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(value.bytes).decode().rstrip("=")


def decode_id(value: str) -> uuid.UUID:
    """The id behind a 22-character code. ValueError unless it is the only spelling of it."""
    if len(value) != 22:
        raise ValueError("Invalid code")
    result = uuid.UUID(bytes=base64.urlsafe_b64decode(value + "=="))
    if encode_id(result) != value:
        raise ValueError("Invalid code")
    return result
