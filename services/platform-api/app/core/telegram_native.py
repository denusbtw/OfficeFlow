"""Native private Telegram event actions using the same tenant and business rules."""

import base64
import hashlib
import hmac
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core import modules, telegram
from app.core.config import get_settings
from app.core.context import TenantContext, resolve_tenant_context
from app.core.errors import AppError
from app.core.l10n import T, resolve
from app.core.models import Membership, Organization, User
from app.modules.events import service
from app.modules.events.schemas import RsvpChoice

TTL = 600
CHOICES = {"y": RsvpChoice.ACCEPTED, "n": RsvpChoice.DECLINED, "m": RsvpChoice.TENTATIVE}
LABELS = {
    "y": T("Confirm attendance", "Підтвердити участь"),
    "n": T("Decline", "Відмовитися"),
    "m": T("Maybe", "Можливо"),
}


def _context(db: Session, owner: User) -> TenantContext | None:
    # Until native organization selection is implemented, ambiguity fails closed.
    orgs = db.scalars(
        select(Membership.organization_id)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(
            Membership.user_id == owner.id,
            Membership.status == "ACTIVE",
            Membership.kind == "MEMBER",
            Organization.status == "ACTIVE",
        )
    ).all()
    if len(orgs) != 1 or not modules.is_enabled(db, orgs[0], "events"):
        return None
    return resolve_tenant_context(db, owner, orgs[0])


def _signature(
    acc: telegram.TelegramAccount, org: uuid.UUID, event: str, choice: str, expires: int
) -> str:
    secret = get_settings().telegram_webhook_secret
    if secret is None:
        raise RuntimeError("Telegram webhook is not configured")
    body = (
        f"officeflow:telegram-rsvp:v1:{acc.id}:{acc.telegram_user_id}:"
        f"{org}:{event}:{choice}:{expires}"
    )
    return hmac.new(secret.get_secret_value().encode(), body.encode(), hashlib.sha256).hexdigest()[
        :24
    ]


def _reply(
    db: Session,
    ctx: TenantContext,
    acc: telegram.TelegramAccount,
    text: str,
    markup: dict | None = None,
) -> None:
    telegram.queue(
        db,
        chat_id=acc.telegram_user_id,
        user_id=acc.user_id,
        organization_id=ctx.org_id,
        kind="REPLY",
        text=text,
        reply_markup=markup,
    )


def events_menu(db: Session, acc: telegram.TelegramAccount, owner: User, locale: str | None) -> str:
    if acc.blocked_at is not None:
        return "ignored"
    ctx = _context(db, owner)
    if ctx is None:
        telegram._reply(
            db,
            acc.telegram_user_id,
            T(
                "Choose an organization in OfficeFlow first.",
                "Спершу оберіть організацію в OfficeFlow.",
            ),
            locale,
            telegram.mini_app_markup(locale),
            user_id=acc.user_id,
        )
        return "native_org_required"
    now = datetime.now(UTC)
    events, _ = service.list_events(db, ctx, status="SCHEDULED", starts_from=now, limit=10)
    available = [
        ev
        for ev in events
        if "rsvp" in ev.capabilities and now < (ev.registration_deadline or ev.starts_at)
    ]
    if not available:
        _reply(
            db,
            ctx,
            acc,
            T(
                "No upcoming events open for RSVP.",
                "Немає майбутніх подій з відкритою реєстрацією.",
            ).render(locale),
        )
        return "native_events"
    expiry = int(now.timestamp()) + TTL
    for ev in available[:5]:
        event = base64.urlsafe_b64encode(ev.id.bytes).decode().rstrip("=")
        buttons = [
            {
                "text": label.render(locale),
                "callback_data": (
                    f"r:{event}:{choice}:{expiry}:"
                    + _signature(acc, ctx.org_id, event, choice, expiry)
                ),
            }
            for choice, label in LABELS.items()
        ]
        _reply(
            db, ctx, acc, f"{ev.title}\n{ev.starts_at.isoformat()}", {"inline_keyboard": [buttons]}
        )
    return "native_events"


def rsvp_callback(db: Session, callback: dict[str, Any]) -> str:
    sender, message = callback.get("from"), callback.get("message")
    if not isinstance(sender, dict) or not isinstance(message, dict):
        return "ignored"
    chat, data, tg_id = message.get("chat"), callback.get("data"), sender.get("id")
    if (
        not isinstance(chat, dict)
        or chat.get("type") != "private"
        or not isinstance(tg_id, int)
        or chat.get("id") != tg_id
    ):
        return "ignored"
    if not isinstance(data, str) or len(data.encode()) > 64:
        return "ignored"
    parts = data.split(":")
    if len(parts) != 5:
        return "ignored"
    prefix, event, choice, exp, sig = parts
    if (
        prefix != "r"
        or choice not in CHOICES
        or not re.fullmatch(r"[A-Za-z0-9_-]{22}", event)
        or not re.fullmatch(r"[0-9]{1,10}", exp)
        or not re.fullmatch(r"[a-f0-9]{24}", sig)
    ):
        return "ignored"
    expires, now = int(exp), int(datetime.now(UTC).timestamp())
    if not now <= expires <= now + TTL:
        return "callback_expired"
    acc = db.scalar(
        select(telegram.TelegramAccount).where(telegram.TelegramAccount.telegram_user_id == tg_id)
    )
    owner = db.get(User, acc.user_id) if acc else None
    if not acc or not owner or owner.status != "ACTIVE" or acc.blocked_at is not None:
        return "ignored"
    ctx = _context(db, owner)
    if ctx is None or not hmac.compare_digest(
        sig, _signature(acc, ctx.org_id, event, choice, expires)
    ):
        return "ignored"
    claimed = db.execute(
        insert(telegram.TelegramAuthReplay)
        .values(
            digest=hashlib.sha256(("telegram-rsvp:" + data).encode()).hexdigest(),
            expires_at=datetime.fromtimestamp(expires, UTC),
        )
        .on_conflict_do_nothing()
        .returning(telegram.TelegramAuthReplay.digest)
    ).scalar()
    if claimed is None:
        return "callback_replayed"
    locale = resolve(owner.locale, sender.get("language_code"))
    try:
        event_id = uuid.UUID(bytes=base64.urlsafe_b64decode(event + "=="))
        with db.begin_nested():
            service.rsvp(db, ctx, event_id, CHOICES[choice])
    except (AppError, ValueError):
        _reply(
            db,
            ctx,
            acc,
            T(
                "The event can no longer be updated. Open OfficeFlow for details.",
                "Не вдалося оновити участь. Перевірте подію в OfficeFlow.",
            ).render(locale),
        )
        return "rsvp_rejected"
    _reply(db, ctx, acc, T("Participation updated.", "Участь оновлено.").render(locale))
    return "rsvp_updated"
