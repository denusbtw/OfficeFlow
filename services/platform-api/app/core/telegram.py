"""Telegram bot, account linking, Mini App authentication, notification delivery
(ADR-0015).

Trust model:
- Bot updates are trusted only with the webhook secret header Telegram echoes
  (setWebhook secret_token); `from.id` in a verified update is Telegram's word.
- Mini App requests are trusted only through `initData` signed with the bot
  token (HMAC-SHA256, "WebAppData" key), fresh and used once. initDataUnsafe and
  any client-supplied Telegram id are never used.
- A Telegram id maps to at most one OfficeFlow user, and only after the user
  confirmed the link in an already authenticated web session. Usernames are
  display data, never identifiers.
- Group chats receive only messages a module explicitly renders as group-safe;
  membership of a group grants nothing.
"""

import hashlib
import hmac
import json
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl

import httpx
from sqlalchemy import delete, exists, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.core import audit, mailer, outbox
from app.core import telegram_group_announcements as announcements
from app.core import telegram_profile_grants as profiles
from app.core.config import get_settings
from app.core.errors import Conflict, InvalidState
from app.core.l10n import T, resolve
from app.core.models import Membership, User
from app.core.telegram_models import (
    TelegramAccount,
    TelegramAuthReplay,
    TelegramDestination,
    TelegramLinkCode,
    TelegramMessage,
    TelegramUpdate,
    digest,
)
from app.core.tenancy import current_tenant

log = logging.getLogger(__name__)
# Telegram Bot API credentials are part of the URL; never emit HTTP request URLs.
logging.getLogger("httpx").setLevel(logging.WARNING)

DM_CONSUMER = "telegram.direct"
MAX_ATTEMPTS = 8


# ------------------------------------------------------------------ helpers


def enabled() -> bool:
    return get_settings().telegram_mode != "off"


def bot_token() -> str:
    t = get_settings().telegram_bot_token
    if t is None:
        raise RuntimeError("telegram bot token is not configured")
    return t.get_secret_value()


def verify_webhook_secret(header: str | None) -> bool:
    secret = get_settings().telegram_webhook_secret
    return (
        secret is not None
        and header is not None
        and hmac.compare_digest(header.encode(), secret.get_secret_value().encode())
    )


def mini_app_markup(locale: str | None = None) -> dict | None:
    url = get_settings().telegram_mini_app_url
    if not url:
        return None
    label = T("Open OfficeFlow", "Відкрити OfficeFlow").render(locale)
    return {"inline_keyboard": [[{"text": label, "web_app": {"url": url}}]]}


def queue(
    db: Session,
    *,
    chat_id: int,
    text: str,
    kind: str,
    organization_id=None,
    user_id=None,
    destination_id=None,
    reply_markup=None,
    source_delivery_id=None,
) -> None:
    binding_id, epoch = None, None
    if kind in ("REPLY", "DIRECT"):
        binding_id, epoch, reject = profiles.prepare_ticket(db, chat_id, user_id, organization_id)
        if reject:
            return
    stmt = insert(TelegramMessage).values(
        id=uuid.uuid4(),
        organization_id=organization_id,
        kind=kind,
        chat_id=chat_id,
        user_id=user_id,
        destination_id=destination_id,
        text=text[:4096],
        reply_markup=reply_markup,
        status="PENDING",
        attempts=0,
        next_attempt_at=datetime.now(UTC),
        source_delivery_id=source_delivery_id,
    )
    if source_delivery_id is not None:
        stmt = stmt.on_conflict_do_nothing(constraint="uq_telegram_messages_source")
    if binding_id is None:
        db.execute(stmt)
    else:
        message_id = db.execute(stmt.returning(TelegramMessage.id)).scalar()
        if message_id is not None:
            db.add(
                profiles.DeliveryEpoch(message_id=message_id, account_id=binding_id, epoch=epoch)
            )


def reply(
    db: Session, chat_id: int, text: T, locale: str | None, markup=None, user_id=None
) -> None:
    queue(
        db,
        chat_id=chat_id,
        kind="REPLY",
        organization_id=current_tenant(db),
        text=text.render(locale),
        reply_markup=markup,
        user_id=user_id,
    )


# ------------------------------------------------------------------ Mini App initData


class InitDataError(ValueError):
    pass


