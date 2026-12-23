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
from app.core.errors import AppError, Forbidden, NotFound
from app.core.l10n import T, resolve
from app.core.models import User
from app.core.money import format_minor, parse_major
from app.core.permissions import Perm, Role, role_permissions
from app.core.telegram_profile_grants import lookup as _profile_lookup
from app.core.telegram_profile_grants import signature_scope
from app.modules.finance import dimensions, service
from app.modules.finance.models import ExpenseRequest
from app.modules.finance.schemas import FinanceSettings, RequestCreate

TTL = 600
COMMANDS = frozenset(
    {
        "finance_categories",
        "finance_centers",
        "finance_budgets",
        "finance_mine",
        "finance_status",
        "finance_new",
        "finance_new_details",
        "finance_approve",
        "finance_reject",
        "approvals_chat",
    }
)
_HELP = T(
    "Use /finance_categories, /finance_new 125.50 UAH | Category | YYYY-MM-DD | Title, "
    "/finance_approve REQUEST-ID or /finance_reject REQUEST-ID | Reason. "
    "Optional description and cost center: /finance_new_details "
    "125.50 UAH | Category | YYYY-MM-DD | Title | Description | CenterCode. "
    "Leave optional fields blank. /finance_centers, /finance_mine, /finance_status REQUEST-ID, "
    "/finance_budgets (authorized readers). No payment is made.",
    "Команди: /finance_categories, /finance_new 125.50 UAH | Категорія | РРРР-ММ-ДД | Назва, "
    "/finance_approve ID-ЗАЯВКИ або /finance_reject ID-ЗАЯВКИ | Причина. "
    "Опис та центр витрат: /finance_new_details "
    "125.50 UAH | Категорія | РРРР-ММ-ДД | Назва | Опис | КодЦентру. "
    "Необов’язкові поля можна залишити порожніми. /finance_centers, /finance_mine, "
    "/finance_status ID-заявки, /finance_budgets (за правами доступу). Це не платіж.",
)
_ERROR = T(
    "This expense action could not be completed. Check the current request, permissions "
    "and approval policy in OfficeFlow.",
    "Фінансову дію не виконано. Перевірте актуальну заявку, дозволи й "
    "політику погодження в OfficeFlow.",
)


class InputHint(ValueError):
    def __init__(self, en, uk):
        super().__init__(en)
        self.message = T(en, uk)


