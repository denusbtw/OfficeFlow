"""Private Telegram expense requests and approval decisions.

The existing Telegram reply queue is the short-lived confirmation store. Its exact
human-readable text (including IDs, amount, currency and approval snapshot) is
authenticated; the compact callback contains no editable financial parameters. The
finance service remains the sole owner of all business mutations and policies.
"""

import hashlib
import hmac
import re
import secrets
import uuid
from datetime import UTC, date, datetime
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.channels.telegram_native import _context, _reply
from app.core import modules, telegram
from app.core.clock import local_today
from app.core.config import get_settings
from app.core.context import TenantContext
from app.core.errors import AppError
from app.core.l10n import T, resolve
from app.core.models import User
from app.core.money import format_minor, parse_major
from app.core.permissions import Perm
from app.modules.finance import service
from app.modules.finance.models import ExpenseRequest
from app.modules.finance.schemas import FinanceSettings, RequestCreate

TTL = 600
COMMANDS = frozenset(
    {"finance_categories", "finance_new", "finance_approve", "finance_reject", "approvals_chat"}
)
_HELP = T(
    "Use /finance_categories, /finance_new 125.50 UAH | Category | YYYY-MM-DD | Title, "
    "/finance_approve REQUEST-ID or /finance_reject REQUEST-ID | Reason. "
    "Expense requests and approvals never execute a payment.",
    "Команди: /finance_categories, /finance_new 125.50 UAH | Категорія | РРРР-ММ-ДД | Назва, "
    "/finance_approve ID-ЗАЯВКИ або /finance_reject ID-ЗАЯВКИ | Причина. "
    "Заявка і погодження не виконують оплату.",
)
_ERROR = T(
    "This expense action could not be completed. Check the current request, permissions "
    "and approval policy in OfficeFlow.",
    "Фінансову дію не виконано. Перевірте актуальну заявку, дозволи й "
    "політику погодження в OfficeFlow.",
)


def _single(value: str, max_len: int, *, allow_empty: bool = False) -> str:
    """Reject multiline/control characters so every displayed confirmation is unambiguous."""
    if not isinstance(value, str):
        raise ValueError("text required")
    s = value.strip()
    if (not s and not allow_empty) or len(s) > max_len or (s and not s.isprintable()):
        raise ValueError("invalid text")
    return s


def _label(en: str, uk: str, value: object, locale: str) -> str:
    return T(en, uk).render(locale) + ": " + str(value)


def _values(text: str, count: int) -> list[str]:
    # Only called after checking the HMAC and queue row. Rebuild the complete text
    # from fresh business state afterwards, rather than trusting parsed labels.
    lines = text.splitlines()[1:]
    if len(lines) != count or any(": " not in line for line in lines):
        raise ValueError("invalid confirmation")
    return [line.split(": ", 1)[1] for line in lines]


def _sign(acc: telegram.TelegramAccount, ctx: TenantContext, payload: str, text: str) -> str:
    secret = get_settings().telegram_webhook_secret
    if secret is None:
        raise RuntimeError("Telegram webhook is not configured")
    prefix = f"officeflow:telegram-finance:v1:{acc.id}:{acc.telegram_user_id}:{ctx.org_id}:"
    message = (prefix + payload + "\n" + text).encode()
    return hmac.new(secret.get_secret_value().encode(), message, hashlib.sha256).hexdigest()[:24]


def _confirm(
    db: Session,
    acc: telegram.TelegramAccount,
    ctx: TenantContext,
    locale: str,
    action: str,
    text: str,
) -> None:
    if len(text) > 3900:
        raise ValueError("confirmation too long")
    exp = int(datetime.now(UTC).timestamp()) + TTL
    payload = f"tf:{action}:{secrets.token_urlsafe(12)}:{exp}"
    data = payload + ":" + _sign(acc, ctx, payload, text)
    if len(data.encode()) > 64:
        raise ValueError("confirmation callback too long")
    button = {
        "n": T("Create and submit request", "Створити й подати заявку"),
        "a": T("Confirm approval", "Підтвердити погодження"),
        "r": T("Confirm rejection", "Підтвердити відхилення"),
    }[action].render(locale)
    _reply(db, ctx, acc, text, {"inline_keyboard": [[{"text": button, "callback_data": data}]]})