def validate_init_data(raw: str, now: datetime | None = None) -> dict:
    """Telegram Mini Apps: data-check-string = sorted "key=value" lines without
    `hash`; secret = HMAC_SHA256(key="WebAppData", msg=bot_token); valid when
    HMAC_SHA256(secret, data-check-string) == hash."""
    s = get_settings()
    if not raw or len(raw) > 8192:
        raise InitDataError("init data missing or too long")
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise InitDataError("not a query string") from None
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise InitDataError("duplicate keys")
    received = fields.pop("hash", None)
    if not received:
        raise InitDataError("hash missing")
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token().encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), received.encode()):
        raise InitDataError("signature mismatch")
    now = now or datetime.now(UTC)
    try:
        auth_date = datetime.fromtimestamp(int(fields["auth_date"]), UTC)
        user = json.loads(fields["user"])
        tg_id = int(user["id"])
    except (KeyError, ValueError, TypeError, OverflowError):
        raise InitDataError("auth_date or user missing") from None
    if auth_date > now + timedelta(seconds=60):
        raise InitDataError("auth_date in the future")
    if now - auth_date > timedelta(seconds=s.telegram_init_data_max_age_seconds):
        raise InitDataError("init data expired")
    return {
        "telegram_user_id": tg_id,
        "auth_date": auth_date,
        "hash": received,
        "username": user.get("username"),
        "first_name": user.get("first_name"),
    }


def consume_init_data(db: Session, data: dict) -> bool:
    """False if this initData was already exchanged (replay)."""
    ttl = timedelta(seconds=get_settings().telegram_init_data_max_age_seconds + 120)
    row = db.execute(
        insert(TelegramAuthReplay)
        .values(digest=digest(data["hash"]), expires_at=data["auth_date"] + ttl)
        .on_conflict_do_nothing()
        .returning(TelegramAuthReplay.digest)
    ).scalar()
    return row is not None


# ------------------------------------------------------------------ link codes


def new_link_code(
    db: Session, user_id: uuid.UUID, purpose: str, organization_id: uuid.UUID | None = None
) -> tuple[str, datetime]:
    # Invalidate older open codes of the same kind: one live code per user/purpose.
    db.execute(
        delete(TelegramLinkCode).where(
            TelegramLinkCode.user_id == user_id,
            TelegramLinkCode.purpose == purpose,
            TelegramLinkCode.used_at.is_(None),
        )
    )
    code = secrets.token_urlsafe(24)  # 32 chars, within /start payload limit (64)
    expires = datetime.now(UTC) + timedelta(minutes=get_settings().telegram_link_code_ttl_minutes)
    db.add(
        TelegramLinkCode(
            code_hash=digest(code),
            purpose=purpose,
            user_id=user_id,
            organization_id=organization_id,
            expires_at=expires,
        )
    )
    db.flush()
    return code, expires


def open_code(db: Session, code: str, purpose: str) -> TelegramLinkCode | None:
    c = db.scalar(
        select(TelegramLinkCode)
        .where(TelegramLinkCode.code_hash == digest(code), TelegramLinkCode.purpose == purpose)
        .with_for_update()
    )
    if c is None or c.used_at is not None or c.expires_at <= datetime.now(UTC):
        return None
    return c


def pending_claim(db: Session, user_id: uuid.UUID) -> TelegramLinkCode | None:
    return db.scalar(
        select(TelegramLinkCode)
        .where(
            TelegramLinkCode.user_id == user_id,
            TelegramLinkCode.purpose == "USER",
            TelegramLinkCode.used_at.is_(None),
            TelegramLinkCode.claimed_at.is_not(None),
            TelegramLinkCode.expires_at > datetime.now(UTC),
        )
        .with_for_update()
    )


