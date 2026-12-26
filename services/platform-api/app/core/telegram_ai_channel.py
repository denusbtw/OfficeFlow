"""Private Telegram AI worker adapter (disabled by default).

Call only from a durable worker for a verified private webhook, not the webhook's
HTTP transaction. The worker persists the question and linked-account/update
identity, never plaintext answer content. Each operation uses newly resolved
effective human access and a dedicated internal HMAC key. Prepare returns a
receipt; consume returns a short-lived, at-most-once answer for immediate private
delivery. Do NOT put that text into the general Telegram REPLY retry queue.
"""

import hashlib
import hmac
import json
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.core import telegram
from app.core.context import resolve_tenant_context
from app.core.db import session_factory
from app.core.errors import AppError
from app.core.models import User
from app.core.org_service import access_snapshot
from app.core.telegram_models import TelegramAccount, TelegramMessage
from app.core.telegram_profile_grants import Scope, member_orgs

_DOMAIN = b"officeflow:telegram-private:v1\n"
MAX_REQUEST_BYTES = 32_768  # the AI service refuses more


class PrivateAiUnavailable(Exception):
    """Safe public failure; never exposes a request body, credential or answer."""


@dataclass(frozen=True)
class ChannelConfig:
    base_url: str
    secret: str = field(repr=False)


def _config() -> ChannelConfig:
    base = os.environ.get("OFFICEFLOW_TELEGRAM_AI_BASE_URL", "").strip()
    secret = os.environ.get("OFFICEFLOW_TELEGRAM_AI_SECRET", "")
    try:
        url = urlsplit(base)
        valid = (
            url.scheme in {"http", "https"}
            and url.hostname
            and not url.username
            and not url.password
            and not url.query
            and not url.fragment
            and url.path in {"", "/"}
            and url.hostname in {"ai-agent", "localhost", "127.0.0.1", "::1"}
        )
        if not valid or len(secret.encode()) < 32:
            raise ValueError("channel disabled or invalid")
    except ValueError:
        raise PrivateAiUnavailable("Private AI channel unavailable") from None
    return ChannelConfig(base.rstrip("/"), secret)