def _amount(raw: str, ctx: TenantContext) -> tuple[int, str]:
    m = re.fullmatch(r"([0-9]{1,14}(?:[.,][0-9]{1,3})?)\s+([A-Z]{3})", raw.strip())
    if not m:
        raise ValueError("expected amount and ISO currency")
    currency = m[2]
    if currency != ctx.organization.currency:
        raise ValueError("native request must use organization currency")
    minor = parse_major(m[1], currency)
    if not 0 < minor <= 10**13:
        raise ValueError("amount outside range")
    return minor, currency


def _request_input(db: Session, ctx: TenantContext, arg: str | None) -> RequestCreate:
    ctx.require(Perm.FINANCE_CREATE_REQUEST)
    if not arg or len(arg) > 450:
        raise ValueError("invalid arguments")
    raw, category, expected, title = map(str.strip, arg.split("|", 3))
    minor, cur = _amount(raw, ctx)
    title = _single(title, 200)
    category = _single(category, 120)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", expected):
        raise ValueError("expected date")
    expected_on = date.fromisoformat(expected)
    if expected_on < local_today(ctx.organization.timezone):
        raise ValueError("purchase date is in the past")
    matches = [c for c in service.list_categories(db, ctx) if c.name == category]
    if len(matches) != 1:
        raise ValueError("unknown category")
    return RequestCreate(
        title=title,
        description="",
        category_id=matches[0].id,
        department_id=ctx.membership.department_id,
        currency=cur,
        estimated_amount_minor=minor,
        expected_on=expected_on,
    )


def _create_snapshot(db: Session, ctx: TenantContext, body: RequestCreate, locale: str):
    ctx.require(Perm.FINANCE_CREATE_REQUEST)
    if (
        body.department_id != ctx.membership.department_id
        or body.currency is None
        or body.currency != ctx.organization.currency
    ):
        raise ValueError("organization or department changed")
    if body.expected_on < local_today(ctx.organization.timezone):
        raise ValueError("purchase date is in the past")
    category = service.get_active_category(db, ctx.org_id, body.category_id)
    category_name = _single(category.name, 120)
    title = _single(body.title, 200)
    # Transient model only: no persistence or business writes before confirmation.
    preview = ExpenseRequest(
        organization_id=ctx.org_id,
        requester_user_id=ctx.user_id,
        department_id=body.department_id,
        category_id=category.id,
        currency=body.currency,
        estimated_amount_minor=body.estimated_amount_minor,
        title=title,
        expected_on=body.expected_on,
        kind="PURCHASE",
    )
    policy = service.match_policy(db, ctx, preview)
    steps = (
        tuple((s.role, s.scope) for s in service.policy_steps(db, policy.id))
        if policy
        else tuple(service.FALLBACK_STEPS)
    )
    if not steps:
        raise ValueError("no approval steps")
    policy_name = (
        f"{_single(policy.name, 200)} ({policy.id}, v{policy.version})"
        if policy
        else T("Default approval policy", "Типова політика погодження").render(locale)
    )
    text = "\n".join(
        [
            T(
                "Review purchase request. Confirming creates and submits it; no payment is made.",
                "Перевірте заявку на закупівлю. Підтвердження створить і подасть її; "
                "оплата не здійснюється.",
            ).render(locale),
            _label("Title", "Назва", title, locale),
            _label(
                "Amount", "Сума", format_minor(body.estimated_amount_minor, body.currency), locale
            ),
            _label("Category", "Категорія", category_name, locale),
            _label("Category ID", "ID категорії", category.id, locale),
            _label("Expected date", "Запланована дата", body.expected_on.isoformat(), locale),
            _label("Department ID", "ID відділу", body.department_id or "-", locale),
            _label("Policy", "Політика", policy_name, locale),
            _label(
                "Approval steps",
                "Кроки погодження",
                "; ".join(f"{i}. {role} / {scope}" for i, (role, scope) in enumerate(steps, 1)),
                locale,
            ),
        ]
    )
    return text, policy.id if policy else None, steps