def confirm_link(db: Session, user: User, correlation_id: str | None) -> TelegramAccount:
    c = pending_claim(db, user.id)
    if c is None:
        raise InvalidState(
            "No Telegram account is waiting for confirmation", code="no_pending_link"
        )
    if db.scalar(select(profiles.ProfileGrant.id).where(profiles.ProfileGrant.user_id == user.id)):
        raise Conflict("Profile already linked", code="profile_linked")
    if db.scalar(select(TelegramAccount.id).where(TelegramAccount.user_id == user.id)):
        raise Conflict("Unlink the current Telegram account first", code="telegram_linked")
    if db.scalar(
        select(TelegramAccount.id).where(
            TelegramAccount.telegram_user_id == c.claimed_telegram_user_id
        )
    ):
        raise Conflict("This Telegram account is linked to another user", code="telegram_taken")
    acc = TelegramAccount(
        user_id=user.id,
        telegram_user_id=c.claimed_telegram_user_id,
        username=c.claimed_username,
        first_name=c.claimed_first_name,
    )
    db.add(acc)
    c.used_at = datetime.now(UTC)
    db.flush()
    audit.record(
        db,
        action="telegram.linked",
        entity_type="user",
        entity_id=user.id,
        organization_id=None,
        actor_user_id=user.id,
        correlation_id=correlation_id,
        data={"telegram_user_id": acc.telegram_user_id},
    )
    mailer.queue_telegram_linked(db, user)
    queue(
        db,
        chat_id=acc.telegram_user_id,
        kind="REPLY",
        user_id=user.id,
        text=T(
            "Linked to OfficeFlow account {name}. Send /unlink to disconnect.",
            "Під’єднано до облікового запису OfficeFlow: {name}. "
            "Щоб від’єднати, надішліть /unlink.",
            name=user.full_name,
        ).render(user.locale),
        reply_markup=mini_app_markup(user.locale),
    )
    return acc


def suppress_pending_for_user(db: Session, organization_id: uuid.UUID, user_id: uuid.UUID) -> int:
    """Suppress queued PENDING Telegram DMs for a deactivated member in an organization."""
    res = db.execute(
        update(TelegramMessage)
        .where(
            TelegramMessage.organization_id == organization_id,
            TelegramMessage.user_id == user_id,
            TelegramMessage.kind == "DIRECT",
            TelegramMessage.status == "PENDING",
        )
        .values(status="SUPPRESSED")
    )
    return int(getattr(res, "rowcount", 0) or 0)


def unlink(
    db: Session,
    user_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    correlation_id: str | None = None,
) -> bool:
    scope_org = current_tenant(db)

    row = db.execute(
        select(profiles.Scope.telegram_user_id)
        .join(profiles.ProfileGrant, profiles.ProfileGrant.account_id == profiles.Scope.account_id)
        .where(profiles.ProfileGrant.user_id == user_id)
    ).scalar()
    if row is None:
        row = db.scalar(
            select(TelegramAccount.telegram_user_id).where(TelegramAccount.user_id == user_id)
        )
    if row is None or not profiles.remove_grant(db, user_id):
        return False
    audit.record(
        db,
        action="telegram.unlinked",
        entity_type="user",
        entity_id=user_id,
        organization_id=scope_org,
        actor_user_id=actor_user_id,
        correlation_id=correlation_id,
        data={} if scope_org is not None else {"telegram_user_id": row},
    )
    return True


# ------------------------------------------------------------------ outbox consumers

# Registered by domain modules via ModuleSpec.default_group_events (D-004: no
# hardcoded module event names in Core).
_default_group_events: dict[str, frozenset[str]] = {}


def register_default_group_events(module_id: str, events: tuple[str, ...] | list[str]) -> None:
    if events:
        _default_group_events[module_id] = frozenset(events)
    else:
        _default_group_events.pop(module_id, None)


def unregister_default_group_events(module_id: str) -> None:
    _default_group_events.pop(module_id, None)


def default_group_events() -> frozenset[str]:
    out: set[str] = set()
    for evs in _default_group_events.values():
        out |= evs
    return frozenset(out)


def _has_linked_members(db: Session, org_id: uuid.UUID, _event_type: str) -> bool:
    if not enabled():
        return False
    return bool(
        db.scalar(
            select(
                exists().where(
                    TelegramAccount.user_id == Membership.user_id,
                    Membership.organization_id == org_id,
                    Membership.status == "ACTIVE",
                )
            )
        )
    )


def _has_destination(db: Session, org_id: uuid.UUID, event_type: str) -> bool:
    if not enabled():
        return False
    return bool(
        db.scalar(
            select(
                exists().where(
                    TelegramDestination.organization_id == org_id,
                    TelegramDestination.status == "ACTIVE",
                    TelegramDestination.event_types.contains([event_type]),
                )
            )
        )
    )