def _stable(value):
    if isinstance(value, dict):
        return {k: _stable(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return sorted(
            (_stable(v) for v in value),
            key=lambda v: json.dumps(v, sort_keys=True, separators=(",", ":")),
        )
    return value


def _fingerprint(access: dict) -> str:
    return hashlib.sha256(
        json.dumps(_stable(access), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@dataclass(frozen=True)
class PrivateBinding:
    account_id: uuid.UUID
    telegram_user_id: int
    chat_id: int
    chat_type: str
    update_id: int
    locale: str

    def validate(self) -> None:
        if (
            self.chat_type != "private"
            or type(self.chat_id) is not int
            or type(self.telegram_user_id) is not int
            or self.chat_id != self.telegram_user_id
            or self.chat_id <= 0
            or type(self.update_id) is not int
            or self.update_id < 0
            or self.locale not in {"uk", "en"}
        ):
            raise PrivateAiUnavailable("Private AI channel unavailable")


@dataclass(frozen=True)
class AccessFingerprint:
    user_id: uuid.UUID
    organization_id: uuid.UUID
    sha256: str


@dataclass(frozen=True)
class NativeReceipt:
    binding: PrivateBinding
    access: AccessFingerprint
    receipt: uuid.UUID


@dataclass(frozen=True)
class NativeDelivery:
    binding: PrivateBinding
    access: AccessFingerprint
    text: str = field(repr=False)


def _resolve_fresh(binding: PrivateBinding) -> tuple[dict, AccessFingerprint]:
    """Always read a fresh authorization transaction outside the webhook session."""
    binding.validate()
    with session_factory()() as db:
        row = db.execute(
            select(TelegramAccount, User)
            .join(User, User.id == TelegramAccount.user_id)
            .where(
                TelegramAccount.id == binding.account_id,
                TelegramAccount.telegram_user_id == binding.telegram_user_id,
                TelegramAccount.blocked_at.is_(None),
                User.status == "ACTIVE",
            )
        ).first()
        if row is None:
            raise PrivateAiUnavailable("Private AI channel unavailable")
        acc, owner = row
        # Nonlocking snapshot by design: callback RPCs may already hold the
        # stable Telegram scope lock in a DIFFERENT request transaction.
        orgs = member_orgs(db, acc)
        scope = db.get(Scope, acc.id)
        epoch = scope.epoch if scope else 0
        if len(orgs) != 1:
            raise PrivateAiUnavailable("Private AI requires a single active organization")
        ctx = resolve_tenant_context(db, owner, orgs[0])
        access = json.loads(json.dumps(access_snapshot(db, ctx), default=str))
        if access.get("is_token") is not False or access.get("membership_kind") != "MEMBER":
            raise PrivateAiUnavailable("Private AI channel unavailable")
        bound = {"access": access, "telegram_profile_epoch": epoch} if epoch else access
        return access, AccessFingerprint(acc.user_id, ctx.org_id, _fingerprint(bound))


def _resolve(binding: PrivateBinding) -> tuple[dict, AccessFingerprint]:
    try:
        return _resolve_fresh(binding)
    except (AppError, SQLAlchemyError):
        raise PrivateAiUnavailable("Private AI channel unavailable") from None


def post_signed(
    path: str,
    payload: dict,
    *,
    secret: str,
    domain: bytes,
    header: str,
    timeout: httpx.Timeout,
    max_response: int = 2048,
) -> Any:
    """One HMAC-signed call to the AI service at its fixed internal origin. The signature
    covers the operation, the last part of the path. No credential, retry or redirect."""
    origin = _config().base_url
    body = json.dumps(payload, default=str, separators=(",", ":"), ensure_ascii=False).encode()
    if len(body) > MAX_REQUEST_BYTES:
        raise PrivateAiUnavailable("Private AI request is too large")
    operation = path.rpartition("/")[2].encode()
    signature = hmac.new(secret.encode(), domain + operation + b"\n" + body, hashlib.sha256)
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
            response = client.post(
                f"{origin}/internal/v1/{path}",
                content=body,
                headers={"Content-Type": "application/json", header: signature.hexdigest()},
            )
        if response.status_code != 200 or len(response.content) > max_response:
            raise PrivateAiUnavailable("Private AI answer unavailable")
        return response.json()
    except (httpx.HTTPError, ValueError):
        raise PrivateAiUnavailable("Private AI answer unavailable") from None


def card_payload(account_id: uuid.UUID, tg_id: int, access: dict, data: dict) -> dict:
    """The envelope of every call about a card with its own buttons."""
    return {
        "issued_at": int(time.time()),
        "account_id": str(account_id),
        "telegram_user_id": tg_id,
        "private_chat_id": tg_id,
        "access": access,
        **data,
    }


def send_card(tg_id: int, text: str, markup: dict | None = None) -> int | None:
    """Send once, now, and return Telegram's id of the message, which binds its buttons.
    None if the outcome is not certain; the caller must not try again."""
    sent: dict[str, int] = {}

    def capture(response: httpx.Response) -> None:
        response.read()
        try:
            message = response.json()["result"]
            chat, message_id = message["chat"], message["message_id"]
            if (chat["type"], chat["id"]) == ("private", tg_id) and type(message_id) is int:
                sent["id"] = message_id
        except (ValueError, KeyError, TypeError):
            pass

    message = TelegramMessage(kind="REPLY", chat_id=tg_id, text=text, reply_markup=markup)
    with httpx.Client(
        timeout=8.0,
        follow_redirects=False,
        trust_env=False,
        event_hooks={"response": [capture]},
    ) as client:
        outcome, _, _ = telegram._send(client, message)
    message_id = sent.get("id", 0)
    return message_id if outcome == "sent" and message_id > 0 else None


def _post(config: ChannelConfig, operation: str, binding: PrivateBinding, access: dict, data: dict):
    value = post_signed(
        f"telegram/{operation}",
        {
            "channel": "telegram_private",
            "operation": operation,
            "account_id": str(binding.account_id),
            "chat_type": binding.chat_type,
            "telegram_user_id": binding.telegram_user_id,
            "chat_id": binding.chat_id,
            "update_id": binding.update_id,
            "issued_at": int(time.time()),
            "locale": binding.locale,
            "access": access,
            **data,
        },
        secret=config.secret,
        domain=_DOMAIN,
        header="X-OfficeFlow-Telegram-Signature",
        timeout=httpx.Timeout(120.0, connect=5.0),
        max_response=32_768,
    )
    if not isinstance(value, dict) or value.get("read_only") is not True:
        raise PrivateAiUnavailable("Private AI answer unavailable")
    return value


def prepare_private(binding: PrivateBinding, question: str) -> NativeReceipt:
    """Freshly authorize the private question; never return generated text."""
    config = _config()
    binding.validate()
    if not isinstance(question, str) or not 0 < len(question.strip()) <= 1800:
        raise PrivateAiUnavailable("Private AI question is invalid")
    access, fingerprint = _resolve(binding)
    result = _post(config, "read", binding, access, {"question": question.strip()})
    if result.get("status") not in {"answered", "abstained"} or "text" in result:
        raise PrivateAiUnavailable("Private AI answer unavailable")
    try:
        receipt = uuid.UUID(result["receipt"])
    except (KeyError, ValueError, TypeError, AttributeError):
        raise PrivateAiUnavailable("Private AI answer unavailable") from None
    return NativeReceipt(binding, fingerprint, receipt)


def consume_private(receipt: NativeReceipt) -> NativeDelivery:
    """Release an answer once, only immediately before sending from the job worker."""
    config = _config()
    access, current = _resolve(receipt.binding)
    if current != receipt.access:
        raise PrivateAiUnavailable("Private AI answer unavailable")
    result = _post(config, "deliver", receipt.binding, access, {"receipt": str(receipt.receipt)})
    text = result.get("text")
    if not isinstance(text, str) or not 0 < len(text) <= 3600:
        raise PrivateAiUnavailable("Private AI answer unavailable")
    # Permissions/link may have changed during the internal HTTP call itself.
    _, immediately_current = _resolve(receipt.binding)
    if immediately_current != receipt.access:
        raise PrivateAiUnavailable("Private AI answer unavailable")
    return NativeDelivery(receipt.binding, current, text)


def still_authorized(delivery: NativeDelivery) -> bool:
    """Use immediately before the single send; NEVER store the delivery for retry."""
    try:
        _, current = _resolve(delivery.binding)
        return current == delivery.access
    except PrivateAiUnavailable:
        return False