def _decision_snapshot(
    db: Session,
    ctx: TenantContext,
    request: ExpenseRequest,
    action: str,
    reason: str,
    locale: str,
) -> str:
    step = service.current_step(db, request)
    if step is None or request.status not in service.OPEN:
        raise ValueError("request no longer open")
    auth, _ = service.pick_authority(
        db,
        ctx,
        request,
        step,
        cast(FinanceSettings, modules.module_settings(db, ctx.org_id, "finance")),
    )
    if auth is None:
        raise ValueError("not the approver")
    category = service.get_active_category(db, ctx.org_id, request.category_id)
    description = _single(" ".join((request.description or "").split()), 500, allow_empty=True)
    title = _single(request.title, 200)
    name = _single(category.name, 120)
    return "\n".join(
        [
            (
                T(
                    "Review approval of this exact step. No payment will be executed.",
                    "Перевірте погодження саме цього кроку. Оплата не здійснюється.",
                )
                if action == "a"
                else T(
                    "Review rejection of this exact step.", "Перевірте відхилення саме цього кроку."
                )
            ).render(locale),
            _label("Request ID", "ID заявки", request.id, locale),
            _label("Title", "Назва", title, locale),
            _label(
                "Amount",
                "Сума",
                format_minor(request.estimated_amount_minor, request.currency),
                locale,
            ),
            _label("Category", "Категорія", name, locale),
            _label("Category ID", "ID категорії", category.id, locale),
            _label("Expected date", "Запланована дата", request.expected_on.isoformat(), locale),
            _label("Kind", "Тип", request.kind, locale),
            _label("Description", "Опис", description or "-", locale),
            _label(
                "Current step",
                "Поточний крок",
                f"{step.position} / {step.role} / {step.scope}",
                locale,
            ),
            _label("Approval round", "Раунд погодження", step.round, locale),
            _label("Step ID", "ID кроку", step.id, locale),
            _label("Request status", "Статус заявки", request.status, locale),
            _label("Department ID", "ID відділу", request.department_id or "-", locale),
            _label("Requester ID", "ID автора", request.requester_user_id, locale),
            _label("On behalf of", "Від імені", auth.on_behalf_of or "-", locale),
            _label("Reason", "Причина", reason or "-", locale),
        ]
    )


def _offer_decision(
    db: Session,
    acc: telegram.TelegramAccount,
    ctx: TenantContext,
    locale: str,
    request: ExpenseRequest,
    action: str,
    reason: str = "",
) -> None:
    _confirm(
        db, acc, ctx, locale, action, _decision_snapshot(db, ctx, request, action, reason, locale)
    )