def _direct(db: Session, event: outbox.OutboxEvent, delivery: outbox.OutboxDelivery) -> None:
    """Same recipients as in-app notifications (the module builders decide who
    may see what), restricted to active members with a linked, unblocked account."""
    from app.core import notifications

    messages = notifications.build(db, event)
    if not messages:
        return
    rows = db.execute(
        select(TelegramAccount.user_id, TelegramAccount.telegram_user_id).where(
            TelegramAccount.user_id.in_({m.user_id for m in messages}),
            TelegramAccount.notifications_enabled.is_(True),
            TelegramAccount.blocked_at.is_(None),
            TelegramAccount.user_id == Membership.user_id,
            Membership.organization_id == event.organization_id,
            Membership.status == "ACTIVE",
        )
    ).all()
    chat_of = dict(rows)
    for m in messages:
        if m.user_id in chat_of:
            text = m.title + (f"\n{m.body}" if m.body else "")
            queue(
                db,
                chat_id=chat_of[m.user_id],
                kind="DIRECT",
                text=text,
                user_id=m.user_id,
                organization_id=event.organization_id,
                reply_markup=mini_app_markup(m.locale),
                source_delivery_id=delivery.id,
            )


def _group(db: Session, event: outbox.OutboxEvent, delivery: outbox.OutboxDelivery) -> None:
    announcement = announcements.render(db, event)
    if announcement is None:
        return
    for d in db.scalars(
        select(TelegramDestination).where(
            TelegramDestination.organization_id == event.organization_id,
            TelegramDestination.status == "ACTIVE",
            TelegramDestination.event_types.contains([event.event_type]),
        )
    ):
        queue(
            db,
            chat_id=d.chat_id,
            kind="GROUP",
            text=announcement.text,
            reply_markup=announcement.reply_markup,
            destination_id=d.id,
            organization_id=event.organization_id,
            source_delivery_id=delivery.id,
        )


def subscribe_direct(event_type: str) -> None:
    outbox.subscribe(DM_CONSUMER, event_type)


outbox.register_consumer(outbox.Consumer(DM_CONSUMER, _direct, accepts=_has_linked_members))
outbox.register_consumer(outbox.Consumer(announcements.CONSUMER, _group, accepts=_has_destination))


# ------------------------------------------------------------------ sender

# Test hook: an httpx.MockTransport standing in for api.telegram.org.
TRANSPORT: httpx.BaseTransport | None = None


_CALLBACK_FEEDBACK = {
    "profile_choice_expired": T(
        "Selection expired. Open /profiles again.",
        "Вибір застарів. Відкрийте /profiles знову.",
    ),
    "profile_unavailable": T(
        "Profile or organization unavailable.", "Профіль або організація недоступні."
    ),
    "profile_legacy_sessions": T(
        "Sign out your old OfficeFlow sessions, sign in again, then retry.",
        "Завершіть попередні сеанси OfficeFlow, увійдіть знову й повторіть.",
    ),
    "profile_switched": T("Profile selected.", "Профіль вибрано."),
    "ai_booking_cancelled": T("Your booking was cancelled.", "Ваше бронювання скасовано."),
    "ai_booking_kept": T("Your booking was kept.", "Ваше бронювання збережено."),
    "callback_expired": T(
        "Button expired. Use the refreshed menu or /help.",
        "Кнопка прострочена. Оновіть меню або /help.",
    ),
    "callback_replayed": T("Already handled. Use a new menu.", "Вже оброблено. Оберіть нове меню."),
    "executed": T("Attendance updated.", "Участь оновлено."),
    "cancelled": T("Cancelled. Attendance unchanged.", "Скасовано. Участь не змінено."),
    "stale": T("This proposal has expired or changed.", "Ця пропозиція застаріла."),
    "not_confirmed": T(
        "Nothing was changed. Try again in a moment.",
        "Нічого не змінено. Спробуйте ще раз за мить.",
    ),
    "callback_unavailable": T("Section unavailable.", "Розділ недоступний."),
    "ignored": T("Action unavailable. Open /help.", "Дія недоступна. Відкрийте /help."),
    "callback_navigation": T(
        "Opened. Check the new message.", "Відкрито. Перевірте нове повідомлення."
    ),
}


