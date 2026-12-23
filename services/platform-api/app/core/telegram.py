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
import re
import secrets
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    delete,
    exists,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.core import audit, mailer, outbox
from app.core.config import get_settings
from app.core.db import Base, created_at_col, uuid_pk
from app.core.l10n import T, resolve
from app.core.models import Membership, Organization, User
from app.core.tenancy import current_tenant

log = logging.getLogger(__name__)
# Telegram Bot API credentials are part of the URL; never emit HTTP request URLs.
logging.getLogger("httpx").setLevel(logging.WARNING)

DM_CONSUMER = "telegram.direct"
GROUP_CONSUMER = "telegram.group"
MAX_ATTEMPTS = 8


# ------------------------------------------------------------------ models


class TelegramAccount(Base):
    __tablename__ = "telegram_accounts"
    __table_args__ = {"schema": "identity"}

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String(64))  # display only
    first_name: Mapped[str | None] = mapped_column(String(200))
    notifications_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    blocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    linked_at: Mapped[datetime] = created_at_col()


class TelegramLinkCode(Base):
    """One-time codes. USER: /start <code> in a private chat claims it, the web
    session confirms. GROUP: /connect <code> in a group binds that chat to the org."""

    __tablename__ = "telegram_link_codes"
    __table_args__ = (
        CheckConstraint("purpose IN ('USER','GROUP')", name="purpose"),
        CheckConstraint("purpose = 'USER' OR organization_id IS NOT NULL", name="group_org"),
        Index("ix_telegram_link_codes_user", "user_id"),
        {"schema": "identity"},
    )

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(10), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id", ondelete="CASCADE"), nullable=False
    )
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("core.organizations.id", ondelete="CASCADE")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    claimed_telegram_user_id: Mapped[int | None] = mapped_column(BigInteger)
    claimed_username: Mapped[str | None] = mapped_column(String(64))
    claimed_first_name: Mapped[str | None] = mapped_column(String(200))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()


class TelegramAuthReplay(Base):
    """initData already exchanged for a session (replay protection)."""

    __tablename__ = "telegram_auth_replays"
    __table_args__ = {"schema": "identity"}

    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TelegramUpdate(Base):
    """Processed update ids: Telegram redelivers until it gets a 2xx."""

    __tablename__ = "telegram_updates"
    __table_args__ = {"schema": "integration"}

    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    received_at: Mapped[datetime] = created_at_col()


class TelegramDestination(Base):
    __tablename__ = "telegram_destinations"
    __table_args__ = (
        CheckConstraint("status IN ('ACTIVE','REVOKED')", name="status"),
        Index(
            "uq_telegram_destinations_active_chat",
            "chat_id",
            unique=True,
            postgresql_where="status = 'ACTIVE'",
        ),
        Index("ix_telegram_destinations_org", "organization_id"),
        {"schema": "integration"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id", ondelete="CASCADE"), nullable=False
    )
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    chat_type: Mapped[str] = mapped_column(String(20), nullable=False)
    event_types: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()


class TelegramMessage(Base):
    __tablename__ = "telegram_messages"
    __table_args__ = (
        CheckConstraint("kind IN ('DIRECT','GROUP','REPLY')", name="kind"),
        CheckConstraint("status IN ('PENDING','SENT','DEAD','SUPPRESSED')", name="status"),
        UniqueConstraint("source_delivery_id", "chat_id", name="uq_telegram_messages_source"),
        Index("ix_telegram_messages_due", "next_attempt_at", postgresql_where="status = 'PENDING'"),
        {"schema": "integration"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("core.organizations.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("identity.users.id", ondelete="CASCADE")
    )
    destination_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("integration.telegram_destinations.id", ondelete="CASCADE")
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    reply_markup: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)
    source_delivery_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("integration.outbox_deliveries.id", ondelete="SET NULL")
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()


# ------------------------------------------------------------------ helpers


def enabled() -> bool:
    return get_settings().telegram_mode != "off"


def _digest(v: str) -> str:
    return hashlib.sha256(v.encode()).hexdigest()


def _bot_token() -> str:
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
    from app.core import telegram_profile_grants as profiles

    binding_id, epoch = None, None
    if profiles.enabled() and kind in ("REPLY", "DIRECT"):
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
    secret = hmac.new(b"WebAppData", _bot_token().encode(), hashlib.sha256).digest()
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
        .values(digest=_digest(data["hash"]), expires_at=data["auth_date"] + ttl)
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
            code_hash=_digest(code),
            purpose=purpose,
            user_id=user_id,
            organization_id=organization_id,
            expires_at=expires,
        )
    )
    db.flush()
    return code, expires