def approvals_visible(db: Session, acc: telegram.TelegramAccount) -> bool:
    """Navigation only. Decisions still authorize the individual request and step."""
    owner = db.get(User, acc.user_id)
    if not owner or owner.status != "ACTIVE":
        return False
    try:
        ctx = _context(db, owner, "finance")
    except AppError:
        return False
    if ctx is None:
        return False
    return any(
        Perm.FINANCE_APPROVE.value in role_permissions(Role(a.role))
        for a in service.authorities(db, ctx)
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
    prefix = (
        f"officeflow:telegram-finance:v1:{signature_scope(acc)}:"
        f"{acc.telegram_user_id}:{ctx.org_id}:"
    )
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


def _request_input(
    db: Session, ctx: TenantContext, arg: str | None, *, detailed=False
) -> RequestCreate:
    ctx.require(Perm.FINANCE_CREATE_REQUEST)
    if not arg or len(arg) > (1450 if detailed else 450):
        raise ValueError("invalid arguments")
    description, center = "", None
    if detailed:
        fields = [v.strip() for v in arg.split("|")]
        if len(fields) != 6:
            raise ValueError("expected six fields")
        raw, category, expected, title, details, code = fields
        description = _single(details, 500, allow_empty=True)
        if code:
            matches = [c for c in dimensions.list_cost_centers(db, ctx) if c.code == code]
            if len(matches) != 1:
                raise InputHint(
                    "Unknown active cost center. Use /finance_centers.",
                    "Невідомий активний центр витрат. Перевірте /finance_centers.",
                )
            center = matches[0].id
    else:
        raw, category, expected, title = map(str.strip, arg.split("|", 3))
    minor, cur = _amount(raw, ctx)
    title = _single(title, 200)
    category = _single(category, 120)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", expected):
        raise ValueError("expected date")
    expected_on = date.fromisoformat(expected)
    if expected_on < local_today(ctx.organization.timezone):
        raise ValueError("purchase date is in the past")
    matches = [
        c for c in service.list_categories(db, ctx) if c.name == category or str(c.id) == category
    ]
    if len(matches) != 1:
        raise InputHint(
            "Unknown active category. Use /finance_categories.",
            "Невідома активна категорія. Перевірте /finance_categories.",
        )
    return RequestCreate(
        title=title,
        description=description,
        cost_center_id=center,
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
        description=body.description,
        cost_center_id=body.cost_center_id,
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
    if body.description or body.cost_center_id:
        center = (
            dimensions.require_cost_center(db, ctx.org_id, body.cost_center_id)
            if body.cost_center_id
            else None
        )
        text += "\n" + "\n".join(
            [
                _label(
                    "Description", "Опис", _single(body.description, 500, allow_empty=True), locale
                ),
                _label(
                    "Cost center",
                    "Центр витрат",
                    f"{center.code} / {_single(center.name, 200)}" if center else "-",
                    locale,
                ),
                _label("Cost center ID", "ID центру витрат", body.cost_center_id or "-", locale),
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
            *(
                [_label("Cost center ID", "ID центру витрат", request.cost_center_id, locale)]
                if request.cost_center_id
                else []
            ),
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


_STATES = {
    "DRAFT": "Чернетка",
    "PENDING_APPROVAL": "На погодженні",
    "IN_REVIEW": "На розгляді",
    "PARTIALLY_APPROVED": "Частково погоджено",
    "APPROVED": "Погоджено",
    "REJECTED": "Відхилено",
    "CANCELLED": "Скасовано",
    "COMPLETED": "Завершено",
    "WAITING": "Очікує черги",
    "PENDING": "Очікує рішення",
    "SKIPPED": "Пропущено",
    "EXPIRED": "Строк минув",
}


def _state(raw, lang):
    return T(raw.replace("_", " ").capitalize(), _STATES.get(raw, raw)).render(lang)


def _clip(v, n):
    value = " ".join((v or "").split())
    return value if len(value) <= n else value[: n - 1] + "…"


def _page(raw):
    page = int(raw or "1")
    if not 1 <= page <= 100000:
        raise ValueError("Invalid page")
    return page


def _read_finance(db, ctx, acc, lang, command, arg):
    if command == "finance_status":
        parts = (arg or "").split()
        if len(parts) not in (1, 2):
            raise InputHint(
                "Use /finance_status REQUEST-ID [page].",
                "Введіть /finance_status ID-заявки [сторінка].",
            )
        try:
            req = service.get_visible(db, ctx, uuid.UUID(parts[0]))
        except (NotFound, ValueError):
            raise InputHint(
                "No visible request with that ID. Use /finance_mine.",
                "Заявку з таким ID не знайдено серед доступних вам. Перевірте /finance_mine.",
            ) from None
        steps = service.steps_of(db, req)
        page = _page(parts[1] if len(parts) == 2 else None)
        count = 3
        if page > max(1, (len(steps) + count - 1) // count):
            raise ValueError("Invalid history page")
        rows = [
            _clip(req.title, 190),
            _label("Status", "Стан", _state(req.status, lang), lang),
            _label(
                "Requested",
                "Запитана сума",
                format_minor(req.estimated_amount_minor, req.currency),
                lang,
            ),
        ]
        if req.description:
            rows.append(_label("Description", "Опис", _clip(req.description, 300), lang))
        if req.approved_amount_minor is not None:
            rows.append(
                _label(
                    "Approved",
                    "Погоджена сума",
                    format_minor(req.approved_amount_minor, req.currency),
                    lang,
                )
            )
        if req.status_reason:
            rows.append(_label("Reason", "Причина", _clip(req.status_reason, 200), lang))
        rows.append(T("Approval history", "Історія погодження").render(lang))
        for step in steps[(page - 1) * count : page * count]:
            role = T(
                step.role,
                {
                    "org_admin": "адміністратор",
                    "finance_approver": "фінансовий погоджувач",
                    "department_manager": "керівник відділу",
                }.get(step.role, step.role),
            ).render(lang)
            rows.append(f"{step.round}.{step.position} · {role} · {_state(step.status, lang)}")
            if step.decided_at:
                rows.append(step.decided_at.isoformat(timespec="minutes"))
            if step.comment:
                rows.append(_clip(step.comment, 240))
        if not steps:
            rows.append(T("No approval steps yet.", "Кроків погодження ще немає.").render(lang))
        if page * count < len(steps):
            rows.append(f"/finance_status {req.id} {page + 1}")
        _reply(db, ctx, acc, "\n".join(rows))
        return "native_finance_status"

    page = _page(arg)
    count = 6
    offset = (page - 1) * count
    if command == "finance_mine":
        records, total = service.list_requests(db, ctx, mine=True, limit=count, offset=offset)
        rows = [T("Your expense requests", "Ваші заявки на витрати").render(lang)]
        rows.extend(
            f"{_clip(r.title, 110)} · {_state(r.status, lang)} · "
            f"{format_minor(r.estimated_amount_minor, r.currency)}\n/finance_status {r.id}"
            for r in records
        )
    elif command == "finance_budgets":
        try:
            records = service.list_budgets(db, ctx)
        except Forbidden:
            raise InputHint(
                "Your role cannot view budget limits in this organization.",
                "Ваша роль не має доступу до бюджетних лімітів цієї організації.",
            ) from None
        total = len(records)
        rows = [
            T(
                "Visible budget limits (not balances). Matching limits apply automatically.",
                "Доступні бюджетні ліміти (не залишки). Відповідні ліміти діють автоматично.",
            ).render(lang)
        ]
        rows.extend(
            f"{_clip(b.name, 110)}: {format_minor(b.limit_minor, b.currency)} · "
            f"{b.period_start.isoformat()} – < {b.period_end.isoformat()}"
            for b in records[offset : offset + count]
        )
    else:
        ctx.require(Perm.FINANCE_CREATE_REQUEST)
        if command == "finance_centers":
            records = dimensions.list_cost_centers(db, ctx)
            rows = [
                T(
                    "Active cost centers (use the code)", "Активні центри витрат (вкажіть код)"
                ).render(lang)
            ]
            rows.extend(f"{c.code}: {_clip(c.name, 130)}" for c in records[offset : offset + count])
        else:
            records = service.list_categories(db, ctx)
            rows = [
                T(
                    "Active expense categories (use a name or ID)",
                    "Активні категорії витрат (назва або ID)",
                ).render(lang)
            ]
            rows.extend(f"{_clip(c.name, 120)} · {c.id}" for c in records[offset : offset + count])
        total = len(records)
    if len(rows) == 1:
        rows.append(T("No entries on this page.", "На цій сторінці немає записів.").render(lang))
    if offset + count < total:
        rows.append(f"/{command} {page + 1}")
    if command == "finance_categories":
        rows.append(_HELP.render(lang))
    _reply(db, ctx, acc, "\n".join(rows))
    return "native_" + command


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
        if command in (
            "finance_status",
            "finance_mine",
            "finance_centers",
            "finance_categories",
            "finance_budgets",
        ):
            return _read_finance(db, ctx, acc, lang, command, arg)
        if command in ("finance_new", "finance_new_details"):
            body = _request_input(db, ctx, arg, detailed=command == "finance_new_details")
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
    except InputHint as exc:
        _reply(db, ctx, acc, exc.message.render(lang))
        return "finance_input_rejected"
    except (AppError, ValueError):
        _reply(
            db,
            ctx,
            acc,
            _HELP.render(lang)
            if command in ("finance_new", "finance_new_details", "finance_categories")
            else _ERROR.render(lang),
            telegram.mini_app_markup(lang),
        )
        return "finance_input_rejected"


def _confirm_create(db: Session, ctx: TenantContext, text: str):
    values = _values(text, len(text.splitlines()) - 1)
    if len(values) not in (8, 11):
        raise ValueError("Unknown request snapshot")
    title, amount, _, category_id, expected, dept, _, _ = values[:8]
    description, _, center_id = values[8:] if len(values) == 11 else ("", "", "-")
    minor, currency = _amount(amount, ctx)
    body = RequestCreate(
        title=_single(title, 200),
        description=_single(description, 500, allow_empty=True),
        cost_center_id=uuid.UUID(center_id) if center_id != "-" else None,
        category_id=uuid.UUID(category_id),
        department_id=uuid.UUID(dept) if dept != "-" else None,
        currency=currency,
        estimated_amount_minor=minor,
        expected_on=date.fromisoformat(expected),
    )
    # Keep the confirmed dimensions stable until the normal create/submit commits.
    category = service.get_active_category(db, ctx.org_id, body.category_id)
    db.refresh(category, with_for_update={"read": True})
    if body.cost_center_id:
        center = dimensions.require_cost_center(db, ctx.org_id, body.cost_center_id)
        db.refresh(center, with_for_update={"read": True})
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
    values = _values(text, len(text.splitlines()) - 1)
    if len(values) not in (16, 17):
        raise ValueError("Unknown approval snapshot")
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
    acc = _profile_lookup(db, tg_id)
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