def reader_locale(db: Session, sender: Any) -> str:
    """The language the linked person chose in OfficeFlow, otherwise the one of their Telegram."""
    if not isinstance(sender, dict):
        return resolve(None)
    chosen = None
    if type(sender.get("id")) is int:
        chosen = db.scalar(
            select(User.locale)
            .join(TelegramAccount, TelegramAccount.user_id == User.id)
            .where(TelegramAccount.telegram_user_id == sender["id"])
        )
    return resolve(chosen, sender.get("language_code"))


def acknowledge_callback(callback: Any, outcome: str, locale: str) -> None:
    """Clear Telegram's callback loading state after the webhook transaction commits."""
    if not isinstance(callback, dict):
        return
    callback_id = callback.get("id")
    if not isinstance(callback_id, str) or not 1 <= len(callback_id) <= 128:
        return
    if get_settings().telegram_mode != "live" and TRANSPORT is None:
        return
    body = {"callback_query_id": callback_id}
    feedback = _CALLBACK_FEEDBACK.get(outcome)
    if feedback is not None:
        body["text"] = feedback.render(locale)
    try:
        with httpx.Client(timeout=2.0, transport=TRANSPORT, follow_redirects=False) as client:
            response = client.post(
                f"https://api.telegram.org/bot{bot_token()}/answerCallbackQuery",
                json=body,
            )
        if response.status_code != 200:
            log.warning("telegram callback acknowledgement HTTP %s", response.status_code)
    except httpx.HTTPError as exc:
        # Best effort. The exception text holds the request URL and with it the token.
        log.warning("telegram callback acknowledgement failed: %s", type(exc).__name__)


def _send(client: httpx.Client | None, m: TelegramMessage) -> tuple[str, str | None, float]:
    """-> (outcome: sent|retry|dead|blocked, error, retry_after seconds)."""
    if get_settings().telegram_mode == "mock":
        log.info("telegram mock send chat=%s kind=%s", m.chat_id, m.kind)
        return "sent", None, 0
    body: dict[str, Any] = {
        "chat_id": m.chat_id,
        "text": m.text,
        "link_preview_options": {"is_disabled": True},
    }
    if m.reply_markup:
        body["reply_markup"] = m.reply_markup
    if client is None:
        return "retry", "http client unavailable", 0
    try:
        # The token is part of the URL: never log the URL or the exception text.
        r = client.post(f"https://api.telegram.org/bot{bot_token()}/sendMessage", json=body)
    except httpx.HTTPError as e:
        return "retry", f"network error: {type(e).__name__}", 0
    try:
        payload = r.json()
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        payload = {}
    if r.status_code == 200 and payload.get("ok"):
        return "sent", None, 0
    desc = str(payload.get("description", ""))[:300]
    if r.status_code == 429:
        after = float((payload.get("parameters") or {}).get("retry_after", 5))
        return "retry", f"429 {desc}", after
    if r.status_code == 403:
        return "blocked", f"403 {desc}", 0
    if r.status_code in (400, 404):
        return "dead", f"{r.status_code} {desc}", 0  # bad chat / message: retry won't help
    return "retry", f"{r.status_code} {desc}", 0


def _refresh(db: Session, m: TelegramMessage) -> bool:
    """Whether a due message may still be sent. A group announcement gets its current text."""
    if m.kind != "GROUP":
        return profiles.deliverable(db, m)
    announcement = announcements.current_message(db, m)
    if announcement is None:
        return False
    m.text, m.reply_markup = announcement.text, announcement.reply_markup
    return True


def _attempt(db: Session, client: httpx.Client | None, m: TelegramMessage, now: datetime) -> str:
    """Send one claimed message and record the result: sent, retried, dead or suppressed."""
    error: str | None
    try:
        with db.begin_nested():
            allowed = _refresh(db, m)
    except Exception as exc:  # noqa: BLE001 - a message that cannot be rendered must not block the queue
        log.exception("telegram message %s could not be prepared", m.id)
        outcome, error, after = "retry", type(exc).__name__, 0.0
    else:
        if not allowed:
            m.status = "SUPPRESSED"
            return "suppressed"
        outcome, error, after = _send(client, m)
    m.attempts += 1
    m.last_error = error
    if outcome == "sent":
        m.status, m.sent_at = "SENT", now
        return "sent"
    if outcome == "retry" and m.attempts < MAX_ATTEMPTS:
        m.next_attempt_at = now + max(outbox.backoff(m.attempts), timedelta(seconds=after))
        return "retried"
    m.status = "DEAD"
    if outcome == "blocked":
        _mark_blocked(db, m, now)
    return "dead"