def _open_code(db: Session, code: str, purpose: str) -> TelegramLinkCode | None:
    c = db.scalar(
        select(TelegramLinkCode)
        .where(TelegramLinkCode.code_hash == _digest(code), TelegramLinkCode.purpose == purpose)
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
    from app.core.errors import Conflict, InvalidState

    c = pending_claim(db, user.id)
    if c is None:
        raise InvalidState(
            "No Telegram account is waiting for confirmation", code="no_pending_link"
        )
    from app.core import telegram_profile_grants as profiles

    if profiles.enabled() and db.scalar(
        select(profiles.ProfileGrant.id).where(profiles.ProfileGrant.user_id == user.id)
    ):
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
    from sqlalchemy import update as sa_update

    res = db.execute(
        sa_update(TelegramMessage)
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
    from app.core import telegram_profile_grants as profiles
    from app.core.tenancy import current_tenant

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


# ------------------------------------------------------------------ bot updates

_COMMAND = re.compile(r"^/([a-z_]+)(?:@(\w+))?(?:\s+(\S+))?\s*$", re.IGNORECASE)
_PRIVATE_COMMAND = re.compile(r"^/([a-z_]+)(?:@(\w+))?(?:[ \t]+([^\r\n]{1,1500}))?$", re.IGNORECASE)


def _reply(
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


def _navigation_markup(locale: str | None, section: str | None = None) -> dict | None:
    url = get_settings().telegram_mini_app_url
    if not url:
        return None
    parts = urlsplit(url)
    rows = []
    keys = (section,) if section is not None else tuple(_PRIVATE_SECTIONS)
    for key in keys:
        if key not in _PRIVATE_SECTIONS:
            continue
        params = [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if k not in {"startapp", "tgWebAppStartParam"}
        ]
        params.append(("startapp", key))
        target = urlunsplit(parts._replace(query=urlencode(params)))
        rows.append([{"text": _PRIVATE_SECTIONS[key].render(locale), "web_app": {"url": target}}])
    return {"inline_keyboard": rows} if rows else None


MENU_TTL_SECONDS = 600


def _menu_now() -> int:
    return int(datetime.now(UTC).timestamp())


def _account_sections(db: Session, acc: TelegramAccount) -> set[str]:
    from app.core import modules

    org_ids = db.scalars(
        select(Membership.organization_id)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(
            Membership.user_id == acc.user_id,
            Membership.status == "ACTIVE",
            Membership.kind == "MEMBER",
            Organization.status == "ACTIVE",
        )
    ).all()
    from app.core import telegram_profile_grants as profiles

    scope = db.get(profiles.Scope, acc.id) if profiles.enabled() else None
    if scope is not None and (scope.epoch or scope.organization_id is not None):
        org_ids = [org_id for org_id in org_ids if org_id == scope.organization_id]
    if not org_ids:
        return {"profile"}
    sections = {"profile", "activity", "ai"}
    for section, module in {
        "events": "events",
        "bookings": "booking",
        "food": "food",
        "finance": "finance",
    }.items():
        if any(modules.is_enabled(db, org_id, module) for org_id in org_ids):
            sections.add(section)
    # The private native queue handles Finance, not event approvals. Its own adapter
    # checks the selected membership and any current delegated authority.
    if "finance" in sections and len(org_ids) == 1 and _finance_approvals_visible is not None:
        if _finance_approvals_visible(db, acc):
            sections.add("approvals")
    return sections


def _menu_signature(acc: TelegramAccount, section: str, expires: int, nonce: str) -> str:
    payload = (
        f"officeflow:telegram-menu:v1:{acc.id}:{acc.telegram_user_id}:{section}:{expires}:{nonce}"
    )
    return hmac.new(_bot_token().encode(), payload.encode(), hashlib.sha256).hexdigest()[:24]


def _persistent_menu_signature(acc: TelegramAccount, section: str) -> str:
    # Navigation is read-only and never a session or business authorization.
    payload = f"officeflow:telegram-navigation:v2:{acc.id}:{acc.telegram_user_id}:{section}"
    return hmac.new(_bot_token().encode(), payload.encode(), hashlib.sha256).hexdigest()[:24]


def _callback_menu_markup(db: Session, acc: TelegramAccount, locale: str | None) -> dict | None:
    sections = _account_sections(db, acc)
    rows = []
    for section, label in _PRIVATE_SECTIONS.items():
        if section not in sections:
            continue
        signature = _persistent_menu_signature(acc, section)
        rows.append([{"text": label.render(locale), "callback_data": f"p:{section}:{signature}"}])
    return {"inline_keyboard": rows} if rows else mini_app_markup(locale)


def _refresh_menu(db: Session, acc: TelegramAccount, locale: str | None, text: T) -> None:
    _reply(
        db,
        acc.telegram_user_id,
        text,
        locale,
        _callback_menu_markup(db, acc, locale),
        user_id=acc.user_id,
    )


def _back_markup(acc: TelegramAccount, locale: str | None) -> dict:
    buttons = []
    for section, label in (("back", T("Back", "Назад")), ("main", T("Main menu", "Головне меню"))):
        sig = _persistent_menu_signature(acc, section)
        buttons.append({"text": label.render(locale), "callback_data": f"p:{section}:{sig}"})
    return {"inline_keyboard": [buttons]}


def _menu_callback(db: Session, callback: Any) -> str:
    if not isinstance(callback, dict):
        return "ignored"
    sender, message = callback.get("from"), callback.get("message")
    if not isinstance(sender, dict) or not isinstance(message, dict):
        return "ignored"
    chat = message.get("chat")
    if not isinstance(chat, dict) or chat.get("type") != "private":
        return "ignored"
    tg_id, data = sender.get("id"), callback.get("data")
    if not isinstance(tg_id, int) or chat.get("id") != tg_id:
        return "ignored"
    if not isinstance(data, str) or len(data.encode()) > 64:
        return "ignored"
    fields = data.split(":")
    legacy = len(fields) == 5 and fields[0] == "m"
    persistent = len(fields) == 3 and fields[0] == "p"
    if not legacy and not persistent:
        return "ignored"
    section, signature = fields[1], fields[-1]
    if section not in (*_PRIVATE_SECTIONS, "back", "main") or not re.fullmatch(
        r"[0-9a-f]{24}", signature
    ):
        return "ignored"
    acc = db.scalar(select(TelegramAccount).where(TelegramAccount.telegram_user_id == tg_id))
    owner = db.get(User, acc.user_id) if acc is not None else None
    if acc is None or acc.blocked_at is not None or owner is None or owner.status != "ACTIVE":
        return "ignored"
    locale = resolve(owner.locale, sender.get("language_code"))
    if legacy:
        _, _, expiry, nonce, _ = fields
        if not re.fullmatch(r"[0-9]{1,10}", expiry) or not re.fullmatch(r"[0-9a-f]{12}", nonce):
            return "ignored"
        expires = int(expiry)
        if not hmac.compare_digest(signature, _menu_signature(acc, section, expires, nonce)):
            return "ignored"
        now = _menu_now()
        if not now <= expires <= now + MENU_TTL_SECONDS:
            _refresh_menu(
                db,
                acc,
                locale,
                T(
                    "This button expired. Choose a fresh menu item.",
                    "Термін дії кнопки минув. Оберіть пункт оновленого меню.",
                ),
            )
            return "callback_expired"
    elif not hmac.compare_digest(signature, _persistent_menu_signature(acc, section)):
        return "ignored"
    if section not in ("back", "main") and section not in _account_sections(db, acc):
        _refresh_menu(
            db,
            acc,
            locale,
            T(
                "That section is no longer available. Choose another.",
                "Цей розділ більше недоступний. Оберіть інший.",
            ),
        )
        return "callback_unavailable"
    # Legacy menu buttons retain their existing one-use rule. Persistent
    # read-only navigation re-checks access on each new Telegram update.
    if legacy:
        claimed = db.execute(
            insert(TelegramAuthReplay)
            .values(
                digest=_digest("telegram-menu:" + data),
                expires_at=datetime.fromtimestamp(expires, UTC),
            )
            .on_conflict_do_nothing()
            .returning(TelegramAuthReplay.digest)
        ).scalar()
        if claimed is None:
            _refresh_menu(
                db,
                acc,
                locale,
                T(
                    "Already opened. Choose a fresh menu item.",
                    "Це меню вже використано. Оберіть новий пункт.",
                ),
            )
            return "callback_replayed"
    if section in ("back", "main"):
        _refresh_menu(db, acc, locale, T("Main menu", "Головне меню"))
        return "callback_navigation"
    native = {
        "profile": "profile",
        "events": "events_chat",
        "bookings": "bookings_chat",
        "food": "food_chat",
        "finance": "finance_chat",
        "approvals": "approvals_chat",
    }.get(section)
    handler = _native_commands.get(native) if native is not None else None
    if handler is not None and native is not None:
        handler(db, acc, owner, locale, native, None)
    else:
        _private(db, tg_id, sender, section, None)
    _reply(
        db,
        tg_id,
        T("Navigation", "Навігація"),
        locale,
        _back_markup(acc, locale),
        user_id=acc.user_id,
    )
    return "callback_navigation"


# Domain adapters register at the application composition boundary.
# Core owns the transport and verification, not domain service imports.
NativeCommand = Callable[[Session, TelegramAccount, User, str | None, str, str | None], str]
NativeCallback = Callable[[Session, dict[str, Any]], str]
_finance_approvals_visible: Callable[[Session, TelegramAccount], bool] | None = None
_native_commands: dict[str, NativeCommand] = {}
_native_callbacks: dict[str, NativeCallback] = {}
NativeVerifiedCallback = Callable[[Session, dict[str, Any], int], str]
_native_verified_callbacks: dict[str, NativeVerifiedCallback] = {}


def _rsvp_disabled() -> bool:
    return False


_ai_rsvp_available: Callable[[], bool] = _rsvp_disabled


_ai_cancel_available: Callable[[], bool] = _rsvp_disabled


def register_ai_booking_cancel(
    handler: NativeVerifiedCallback, configured: Callable[[], bool]
) -> None:
    global _ai_cancel_available
    _native_verified_callbacks["acb"] = handler
    _ai_cancel_available = configured


def register_finance_approvals_visibility(rule: Callable[[Session, TelegramAccount], bool]) -> None:
    global _finance_approvals_visible
    _finance_approvals_visible = rule


def register_native_command(command: str, handler: NativeCommand) -> None:
    _native_commands[command] = handler


def register_native_callback(prefix: str, handler: NativeCallback) -> None:
    _native_callbacks[prefix] = handler


def register_ai_rsvp(handler: NativeVerifiedCallback, configured: Callable[[], bool]) -> None:
    global _ai_rsvp_available
    _native_verified_callbacks["ar"] = handler
    _ai_rsvp_available = configured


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
        callback = update["callback_query"]
        if isinstance(callback, dict) and isinstance(callback.get("data"), str):
            if callback["data"].startswith("pf:"):
                from app.core import telegram_profile_grants as profiles

                return profiles.choose(db, callback)

            prefix = callback["data"].partition(":")[0]
            verified_handler = _native_verified_callbacks.get(prefix)
            if verified_handler is not None:
                return verified_handler(db, callback, uid)
            handler = _native_callbacks.get(prefix)
            if handler is not None:
                result = handler(db, callback)
                if result in ("callback_expired", "callback_replayed"):
                    sender, message = callback.get("from"), callback.get("message")
                    if isinstance(sender, dict) and isinstance(message, dict):
                        chat = message.get("chat")
                        tg_id = sender.get("id")
                        if (
                            isinstance(chat, dict)
                            and chat.get("type") == "private"
                            and isinstance(tg_id, int)
                            and chat.get("id") == tg_id
                        ):
                            account = db.scalar(
                                select(TelegramAccount).where(
                                    TelegramAccount.telegram_user_id == tg_id
                                )
                            )
                            owner = db.get(User, account.user_id) if account else None
                            if (
                                account
                                and account.blocked_at is None
                                and owner
                                and owner.status == "ACTIVE"
                            ):
                                locale = resolve(owner.locale, sender.get("language_code"))
                                _refresh_menu(
                                    db,
                                    account,
                                    locale,
                                    T("Choose a fresh menu item.", "Оберіть новий пункт меню."),
                                )
                return result
        return _menu_callback(db, callback)
    if "my_chat_member" in update:
        return _on_membership(db, update["my_chat_member"])
    msg = update.get("message")
    if not isinstance(msg, dict) or not isinstance(msg.get("text"), str):
        return "ignored"
    chat, sender = msg.get("chat") or {}, msg.get("from") or {}
    if not isinstance(chat.get("id"), int) or not isinstance(sender.get("id"), int):
        return "ignored"
    raw = msg["text"].strip()
    # Private business commands accept structured multi-word values.
    # Group /connect stays on the original single-token parser.
    if len(raw) > 1600:
        return "ignored"
    parser = _PRIVATE_COMMAND if chat.get("type") == "private" else _COMMAND
    m = parser.fullmatch(raw)
    if m is None:
        if chat.get("type") == "private" and raw and not raw.startswith("/"):
            from app.core import telegram_ai_jobs

            if telegram_ai_jobs.enabled():
                return _enqueue_ai_question(db, uid, chat, sender, raw)
        return "ignored"
    command, bot, arg = m.group(1).lower(), m.group(2), m.group(3)
    username = get_settings().telegram_bot_username or ""
    if bot and bot.lower() != username.lower():
        return "ignored"  # addressed to another bot in a group
    if chat.get("type") == "private":
        if command == "ask" and arg:
            return _enqueue_ai_question(db, uid, chat, sender, arg)
        if command == "ai_cancel_booking":
            if not _ai_cancel_available() or not arg:
                feedback = (
                    T(
                        "AI booking cancellation is unavailable.",
                        "Скасування бронювань через AI зараз недоступне.",
                    )
                    if not _ai_cancel_available()
                    else T(
                        "Use /ai_cancel_booking followed by a resource name and time.",
                        "Після /ai_cancel_booking вкажіть назву ресурсу та час бронювання.",
                    )
                )
                _reply(db, chat["id"], feedback, sender.get("language_code"))
                return (
                    "private_ai_unavailable" if not _ai_cancel_available() else "private_ai_invalid"
                )
            return _enqueue_ai_question(db, uid, chat, sender, "/ai_cancel_booking " + arg)
        if command == "ai_rsvp" and arg:
            if _ai_rsvp_available():
                return _enqueue_ai_question(db, uid, chat, sender, "/ai_rsvp " + arg)
            _reply(
                db,
                chat["id"],
                T("AI RSVP is unavailable.", "AI RSVP недоступний."),
                sender.get("language_code"),
            )
            return "private_ai_unavailable"
        return _private(db, chat["id"], sender, command, arg)
    if chat.get("type") in ("group", "supergroup") and command == "connect" and arg:
        return _connect_group(db, chat, sender, arg)
    return "ignored"  # nothing else is answered in groups: no data leaks there


def _enqueue_ai_question(
    db: Session, update_id: int, chat: dict, sender: dict, question: str
) -> str:
    from app.core import telegram_ai_jobs

    result = telegram_ai_jobs.enqueue_private_question(
        db, update_id=update_id, chat=chat, sender=sender, question=question
    )
    if result == "ignored" or chat.get("type") != "private" or chat.get("id") != sender.get("id"):
        return result
    locale = resolve(None, sender.get("language_code"))
    feedback = {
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
        "private_ai_disabled": T(
            "Native AI is unavailable. Use OfficeFlow.",
            "AI у Telegram недоступний. Відкрийте OfficeFlow.",
        ),
        "private_ai_unavailable": T(
            "AI access is unavailable for this account.", "AI недоступний для цього акаунта."
        ),
    }.get(result)
    if feedback is not None:
        _reply(db, chat["id"], feedback, locale)
    return result


def _private(db: Session, chat_id: int, sender: dict, command: str, arg: str | None) -> str:
    tg_id = sender["id"]
    from app.core import telegram_profile_grants as profiles

    acc = profiles.lookup(db, tg_id)
    owner = db.get(User, acc.user_id) if acc is not None else None
    # Before an account is linked, the language of the Telegram app is all we know.
    locale = resolve(owner.locale if owner else None, sender.get("language_code"))
    from app.core import telegram_group_announcements

    if command == "profiles" and not arg and profiles.switching_enabled() and chat_id == tg_id:
        if profiles.member_choices(db, tg_id):
            return profiles.show_choices(db, tg_id, locale)
    if command == "start" and (
        arg in ("of_group_events", "of_group_food")
        or telegram_group_announcements.decode_entry(arg) is not None
    ):
        if chat_id != tg_id or acc is None or owner is None or owner.status != "ACTIVE":
            _reply(
                db,
                chat_id,
                T(
                    "Link your OfficeFlow account first.",
                    "Спочатку прив'яжіть обліковий запис OfficeFlow.",
                ),
                locale,
            )
            return "help_unlinked"
        if telegram_group_announcements.decode_entry(arg) is not None:
            target = "group_entry"
        else:
            target = "events_chat" if arg == "of_group_events" else "food_chat"
        handler = _native_commands.get(target)
        if handler is None:
            return "ignored"
        return handler(db, acc, owner, locale, target, arg if target == "group_entry" else None)
    if command == "start" and arg:
        if chat_id != tg_id:
            return "ignored"
        scope, _ = profiles.transport(db, tg_id)
        proof = db.get(profiles.Proof, _digest(arg)) if profiles.switching_enabled() else None
        additional = bool(
            scope and proof and not proof.used and proof.expires_at > datetime.now(UTC)
        )
        if (acc is not None or scope is not None) and not additional:
            _reply(
                db,
                chat_id,
                T(
                    "This Telegram account is already linked. Send /unlink first.",
                    "Цей обліковий запис Telegram уже під’єднано. Спершу надішліть /unlink.",
                ),
                locale,
            )
            return "already_linked"
        c = _open_code(db, arg, "USER")
        if c is None:
            _reply(
                db,
                chat_id,
                T(
                    "This link is invalid or expired. Create a new one in "
                    "OfficeFlow: Profile, Telegram.",
                    "Посилання недійсне або прострочене. Створіть нове в "
                    "OfficeFlow: Профіль, Telegram.",
                ),
                locale,
            )
            return "invalid_code"
        if c.claimed_at is not None and c.claimed_telegram_user_id != tg_id:
            # Somebody else already used this link: never let a later claim win.
            _reply(
                db,
                chat_id,
                T(
                    "This link was already used. Create a new one in OfficeFlow.",
                    "Цим посиланням уже скористалися. Створіть нове в OfficeFlow.",
                ),
                locale,
            )
            return "code_taken"
        if (
            additional
            and proof is not None
            and scope is not None
            and proof.claimed_account_id != scope.account_id
        ):
            profiles.claim(
                db, verified_private_sender=tg_id, chat_id=chat_id, chat_type="private", token=arg
            )
        c.claimed_telegram_user_id, c.claimed_at = tg_id, datetime.now(UTC)
        c.claimed_username = sender.get("username") or None
        c.claimed_first_name = sender.get("first_name") or None
        db.flush()
        _reply(
            db,
            chat_id,
            T(
                "Almost done: confirm the link in the OfficeFlow web app "
                "(Profile, Telegram). Nothing is shared until you confirm.",
                "Майже готово: підтвердьте під’єднання у вебзастосунку OfficeFlow "
                "(Профіль, Telegram). До підтвердження нічого не передається.",
            ),
            locale,
        )
        return "claimed"
    if command == "unlink":
        if acc is None:
            _reply(
                db,
                chat_id,
                T(
                    "This Telegram account is not linked.",
                    "Цей обліковий запис Telegram не під’єднано.",
                ),
                locale,
            )
            return "not_linked"
        unlink(db, acc.user_id, acc.user_id)
        _reply(
            db,
            chat_id,
            T(
                "Unlinked. You will not receive OfficeFlow messages here.",
                "Від’єднано. Повідомлення OfficeFlow сюди більше не надходитимуть.",
            ),
            locale,
        )
        return "unlinked"
    if command in ("notifications_on", "notifications_off") and acc is not None:
        acc.notifications_enabled = command == "notifications_on"
        _reply(
            db,
            chat_id,
            T("Notifications on.", "Сповіщення ввімкнено.")
            if acc.notifications_enabled
            else T("Notifications off.", "Сповіщення вимкнено."),
            locale,
        )
        return command
    if acc is None:
        _reply(
            db,
            chat_id,
            T(
                "To use OfficeFlow here, link your account: OfficeFlow web app, "
                "Profile, Telegram, then open the link it gives you.",
                "Щоб користуватися OfficeFlow тут, під’єднайте обліковий запис: вебзастосунок "
                "OfficeFlow, Профіль, Telegram, а потім відкрийте отримане посилання.",
            ),
            locale,
        )
        return "help_unlinked"
    if owner is None or owner.status != "ACTIVE":
        _reply(
            db,
            chat_id,
            T("OfficeFlow account is unavailable.", "Обліковий запис OfficeFlow недоступний."),
            locale,
        )
        return "account_inactive"
    if chat_id == tg_id:
        handler = _native_commands.get(command)
        if handler is not None:
            return handler(db, acc, owner, locale, command, arg)
    if command == "assistant":
        command = "ai"
    if command == "ai" and arg is None and chat_id == tg_id:
        from app.core import telegram_ai_jobs

        if telegram_ai_jobs.enabled():
            _reply(
                db,
                chat_id,
                T(
                    "Ask a question here. I can look up approved corporate knowledge.",
                    "Запитуйте тут. Можу знайти затверджені корпоративні знання.",
                ),
                locale,
                user_id=acc.user_id,
            )
            return "native_ai_ready"
    if command in _PRIVATE_SECTIONS and arg is None:
        markup = (
            _navigation_markup(locale, command) if command in _account_sections(db, acc) else None
        )
        _reply(
            db,
            chat_id,
            T(
                "Open this section in OfficeFlow. "
                "Your organization and permissions are checked there.",
                "Відкрийте розділ OfficeFlow. Організація та права перевіряються в застосунку.",
            )
            if markup
            else T("Mini App is unavailable.", "Mini App недоступний."),
            locale,
            markup,
            user_id=acc.user_id,
        )
        return "navigation"
    if command in ("organization", "organizations"):
        _reply(
            db,
            chat_id,
            T(
                "Open OfficeFlow and choose your organization at the top.",
                "Відкрийте OfficeFlow та виберіть організацію вгорі.",
            ),
            locale,
            mini_app_markup(locale),
            user_id=acc.user_id,
        )
        return "organization"
    _reply(
        db,
        chat_id,
        T(
            "OfficeFlow: /events_chat, /bookings_chat, /book_room, "
            "/food_chat, /finance_chat, /approvals_chat; "
            "or send /events, /bookings, /food, /finance, "
            "/approvals, /activity, /ai, /organization. Notifications: /notifications_on, "
            "/notifications_off. Unlink: /unlink.",
            "OfficeFlow: /events_chat, /bookings_chat, /book_room, "
            "/food_chat, /finance_chat, /approvals_chat. "
            "OfficeFlow: виберіть розділ або надішліть /events, /bookings, /food, /finance, "
            "/approvals, /activity, /ai, /organization. Сповіщення: /notifications_on, "
            "/notifications_off. Від'єднати: /unlink.",
        ),
        locale,
        _callback_menu_markup(db, acc, locale),
        user_id=acc.user_id,
    )
    return "help"


def _connect_group(db: Session, chat: dict, sender: dict, code: str) -> str:
    c = _open_code(db, code, "GROUP")
    if c is None:
        _reply(
            db,
            chat["id"],
            T(
                "This connection code is invalid or expired.",
                "Код під’єднання недійсний або прострочений.",
            ),
            sender.get("language_code"),
        )
        return "invalid_code"
    active = db.scalar(
        select(TelegramDestination).where(
            TelegramDestination.chat_id == chat["id"], TelegramDestination.status == "ACTIVE"
        )
    )
    if active is not None:
        _reply(
            db,
            chat["id"],
            T(
                "This chat is already connected to an organization.",
                "Цей чат уже під’єднано до організації.",
            ),
            sender.get("language_code"),
        )
        return "already_connected"
    org = db.get(Organization, c.organization_id)
    d = TelegramDestination(
        organization_id=c.organization_id,
        chat_id=chat["id"],
        title=(chat.get("title") or "")[:300],
        chat_type=chat["type"],
        event_types=list(default_group_events() & set(_group_renderers)),
        created_by_user_id=c.user_id,
    )
    db.add(d)
    c.used_at = datetime.now(UTC)
    db.flush()
    audit.record(
        db,
        action="telegram.destination_connected",
        entity_type="telegram_destination",
        entity_id=d.id,
        organization_id=c.organization_id,
        actor_user_id=c.user_id,
        data={"chat_id": chat["id"], "by_telegram_user_id": sender["id"]},
    )
    _reply(
        db,
        chat["id"],
        T(
            "Connected to {org}. This chat will receive public announcements only.",
            "Під’єднано до {org}. Сюди надходитимуть лише загальні оголошення.",
            org=org.name if org else "OfficeFlow",
        ),
        org.locale if org else None,
    )
    return "connected"


def _on_membership(db: Session, upd: dict) -> str:
    chat = upd.get("chat") or {}
    status = (upd.get("new_chat_member") or {}).get("status")
    if chat.get("type") == "private" and isinstance(chat.get("id"), int):
        from app.core import telegram_profile_grants as profiles

        st, _acc = profiles.transport(db, chat["id"])
        if st and status in ("kicked", "left", "member"):
            st.blocked_at = None if status == "member" else datetime.now(UTC)
    if status in ("left", "kicked"):
        if chat.get("type") == "private":
            acc = db.scalar(
                select(TelegramAccount).where(TelegramAccount.telegram_user_id == chat.get("id"))
            )
            if acc is not None:
                acc.blocked_at = datetime.now(UTC)  # user blocked the bot
            return "blocked"
        for d in db.scalars(
            select(TelegramDestination).where(
                TelegramDestination.chat_id == chat.get("id"),
                TelegramDestination.status == "ACTIVE",
            )
        ):
            d.status, d.revoked_at = "REVOKED", datetime.now(UTC)
        return "removed"
    if status == "member" and chat.get("type") == "private":
        acc = db.scalar(
            select(TelegramAccount).where(TelegramAccount.telegram_user_id == chat.get("id"))
        )
        if acc is not None:
            acc.blocked_at = None
        return "unblocked"
    return "ignored"


# ------------------------------------------------------------------ outbox consumers

# Group-safe renderers: event_type -> (db, outbox event) -> text or None. A module
# registers one only for content suitable for a whole chat (spec 20.4).
GroupRenderer = Callable[[Session, outbox.OutboxEvent], str | None]
_group_renderers: dict[str, GroupRenderer] = {}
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


def register_group_renderer(event_type: str, renderer: GroupRenderer) -> None:
    _group_renderers[event_type] = renderer
    outbox.subscribe(GROUP_CONSUMER, event_type)


def group_event_types() -> list[str]:
    return sorted(_group_renderers)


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
    from app.core import telegram_group_announcements

    markup = None
    if telegram_group_announcements.handles(event.event_type):
        announcement = telegram_group_announcements.render(db, event)
        if announcement is None:
            return
        text, markup = announcement.text, announcement.reply_markup
    else:
        render = _group_renderers.get(event.event_type)
        if render is None:
            return
        legacy_text = render(db, event)
        if not legacy_text:
            return
        text = legacy_text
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
            text=text,
            reply_markup=markup,
            destination_id=d.id,
            organization_id=event.organization_id,
            source_delivery_id=delivery.id,
        )


def subscribe_direct(event_type: str) -> None:
    outbox.subscribe(DM_CONSUMER, event_type)


outbox.register_consumer(outbox.Consumer(DM_CONSUMER, _direct, accepts=_has_linked_members))
outbox.register_consumer(outbox.Consumer(GROUP_CONSUMER, _group, accepts=_has_destination))


# ------------------------------------------------------------------ sender

# Test hook: an httpx.MockTransport standing in for api.telegram.org.
TRANSPORT: httpx.BaseTransport | None = None


def acknowledge_callback(callback: Any, outcome: str = "") -> None:
    """Clear Telegram's callback loading state after the webhook transaction commits."""
    if not isinstance(callback, dict):
        return
    callback_id = callback.get("id")
    if not isinstance(callback_id, str) or not 1 <= len(callback_id) <= 128:
        return
    if get_settings().telegram_mode != "live" and TRANSPORT is None:
        return
    try:
        with httpx.Client(timeout=2.0, transport=TRANSPORT, follow_redirects=False) as client:
            sender = callback.get("from")
            locale = resolve(
                None, sender.get("language_code") if isinstance(sender, dict) else None
            )
            feedback = {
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
                "ai_booking_cancelled": T(
                    "Your booking was cancelled.", "Ваше бронювання скасовано."
                ),
                "ai_booking_kept": T("Your booking was kept.", "Ваше бронювання збережено."),
                "callback_expired": T(
                    "Button expired. Use the refreshed menu or /help.",
                    "Кнопка прострочена. Оновіть меню або /help.",
                ),
                "callback_replayed": T(
                    "Already handled. Use a new menu.", "Вже оброблено. Оберіть нове меню."
                ),
                "executed": T("Attendance updated.", "Участь оновлено."),
                "cancelled": T("Cancelled. Attendance unchanged.", "Скасовано. Участь не змінено."),
                "stale": T("This proposal has expired or changed.", "Ця пропозиція застаріла."),
                "callback_unavailable": T("Section unavailable.", "Розділ недоступний."),
                "ignored": T("Action unavailable. Open /help.", "Дія недоступна. Відкрийте /help."),
                "callback_navigation": T(
                    "Opened. Check the new message.", "Відкрито. Перевірте нове повідомлення."
                ),
            }.get(outcome)
            body = {"callback_query_id": callback_id}
            if feedback is not None:
                body["text"] = feedback.render(locale)
            response = client.post(
                f"https://api.telegram.org/bot{_bot_token()}/answerCallbackQuery",
                json=body,
            )
            if response.status_code != 200:
                log.warning("telegram callback acknowledgement HTTP %s", response.status_code)
    except httpx.HTTPError:
        # Best effort: no credentials, request URL or private data in logs.
        return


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
        r = client.post(f"https://api.telegram.org/bot{_bot_token()}/sendMessage", json=body)
    except httpx.HTTPError as e:
        return "retry", f"network error: {type(e).__name__}", 0
    try:
        payload = r.json()
    except ValueError:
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
                from app.core import telegram_profile_grants as profiles

                if (
                    profiles.enabled()
                    and m.kind in ("DIRECT", "REPLY")
                    and not profiles.deliverable(db, m)
                ):
                    m.status = "SUPPRESSED"
                    db.commit()
                    continue
                if m.kind == "GROUP":
                    from app.core import telegram_group_announcements

                    announcement = telegram_group_announcements.current_message(db, m)
                    if announcement is None:
                        m.status = "SUPPRESSED"
                        db.commit()
                        continue
                    m.text, m.reply_markup = announcement.text, announcement.reply_markup
                m.attempts += 1
                outcome, error, after = _send(client, m)
                m.last_error = error
                if outcome == "sent":
                    m.status, m.sent_at = "SENT", current
                    stats["sent"] += 1
                elif outcome == "retry" and m.attempts < MAX_ATTEMPTS:
                    m.next_attempt_at = current + max(
                        outbox.backoff(m.attempts), timedelta(seconds=after)
                    )
                    stats["retried"] += 1
                else:
                    m.status = "DEAD"
                    stats["dead"] += 1
                    if outcome == "blocked":
                        _mark_blocked(db, m, current)
                db.commit()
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
            f"https://api.telegram.org/bot{_bot_token()}/setWebhook",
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
    }
