"""Private Telegram expense requests and approval decisions.

The existing Telegram reply queue is the short-lived confirmation store. Its exact
human-readable text (including IDs, amount, currency and approval snapshot) is
authenticated; the compact callback contains no editable financial parameters. The
finance service remains the sole owner of all business mutations and policies.
"""

import hmac
import re
import secrets
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime
from functools import partial
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import modules, telegram
from app.core.clock import local_time, local_today
from app.core.context import TenantContext
from app.core.errors import AppError, Forbidden, NotFound
from app.core.l10n import T, resolve
from app.core.models import User
from app.core.money import format_minor, parse_major
from app.core.permissions import Perm, Role, role_permissions
from app.core.telegram_callbacks import (
    authorize,
    button,
    claim,
    organization_required,
    parse,
    private_context,
    reply,
    sign,
)
from app.core.telegram_models import TelegramAccount, TelegramMessage
from app.modules.finance import dimensions, service
from app.modules.finance.models import ExpenseRequest
from app.modules.finance.schemas import FinanceSettings, RequestCreate

TTL = 600
_BUTTON = re.compile(r"tf:([nar]):([A-Za-z0-9_-]{16}):([0-9]{1,10}):([a-f0-9]{24})")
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


def approvals_visible(db: Session, acc: TelegramAccount) -> bool:
    """Navigation only. Decisions still authorize the individual request and step."""
    owner = db.get(User, acc.user_id)
    if not owner or owner.status != "ACTIVE":
        return False
    try:
        ctx = private_context(db, acc, owner, "finance")
    except AppError:
        return False
    return ctx is not None and any(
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


def _sign(acc: TelegramAccount, ctx: TenantContext, payload: str, text: str) -> str:
    return sign("finance", acc, f"{ctx.org_id}:{payload}\n{text}", 24)


def _confirm(
    db: Session,
    acc: TelegramAccount,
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
    label = {
        "n": T("Create and submit request", "Створити й подати заявку"),
        "a": T("Confirm approval", "Підтвердити погодження"),
        "r": T("Confirm rejection", "Підтвердити відхилення"),
    }[action].render(locale)
    reply(db, ctx, acc, text, {"inline_keyboard": [[button(label, data)]]})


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
    acc: TelegramAccount,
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


def _find_request(db, ctx, code):
    try:
        return service.get_visible(db, ctx, uuid.UUID(code))
    except (NotFound, ValueError):
        raise InputHint(
            "No visible request with that ID. Use /finance_mine.",
            "Заявку з таким ID не знайдено серед доступних вам. Перевірте /finance_mine.",
        ) from None


_ROLES_UK = {
    "org_admin": "адміністратор",
    "finance_approver": "фінансовий погоджувач",
    "department_manager": "керівник відділу",
}
STEPS_PER_PAGE = 3
ROWS_PER_PAGE = 6


def _step_rows(ctx, step, lang):
    role = T(step.role, _ROLES_UK.get(step.role, step.role)).render(lang)
    rows = [f"{step.round}.{step.position} · {role} · {_state(step.status, lang)}"]
    if step.decided_at:
        rows.append(local_time(step.decided_at, ctx.organization.timezone))
    if step.comment:
        rows.append(_clip(step.comment, 240))
    return rows


def _status(db, ctx, acc, lang, arg):
    parts = (arg or "").split()
    if len(parts) not in (1, 2):
        raise InputHint(
            "Use /finance_status REQUEST-ID [page].",
            "Введіть /finance_status ID-заявки [сторінка].",
        )
    req = _find_request(db, ctx, parts[0])
    steps = service.steps_of(db, req)
    page = _page(parts[1] if len(parts) == 2 else None)
    if page > max(1, (len(steps) + STEPS_PER_PAGE - 1) // STEPS_PER_PAGE):
        raise ValueError("Invalid history page")
    rows = [_clip(req.title, 190), _label("Status", "Стан", _state(req.status, lang), lang)]
    requested = format_minor(req.estimated_amount_minor, req.currency)
    rows.append(_label("Requested", "Запитана сума", requested, lang))
    if req.description:
        rows.append(_label("Description", "Опис", _clip(req.description, 300), lang))
    if req.approved_amount_minor is not None:
        approved = format_minor(req.approved_amount_minor, req.currency)
        rows.append(_label("Approved", "Погоджена сума", approved, lang))
    if req.status_reason:
        rows.append(_label("Reason", "Причина", _clip(req.status_reason, 200), lang))
    rows.append(T("Approval history", "Історія погодження").render(lang))
    for step in steps[(page - 1) * STEPS_PER_PAGE : page * STEPS_PER_PAGE]:
        rows.extend(_step_rows(ctx, step, lang))
    if not steps:
        rows.append(T("No approval steps yet.", "Кроків погодження ще немає.").render(lang))
    if page * STEPS_PER_PAGE < len(steps):
        rows.append(f"/finance_status {req.id} {page + 1}")
    reply(db, ctx, acc, "\n".join(rows))
    return "native_finance_status"


# Each list answers (title, rows of this page, number of all rows).


def _list_mine(db, ctx, lang, offset):
    records, total = service.list_requests(db, ctx, mine=True, limit=ROWS_PER_PAGE, offset=offset)
    rows = [
        f"{_clip(r.title, 110)} · {_state(r.status, lang)} · "
        f"{format_minor(r.estimated_amount_minor, r.currency)}\n/finance_status {r.id}"
        for r in records
    ]
    return T("Your expense requests", "Ваші заявки на витрати"), rows, total


def _list_budgets(db, ctx, lang, offset):
    try:
        records = service.list_budgets(db, ctx)
    except Forbidden:
        raise InputHint(
            "Your role cannot view budget limits in this organization.",
            "Ваша роль не має доступу до бюджетних лімітів цієї організації.",
        ) from None
    rows = [
        f"{_clip(b.name, 110)}: {format_minor(b.limit_minor, b.currency)} · "
        f"{b.period_start.isoformat()} – < {b.period_end.isoformat()}"
        for b in records[offset : offset + ROWS_PER_PAGE]
    ]
    title = T(
        "Visible budget limits (not balances). Matching limits apply automatically.",
        "Доступні бюджетні ліміти (не залишки). Відповідні ліміти діють автоматично.",
    )
    return title, rows, len(records)


def _list_centers(db, ctx, lang, offset):
    ctx.require(Perm.FINANCE_CREATE_REQUEST)
    records = dimensions.list_cost_centers(db, ctx)
    rows = [f"{c.code}: {_clip(c.name, 130)}" for c in records[offset : offset + ROWS_PER_PAGE]]
    title = T("Active cost centers (use the code)", "Активні центри витрат (вкажіть код)")
    return title, rows, len(records)


def _list_categories(db, ctx, lang, offset):
    ctx.require(Perm.FINANCE_CREATE_REQUEST)
    records = service.list_categories(db, ctx)
    rows = [f"{_clip(c.name, 120)} · {c.id}" for c in records[offset : offset + ROWS_PER_PAGE]]
    title = T(
        "Active expense categories (use a name or ID)",
        "Активні категорії витрат (назва або ID)",
    )
    return title, rows, len(records)


_LISTS = {
    "finance_mine": _list_mine,
    "finance_budgets": _list_budgets,
    "finance_centers": _list_centers,
    "finance_categories": _list_categories,
}


def _show_list(db, ctx, acc, lang, arg, *, command):
    page = _page(arg)
    offset = (page - 1) * ROWS_PER_PAGE
    title, entries, total = _LISTS[command](db, ctx, lang, offset)
    rows = [title.render(lang), *entries]
    if not entries:
        rows.append(T("No entries on this page.", "На цій сторінці немає записів.").render(lang))
    if offset + ROWS_PER_PAGE < total:
        rows.append(f"/{command} {page + 1}")
    if command == "finance_categories":
        rows.append(_HELP.render(lang))
    reply(db, ctx, acc, "\n".join(rows))
    return "native_" + command


def _overview(db, ctx, acc, lang, arg):
    if arg:
        raise ValueError("unexpected arguments")
    requests, _ = service.list_requests(db, ctx, mine=True, limit=8)
    if not requests:
        text = T("No personal requests.", "Немає особистих фінансових заявок.")
        reply(db, ctx, acc, text.render(lang))
    for request in requests:
        amount = format_minor(request.estimated_amount_minor, request.currency)
        card = f"{_clip(request.title, 200)}\n{amount}\n{_state(request.status, lang)}"
        reply(db, ctx, acc, card, telegram.mini_app_markup(lang))
    return "native_finance"


def _offer_request(db, ctx, acc, lang, arg, *, detailed):
    body = _request_input(db, ctx, arg, detailed=detailed)
    text, _, _ = _create_snapshot(db, ctx, body, lang)
    _confirm(db, acc, ctx, lang, "n", text)
    return "finance_confirmation"


def _approval_queue(db, ctx, acc, lang, arg):
    if arg:
        raise ValueError("unexpected arguments")
    requests, _ = service.list_requests(db, ctx, awaiting_my_approval=True, limit=8)
    if not requests:
        text = T("No pending requests.", "Немає заявок на погодження.")
        reply(db, ctx, acc, text.render(lang))
    for request in requests:
        try:
            _offer_decision(db, acc, ctx, lang, request, "a")
        except (AppError, ValueError):
            reply(db, ctx, acc, _ERROR.render(lang), telegram.mini_app_markup(lang))
            continue
        hint = T(
            "To reject this request with a reason: /finance_reject {id} | Reason",
            "Щоб відхилити заявку з причиною: /finance_reject {id} | Причина",
            id=request.id,
        )
        reply(db, ctx, acc, hint.render(lang))
    return "native_approvals"


def _offer_one_decision(db, ctx, acc, lang, arg, *, action):
    if not arg:
        raise ValueError("request ID required")
    raw_id, reason = arg.strip(), ""
    if action == "r":
        raw_id, reason = map(str.strip, arg.split("|", 1))
        reason = _single(reason, 500)
    request = service.get_visible(db, ctx, uuid.UUID(raw_id))
    _offer_decision(db, acc, ctx, lang, request, action, reason)
    return "finance_confirmation"


COMMANDS: dict[str, Callable[..., str]] = {
    "finance_chat": _overview,
    "finance_status": _status,
    "finance_new": partial(_offer_request, detailed=False),
    "finance_new_details": partial(_offer_request, detailed=True),
    "finance_approve": partial(_offer_one_decision, action="a"),
    "finance_reject": partial(_offer_one_decision, action="r"),
    "approvals_chat": _approval_queue,
    **{name: partial(_show_list, command=name) for name in _LISTS},
}
# Commands whose usage text is a better answer to wrong input than a general refusal.
_EXPLAINED = ("finance_new", "finance_new_details", "finance_categories")


def finance_command(
    db: Session,
    acc: TelegramAccount,
    owner: User,
    locale: str | None,
    command: str,
    arg: str | None,
) -> str:
    """Dispatcher must call only for a verified, private linked account message."""
    handler = COMMANDS.get(command)
    if (
        handler is None
        or owner.status != "ACTIVE"
        or acc.blocked_at is not None
        or owner.id != acc.user_id
    ):
        return "ignored"
    lang = resolve(locale, owner.locale)
    ctx = private_context(db, acc, owner, "finance")
    if ctx is None:
        return organization_required(db, acc, lang)
    try:
        return handler(db, ctx, acc, lang, arg)
    except InputHint as exc:
        reply(db, ctx, acc, exc.message.render(lang))
    except (AppError, ValueError):
        text = _HELP if command in _EXPLAINED else _ERROR
        reply(db, ctx, acc, text.render(lang), telegram.mini_app_markup(lang))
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


def _confirmed_text(db: Session, tg_id: int, ctx: TenantContext, data: str) -> str | None:
    """The text of the one queued reply that carries this button. The nonce makes it
    unique; anything else fails closed."""
    texts = db.scalars(
        select(TelegramMessage.text)
        .where(
            TelegramMessage.kind == "REPLY",
            TelegramMessage.chat_id == tg_id,
            TelegramMessage.user_id == ctx.user_id,
            TelegramMessage.organization_id == ctx.org_id,
            TelegramMessage.status.in_(("PENDING", "SENT")),
            TelegramMessage.reply_markup.contains({"inline_keyboard": [[{"callback_data": data}]]}),
        )
        .limit(2)
    ).all()
    return texts[0] if len(texts) == 1 else None


def finance_callback(db: Session, callback: dict[str, Any]) -> str:
    pressed = parse(callback)
    match = _BUTTON.fullmatch(pressed.data) if pressed is not None else None
    if pressed is None or match is None:
        return "ignored"
    action, _, raw_expires, signature = match.groups()
    expires, now = int(raw_expires), int(datetime.now(UTC).timestamp())
    if not now <= expires <= now + TTL:
        return "callback_expired"
    click = authorize(db, pressed, "finance")
    if click is None:
        return "ignored"
    acc, ctx, lang = click.account, click.ctx, click.locale
    text = _confirmed_text(db, pressed.tg_id, ctx, pressed.data)
    if text is None or not hmac.compare_digest(
        signature, _sign(acc, ctx, pressed.data.rpartition(":")[0], text)
    ):
        return "ignored"
    if not claim(db, "telegram-finance:" + pressed.data, expires):
        return "callback_replayed"
    try:
        with db.begin_nested():
            request = (
                _confirm_create(db, ctx, text)
                if action == "n"
                else _confirm_decision(db, ctx, action, text)
            )
    except (AppError, ValueError):
        reply(db, ctx, acc, _ERROR.render(lang), telegram.mini_app_markup(lang))
        return "finance_rejected"
    result = T(
        "Expense request updated: {status}. No payment was executed.",
        "Фінансову заявку оновлено: {status}. Оплату не здійснено.",
        status=_state(request.status, lang),
    ).render(lang)
    amount = format_minor(request.estimated_amount_minor, request.currency)
    reply(db, ctx, acc, f"{request.title}\n{amount}\n{result}")
    return {"n": "finance_created", "a": "finance_approved", "r": "finance_declined"}[action]
