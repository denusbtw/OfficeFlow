"""Private Telegram draft-food ordering; confirmation never submits a supplier order."""

import base64
import hashlib
import hmac
import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.channels import telegram_native
from app.core import modules, telegram
from app.core.config import get_settings
from app.core.context import TenantContext
from app.core.errors import AppError, Forbidden, InvalidState
from app.core.l10n import T, resolve
from app.core.models import User
from app.core.money import format_minor
from app.modules.food import service
from app.modules.food.models import FoodSession, MenuItem, OrderLine, Vendor
from app.modules.food.schemas import LineIn, MyOrderIn

TTL_MINUTES = 10
PAGE_SIZE = 8
_CODE = re.compile(r"[A-Za-z0-9_-]{22}")
_SHORT = re.compile(r"[A-Za-z0-9_-]{8}")
_B36 = re.compile(r"[0-9a-z]{1,6}")
_SIG = re.compile(r"[a-f0-9]{20}")
COMMANDS = ("food_chat", "food_menu", "food_set")


def _code(value: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(value.bytes).decode().rstrip("=")


def _decode(value: str) -> uuid.UUID:
    if not _CODE.fullmatch(value):
        raise ValueError("Invalid code")
    result = uuid.UUID(bytes=base64.urlsafe_b64decode(value + "=="))
    if _code(result) != value:
        raise ValueError("Invalid code")
    return result


def _short(value: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(value.bytes[:6]).decode()


def _reply(
    db: Session, ctx: TenantContext, acc: telegram.TelegramAccount, text: str, markup=None
) -> None:
    telegram_native._reply(db, ctx, acc, text, markup)


def _label(value: str) -> str:
    # Names are plain text in Telegram, not markup or commands.
    return " ".join(value.split())


def _organization_needed(db, acc, locale) -> str:
    telegram._reply(
        db,
        acc.telegram_user_id,
        T(
            "Choose an organization in OfficeFlow first.",
            "Спочатку виберіть організацію в OfficeFlow.",
        ),
        locale,
        telegram.mini_app_markup(locale),
        user_id=acc.user_id,
    )
    return "native_org_required"


def _rejected(db, ctx, acc, locale) -> str:
    _reply(
        db,
        ctx,
        acc,
        T(
            "The order is no longer eligible, or the cart or price changed. "
            "Nothing was changed. Open /food_chat and try again.",
            "Замовлення недоступне або кошик чи ціна змінилися. "
            "Нічого не змінено. Відкрийте /food_chat і спробуйте ще раз.",
        ).render(locale),
    )
    return "food_rejected"


def _eligible(db: Session, ctx: TenantContext, s: FoodSession) -> None:
    service._require_open(s)
    if not modules.is_enabled(db, ctx.org_id, "food") or not service._in_audience(
        db, ctx, s, ctx.user_id
    ):
        raise Forbidden("Food order not available to this member", code="not_in_audience")


def _line_data(line: dict[str, Any]) -> dict[str, Any]:
    return {
        k: line[k]
        for k in (
            "menu_item_id",
            "vendor_id",
            "quantity",
            "unit_price_minor",
            "note",
            "dietary_note",
        )
    }


def _short_item(db: Session, ctx: TenantContext, s: FoodSession, short: str) -> uuid.UUID:
    # Reconstruct the complete UUID from only this session's allowed vendors.
    # A short-code collision fails closed, not first-match.
    ids = db.scalars(
        select(MenuItem.id).where(
            MenuItem.organization_id == ctx.org_id,
            MenuItem.vendor_id.in_(service.vendor_ids(db, s)),
        )
    ).all()
    matches = [item_id for item_id in ids if _short(item_id) == short]
    if len(matches) != 1:
        raise ValueError("Unknown or ambiguous menu item")
    return matches[0]


@dataclass
class Preview:
    session: FoodSession
    item: MenuItem
    before: int
    quantity: int
    price: int
    total: int
    body: MyOrderIn
    state: str


def _prepare(
    db: Session,
    ctx: TenantContext,
    s: FoodSession,
    item_id: uuid.UUID,
    quantity: int,
    *,
    lock: bool,
) -> Preview:
    _eligible(db, ctx, s)
    order = service.my_order(db, ctx, s.id)
    old = sorted(order["lines"], key=lambda x: str(x["menu_item_id"]))
    # The replace-cart API must not accidentally remove a non-active or
    # otherwise excluded personal line. Refuse the chat edit instead.
    raw = db.scalars(
        select(OrderLine).where(
            OrderLine.organization_id == ctx.org_id,
            OrderLine.session_id == s.id,
            OrderLine.user_id == ctx.user_id,
        )
    ).all()
    if any(line.status != "ACTIVE" for line in raw) or {line.menu_item_id for line in raw} != {
        line["menu_item_id"] for line in old
    }:
        raise InvalidState("Personal cart contains lines not editable here")
    vendor_ids = sorted(service.vendor_ids(db, s))
    vendor_query = (
        select(Vendor)
        .where(Vendor.organization_id == ctx.org_id, Vendor.id.in_(vendor_ids))
        .order_by(Vendor.id)
        .execution_options(populate_existing=True)
    )
    item_query = (
        select(MenuItem)
        .where(
            MenuItem.organization_id == ctx.org_id,
            MenuItem.vendor_id.in_(vendor_ids),
            MenuItem.id.in_([item_id, *(line["menu_item_id"] for line in old)]),
        )
        .order_by(MenuItem.id)
        .execution_options(populate_existing=True)
    )
    if lock:
        # The service's organization+session lock has already been acquired,
        # so concurrent cart edits serialize. Lock catalogue rows against a
        # price/availability change before invoking the service a second time.
        vendor_query = vendor_query.with_for_update(read=True, of=Vendor)
        item_query = item_query.with_for_update(read=True, of=MenuItem)
    vendors = db.scalars(vendor_query).all()
    items = {item.id: item for item in db.scalars(item_query)}
    selected = items.get(item_id)
    if selected is None:
        raise InvalidState("Menu item unavailable")
    existing = next((line for line in old if line["menu_item_id"] == item_id), None)
    before = existing["quantity"] if existing else 0
    if not 0 <= quantity <= 50 or quantity == before:
        raise InvalidState("Choose a changed quantity from zero to fifty")
    price = existing["unit_price_minor"] if existing else selected.price_minor
    lines = [
        LineIn(
            menu_item_id=line["menu_item_id"],
            quantity=line["quantity"],
            note=line["note"],
            dietary_note=line["dietary_note"],
        )
        for line in old
        if line["menu_item_id"] != item_id
    ]
    if quantity:
        lines.append(
            LineIn(
                menu_item_id=item_id,
                quantity=quantity,
                note=existing["note"] if existing else "",
                dietary_note=existing["dietary_note"] if existing else "",
            )
        )
    # Check all remaining lines against the same service rules. Do not silently
    # discard a different unavailable item or an existing note.
    for line in lines:
        service._item_for(db, ctx, s, line.menu_item_id)
    body = MyOrderIn(lines=lines)
    shared = sorted(order["shared"], key=lambda x: str(x["shared_item_id"]))
    state = {
        "session": [
            s.id,
            s.title,
            s.status,
            s.deadline_at,
            s.currency,
            s.funding,
            s.company_allowance_minor,
            s.vendor_policy,
            s.audience,
            s.department_id,
        ],
        "vendors": [
            [v.id, v.name, v.status, v.currency, v.min_order_minor, v.delivery_fee_minor]
            for v in vendors
        ],
        "items": [
            [item.id, item.vendor_id, item.name, item.price_minor, item.available]
            for item in items.values()
        ],
        "selected": item_id,
        "lines": [_line_data(line) for line in old],
        "shared": shared,
        "quantity": quantity,
        "unit_price": price,
    }
    digest = hashlib.sha256(
        json.dumps(jsonable_encoder(state), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    total = (
        sum(line["total_minor"] for line in old if line["menu_item_id"] != item_id)
        + quantity * price
        + sum(line["my_share_minor"] for line in shared)
    )
    return Preview(s, selected, before, quantity, price, total, body, digest)


def _signature(acc, ctx, payload: str, state: str) -> str:
    secret = get_settings().telegram_webhook_secret
    if secret is None:
        raise RuntimeError("Telegram webhook is not configured")
    body = (
        f"officeflow:telegram-food:v1:{acc.id}:{acc.telegram_user_id}:"
        f"{ctx.user_id}:{ctx.org_id}:{payload}:{state}"
    )
    return hmac.new(secret.get_secret_value().encode(), body.encode(), hashlib.sha256).hexdigest()[
        :20
    ]


def _sessions(db, ctx, acc, locale) -> str:
    rows = service.list_sessions(db, ctx, status="OPEN", limit=30)
    visible = [
        s
        for s in rows
        if s.deadline_at > datetime.now(UTC) and service._in_audience(db, ctx, s, ctx.user_id)
    ]
    if not visible:
        _reply(db, ctx, acc, T("No open food orders.", "Немає відкритих замовлень.").render(locale))
        return "native_food"
    lines = [T("Open food orders", "Відкриті замовлення їжі").render(locale)]
    for session in visible[:10]:
        lines.append(
            f"{_label(session.title)}\n{session.deadline_at.isoformat()}\n"
            f"/food_menu {_code(session.id)}"
        )
    _reply(db, ctx, acc, "\n".join(lines))
    # One immediate menu sample maintains the established native overview.
    # Additional sessions can be opened explicitly; avoid a burst of dozens
    # of messages for a busy organization.
    _menu(db, ctx, acc, locale, _code(visible[0].id), 1)
    return "native_food"


def _menu(db, ctx, acc, locale, session_code: str, page: int) -> str:
    s = service.get_session(db, ctx, _decode(session_code))
    _eligible(db, ctx, s)
    order = service.my_order(db, ctx, s.id)
    personal = {line["menu_item_id"]: line for line in order["lines"]}
    items = []
    for vendor_id in service.vendor_ids(db, s):
        vendor = service.get_vendor(db, ctx, vendor_id)
        if vendor.status != "ACTIVE":
            continue
        for item in service.menu(db, ctx, vendor_id):
            snapshot = personal.get(item.id)
            price = snapshot["unit_price_minor"] if snapshot else item.price_minor
            items.append((item, vendor.name, price))
    items.sort(key=lambda row: (row[1], row[0].name, row[0].id))
    cart = sorted(order["lines"], key=lambda line: str(line["menu_item_id"]))
    pages = max(1, (max(len(items), len(cart)) + PAGE_SIZE - 1) // PAGE_SIZE)
    if not 1 <= page <= pages:
        raise ValueError("Page out of range")
    start, end = (page - 1) * PAGE_SIZE, page * PAGE_SIZE
    header = T(
        "{title} — menu {page}/{pages}",
        "{title} — меню {page}/{pages}",
        title=_label(s.title),
        page=page,
        pages=pages,
    ).render(locale)
    lines = [header]
    for item, vendor_name, price in items[start:end]:
        lines.append(
            f"{_label(item.name)} · {_label(vendor_name)} · {format_minor(price, s.currency)}\n"
            f"/food_set {session_code} {_code(item.id)} 1"
        )
    if pages > page:
        lines.append(f"/food_menu {session_code} {page + 1}")
    _reply(db, ctx, acc, "\n".join(lines)[:3900])
    cart_lines = [
        T(
            "Your personal item subtotal: {total}.",
            "Сума ваших позицій: {total}.",
            total=format_minor(order["items_minor"], s.currency),
        ).render(locale),
        T(
            "Set an exact quantity 0–50; zero removes only that personal item. "
            "Shared items can be changed in OfficeFlow. An edit requires confirmation.",
            "Вкажіть точну кількість 0–50; нуль видаляє лише цю особисту позицію. "
            "Спільні позиції можна змінити в OfficeFlow. Зміни потребують підтвердження.",
        ).render(locale),
    ]
    for line in cart[start:end]:
        cart_lines.append(
            f"{line['quantity']} × {_label(line['name'])} · "
            f"{format_minor(line['total_minor'], s.currency)}\n"
            f"/food_set {session_code} {_code(line['menu_item_id'])} 0"
        )
    _reply(db, ctx, acc, "\n".join(cart_lines)[:3900])
    return "native_food_menu"


def food_command(
    db: Session,
    acc: telegram.TelegramAccount,
    owner: User,
    locale: str | None,
    command: str,
    arg: str | None,
) -> str:
    """Dispatch only inside the verified linked private-chat branch."""
    if (
        command not in COMMANDS
        or acc.blocked_at is not None
        or acc.user_id != owner.id
        or owner.status != "ACTIVE"
    ):
        return "ignored"
    ctx = telegram_native._context(db, owner, "food")
    if ctx is None:
        return _organization_needed(db, acc, locale)
    try:
        parts = arg.split() if arg and len(arg) <= 150 else []
        if command == "food_chat" and arg is None:
            return _sessions(db, ctx, acc, locale)
        if command == "food_menu" and len(parts) in (1, 2):
            page = 1 if len(parts) == 1 else int(parts[1])
            return _menu(db, ctx, acc, locale, parts[0], page)
        if command != "food_set" or len(parts) != 3 or not re.fullmatch(r"[0-9]{1,2}", parts[2]):
            raise ValueError("Invalid command")
        session_code, item_code, qty = parts
        quantity = int(qty)
        s = service.get_session(db, ctx, _decode(session_code))
        item_id = _decode(item_code)
        preview = _prepare(db, ctx, s, item_id, quantity, lock=False)
        if _short_item(db, ctx, s, _short(item_id)) != item_id:
            raise ValueError("Ambiguous menu item")
        expires = int(datetime.now(UTC).timestamp() // 60) + TTL_MINUTES
        payload = (
            f"f:{session_code}:{_short(item_id)}:{telegram_native._b36(quantity)}:"
            f"{telegram_native._b36(expires)}"
        )
        data = f"{payload}:{_signature(acc, ctx, payload, preview.state)}"
        if len(data.encode()) > 64:
            raise ValueError("Callback too long")
        confirm = T("Confirm personal order change", "Підтвердити зміну особистого замовлення")
        text = T(
            "{session}\n{item}\nQuantity: {before} → {after}\nUnit price: {price}\n"
            "New item subtotal: {subtotal}\nYour items incl. shared: {total}\n"
            "Other personal lines, notes and shared items stay unchanged. "
            "Delivery fees and company contributions are split when finalized. "
            "This edits your draft only; nothing is sent to a vendor. "
            "Confirm within 10 minutes, or ignore this message.",
            "{session}\n{item}\nКількість: {before} → {after}\nЦіна за одиницю: {price}\n"
            "Нова сума позиції: {subtotal}\nВаші позиції разом зі спільними: {total}\n"
            "Решта особистих позицій, примітки та спільні позиції не зміняться. "
            "Доставку й внесок компанії розподіляють під час фіналізації. "
            "Це лише зміна вашої чернетки; постачальнику нічого не надсилається. "
            "Підтвердьте протягом 10 хвилин або проігноруйте повідомлення.",
            session=_label(s.title),
            item=_label(preview.item.name),
            before=preview.before,
            after=preview.quantity,
            price=format_minor(preview.price, s.currency),
            subtotal=format_minor(preview.price * preview.quantity, s.currency),
            total=format_minor(preview.total, s.currency),
        ).render(locale)
        _reply(
            db,
            ctx,
            acc,
            text,
            {
                "inline_keyboard": [
                    [
                        {
                            "text": confirm.render(locale),
                            "callback_data": data,
                        }
                    ]
                ]
            },
        )
        return "food_confirmation_required"
    except (AppError, ValueError, ValidationError, OverflowError):
        return _rejected(db, ctx, acc, locale)


def food_callback(db: Session, callback: dict[str, Any]) -> str:
    sender, message = callback.get("from"), callback.get("message")
    if not isinstance(sender, dict) or not isinstance(message, dict):
        return "ignored"
    chat, data, tg_id = message.get("chat"), callback.get("data"), sender.get("id")
    if (
        not isinstance(chat, dict)
        or chat.get("type") != "private"
        or not isinstance(tg_id, int)
        or isinstance(tg_id, bool)
        or chat.get("id") != tg_id
        or sender.get("is_bot") is True
        or not isinstance(data, str)
        or len(data.encode()) > 64
    ):
        return "ignored"
    parts = data.split(":")
    if len(parts) != 6:
        return "ignored"
    prefix, session_code, short, qty, expiry, signature = parts
    if (
        prefix != "f"
        or not _CODE.fullmatch(session_code)
        or not _SHORT.fullmatch(short)
        or not _B36.fullmatch(qty)
        or not _B36.fullmatch(expiry)
        or not _SIG.fullmatch(signature)
    ):
        return "ignored"
    quantity, expires = int(qty, 36), int(expiry, 36)
    now = int(datetime.now(UTC).timestamp() // 60)
    if quantity > 50 or not now <= expires <= now + TTL_MINUTES:
        return "callback_expired"
    acc = db.scalar(
        select(telegram.TelegramAccount).where(telegram.TelegramAccount.telegram_user_id == tg_id)
    )
    owner = db.get(User, acc.user_id) if acc else None
    if not acc or not owner or owner.status != "ACTIVE" or acc.blocked_at is not None:
        return "ignored"
    ctx = telegram_native._context(db, owner, "food")
    if ctx is None:
        return "ignored"
    locale = resolve(owner.locale, sender.get("language_code"))
    replay = hashlib.sha256(f"telegram-food:{acc.id}:{ctx.org_id}:{data}".encode()).hexdigest()
    if db.get(telegram.TelegramAuthReplay, replay) is not None:
        return "callback_replayed"
    try:
        s = service.get_session(db, ctx, _decode(session_code), lock=True)
        _eligible(db, ctx, s)
        item_id = _short_item(db, ctx, s, short)
        preview = _prepare(db, ctx, s, item_id, quantity, lock=True)
        if not hmac.compare_digest(
            signature, _signature(acc, ctx, ":".join(parts[:-1]), preview.state)
        ):
            return _rejected(db, ctx, acc, locale)
    except (AppError, ValueError, ValidationError, OverflowError):
        return _rejected(db, ctx, acc, locale)
    claimed = db.execute(
        insert(telegram.TelegramAuthReplay)
        .values(digest=replay, expires_at=datetime.fromtimestamp((expires + 1) * 60, UTC))
        .on_conflict_do_nothing()
        .returning(telegram.TelegramAuthReplay.digest)
    ).scalar()
    if claimed is None:
        return "callback_replayed"
    try:
        with db.begin_nested():
            service.set_my_order(db, ctx, preview.session.id, preview.body)
    except (AppError, ValueError, ValidationError):
        return _rejected(db, ctx, acc, locale)
    _reply(
        db,
        ctx,
        acc,
        T(
            "Your personal order is updated. Nothing was sent to the vendor.",
            "Ваше особисте замовлення оновлено. Постачальнику нічого не надсилалось.",
        ).render(locale),
    )
    return "food_order_updated"