def finance_command(
    db: Session,
    acc: telegram.TelegramAccount,
    owner: User,
    locale: str | None,
    command: str,
    arg: str | None,
) -> str:
    """Dispatcher must call only for a verified, private linked account message."""
    if (
        command not in COMMANDS
        or owner.status != "ACTIVE"
        or acc.blocked_at is not None
        or owner.id != acc.user_id
    ):
        return "ignored"
    lang = resolve(locale, owner.locale)
    ctx = _context(db, owner, "finance")
    if ctx is None:
        telegram._reply(
            db,
            acc.telegram_user_id,
            T(
                "Choose an organization in OfficeFlow first.",
                "Спочатку оберіть організацію в OfficeFlow.",
            ),
            lang,
            telegram.mini_app_markup(lang),
            user_id=acc.user_id,
        )
        return "native_org_required"
    try:
        if command == "finance_categories":
            if arg:
                raise ValueError("unexpected arguments")
            ctx.require(Perm.FINANCE_CREATE_REQUEST)
            names = [c.name for c in service.list_categories(db, ctx) if c.name.isprintable()][:30]
            text = (
                T("Active expense categories", "Активні категорії витрат").render(lang)
                + "\n"
                + ("\n".join(names) or "-")
            )
            _reply(db, ctx, acc, text[:3900] + "\n\n" + _HELP.render(lang))
            return "native_finance_categories"
        if command == "finance_new":
            body = _request_input(db, ctx, arg)
            text, _, _ = _create_snapshot(db, ctx, body, lang)
            _confirm(db, acc, ctx, lang, "n", text)
            return "finance_confirmation"
        if command == "approvals_chat":
            if arg:
                raise ValueError("unexpected arguments")
            requests, _ = service.list_requests(db, ctx, awaiting_my_approval=True, limit=8)
            if not requests:
                _reply(
                    db,
                    ctx,
                    acc,
                    T("No pending requests.", "Немає заявок на погодження.").render(lang),
                )
                return "native_approvals"
            for request in requests:
                try:
                    _offer_decision(db, acc, ctx, lang, request, "a")
                    _reply(
                        db,
                        ctx,
                        acc,
                        T(
                            "To reject this request with a reason: /finance_reject {id} | Reason",
                            "Щоб відхилити заявку з причиною: /finance_reject {id} | Причина",
                            id=request.id,
                        ).render(lang),
                    )
                except (AppError, ValueError):
                    _reply(db, ctx, acc, _ERROR.render(lang), telegram.mini_app_markup(lang))
            return "native_approvals"
        if not arg:
            raise ValueError("request ID required")
        if command == "finance_reject":
            raw_id, reason = map(str.strip, arg.split("|", 1))
            reason = _single(reason, 500)
            action = "r"
        else:
            raw_id, reason, action = arg.strip(), "", "a"
        request_id = uuid.UUID(raw_id)
        request = service.get_visible(db, ctx, request_id)
        _offer_decision(db, acc, ctx, lang, request, action, reason)
        return "finance_confirmation"
    except (AppError, ValueError):
        _reply(
            db,
            ctx,
            acc,
            _HELP.render(lang)
            if command in ("finance_new", "finance_categories")
            else _ERROR.render(lang),
            telegram.mini_app_markup(lang),
        )
        return "finance_input_rejected"


def _confirm_create(db: Session, ctx: TenantContext, text: str):
    title, amount, _, category_id, expected, dept, _, _ = _values(text, 8)
    minor, currency = _amount(amount, ctx)
    body = RequestCreate(
        title=_single(title, 200),
        description="",
        category_id=uuid.UUID(category_id),
        department_id=uuid.UUID(dept) if dept != "-" else None,
        currency=currency,
        estimated_amount_minor=minor,
        expected_on=date.fromisoformat(expected),
    )
    snapshots = [_create_snapshot(db, ctx, body, lang) for lang in ("en", "uk")]
    snapshot = next(
        (s for s in snapshots if hmac.compare_digest(s[0].encode(), text.encode())), None
    )
    if snapshot is None:
        raise ValueError("request confirmation stale")
    request = service.create_request(db, ctx, body)
    request = service.submit(db, ctx, request.id)
    actual_steps = tuple(
        (s.role, s.scope)
        for s in service.steps_of(db, request)
        if s.round == request.approval_round
    )
    if request.policy_id != snapshot[1] or actual_steps != snapshot[2]:
        raise ValueError("policy changed during submission")
    return request


def _confirm_decision(db: Session, ctx: TenantContext, action: str, text: str):
    values = _values(text, 16)
    request_id = uuid.UUID(values[0])
    reason = _single(values[-1], 500) if action == "r" else ""
    # Hold the same parent row lock the finance service uses for decisions. Another
    # decision cannot advance the step between snapshot validation and service call.
    request = service.get_visible(db, ctx, request_id, lock=True)
    if not any(
        hmac.compare_digest(
            _decision_snapshot(db, ctx, request, action, reason, lang).encode(), text.encode()
        )
        for lang in ("en", "uk")
    ):
        raise ValueError("decision confirmation stale")
    if action == "a":
        return service.approve(db, ctx, request_id)
    return service.reject(db, ctx, request_id, reason)