def send_due(
    session_factory: sessionmaker, *, limit: int = 20, now: datetime | None = None
) -> dict[str, int]:
    stats = {"sent": 0, "retried": 0, "dead": 0}
    if not enabled():
        return stats
    client = (
        httpx.Client(timeout=10.0, transport=TRANSPORT, follow_redirects=False)
        if get_settings().telegram_mode == "live"
        else None
    )
    try:
        for _ in range(limit):
            with session_factory() as db:
                current = now or datetime.now(UTC)
                m = db.scalar(
                    select(TelegramMessage)
                    .where(
                        TelegramMessage.status == "PENDING",
                        TelegramMessage.next_attempt_at <= current,
                    )
                    .order_by(TelegramMessage.next_attempt_at)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
                if m is None:
                    break
                result = _attempt(db, client, m, current)
                db.commit()
                if result in stats:
                    stats[result] += 1
    finally:
        if client is not None:
            client.close()
    return stats


def _mark_blocked(db: Session, m: TelegramMessage, now: datetime) -> None:
    if m.kind == "GROUP" and m.destination_id:
        d = db.get(TelegramDestination, m.destination_id)
        if d is not None and d.status == "ACTIVE":
            d.status, d.revoked_at = "REVOKED", now  # bot was removed from the chat
    else:
        acc = db.scalar(
            select(TelegramAccount).where(TelegramAccount.telegram_user_id == m.chat_id)
        )
        if acc is not None:
            acc.blocked_at = now


def set_webhook(url: str) -> dict:
    """Operator helper (scripts/telegram_set_webhook.py): register the webhook
    with the secret token and only the update types the bot handles."""
    s = get_settings()
    if s.telegram_webhook_secret is None:
        raise RuntimeError("telegram webhook secret is not configured")
    with httpx.Client(timeout=10.0, transport=TRANSPORT) as c:
        r = c.post(
            f"https://api.telegram.org/bot{bot_token()}/setWebhook",
            json={
                "url": url,
                "secret_token": s.telegram_webhook_secret.get_secret_value(),
                "allowed_updates": ["message", "my_chat_member", "callback_query"],
                "drop_pending_updates": False,
            },
        )
        return r.json()


def _rc(res: Any) -> int:
    return int(getattr(res, "rowcount", 0) or 0)


def cleanup(db: Session, now: datetime) -> dict:
    s = get_settings()
    n = s.job_batch_size
    replays = _rc(
        db.execute(
            delete(TelegramAuthReplay).where(
                TelegramAuthReplay.digest.in_(
                    select(TelegramAuthReplay.digest)
                    .where(TelegramAuthReplay.expires_at < now)
                    .limit(n)
                    .scalar_subquery()
                )
            )
        )
    )
    codes = _rc(
        db.execute(
            delete(TelegramLinkCode).where(
                TelegramLinkCode.code_hash.in_(
                    select(TelegramLinkCode.code_hash)
                    .where(TelegramLinkCode.expires_at < now - timedelta(days=1))
                    .limit(n)
                    .scalar_subquery()
                )
            )
        )
    )
    updates = _rc(
        db.execute(
            delete(TelegramUpdate).where(
                TelegramUpdate.update_id.in_(
                    select(TelegramUpdate.update_id)
                    .where(TelegramUpdate.received_at < now - timedelta(days=2))
                    .limit(n)
                    .scalar_subquery()
                )
            )
        )
    )
    msgs = _rc(
        db.execute(
            delete(TelegramMessage).where(
                TelegramMessage.id.in_(
                    select(TelegramMessage.id)
                    .where(
                        TelegramMessage.status != "PENDING",
                        TelegramMessage.created_at < now - timedelta(days=s.outbox_retention_days),
                    )
                    .limit(n)
                    .scalar_subquery()
                )
            )
        )
    )
    return {
        "telegram_replays": replays,
        "telegram_link_codes": codes,
        "telegram_updates": updates,
        "telegram_messages": msgs,
        "telegram_profile_codes": profiles.cleanup(db, now, n),
    }