def finance_callback(db: Session, callback: dict[str, Any]) -> str:
    sender, message, data = callback.get("from"), callback.get("message"), callback.get("data")
    if not isinstance(sender, dict) or not isinstance(message, dict) or not isinstance(data, str):
        return "ignored"
    chat, tg_id = message.get("chat"), sender.get("id")
    if (
        not isinstance(chat, dict)
        or chat.get("type") != "private"
        or type(tg_id) is not int
        or chat.get("id") != tg_id
    ):
        return "ignored"
    if len(data.encode()) > 64:
        return "ignored"
    match = re.fullmatch(r"tf:([nar]):([A-Za-z0-9_-]{16}):([0-9]{1,10}):([a-f0-9]{24})", data)
    if not match:
        return "ignored"
    action, _, exp, sig = match.groups()
    expires, now = int(exp), int(datetime.now(UTC).timestamp())
    if not now <= expires <= now + TTL:
        return "callback_expired"
    acc = db.scalar(
        select(telegram.TelegramAccount).where(telegram.TelegramAccount.telegram_user_id == tg_id)
    )
    owner = db.get(User, acc.user_id) if acc else None
    if not acc or not owner or owner.status != "ACTIVE" or acc.blocked_at is not None:
        return "ignored"
    ctx = _context(db, owner, "finance")
    if ctx is None:
        return "ignored"
    # Resolve only the exact original queued reply for this private actor and tenant.
    # The nonce makes messages unique; duplicate matches fail closed.
    rows = db.scalars(
        select(telegram.TelegramMessage)
        .where(
            telegram.TelegramMessage.kind == "REPLY",
            telegram.TelegramMessage.chat_id == tg_id,
            telegram.TelegramMessage.user_id == acc.user_id,
            telegram.TelegramMessage.organization_id == ctx.org_id,
            telegram.TelegramMessage.status.in_(("PENDING", "SENT")),
            telegram.TelegramMessage.reply_markup.contains(
                {"inline_keyboard": [[{"callback_data": data}]]}
            ),
        )
        .limit(2)
    ).all()
    if len(rows) != 1 or not hmac.compare_digest(
        sig, _sign(acc, ctx, data.rsplit(":", 1)[0], rows[0].text)
    ):
        return "ignored"
    claimed = db.execute(
        insert(telegram.TelegramAuthReplay)
        .values(
            digest=hashlib.sha256(("telegram-finance:" + data).encode()).hexdigest(),
            expires_at=datetime.fromtimestamp(expires, UTC),
        )
        .on_conflict_do_nothing()
        .returning(telegram.TelegramAuthReplay.digest)
    ).scalar()
    if claimed is None:
        return "callback_replayed"
    lang = resolve(owner.locale, sender.get("language_code"))
    try:
        with db.begin_nested():
            request = (
                _confirm_create(db, ctx, rows[0].text)
                if action == "n"
                else _confirm_decision(db, ctx, action, rows[0].text)
            )
    except (AppError, ValueError):
        _reply(db, ctx, acc, _ERROR.render(lang), telegram.mini_app_markup(lang))
        return "finance_rejected"
    result = T(
        "Expense request updated: {status}. No payment was executed.",
        "Фінансову заявку оновлено: {status}. Оплату не здійснено.",
        status=request.status,
    ).render(lang)
    _reply(
        db,
        ctx,
        acc,
        f"{request.title}\n"
        f"{format_minor(request.estimated_amount_minor, request.currency)}\n{result}",
    )
    return {"n": "finance_created", "a": "finance_approved", "r": "finance_declined"}[action]
