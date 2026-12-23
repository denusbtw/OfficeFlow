"""Read-only view of the verified private bot identity and its effective scope."""

from sqlalchemy import select

from app.core import telegram
from app.core.context import resolve_tenant_context
from app.core.errors import AppError
from app.core.l10n import T
from app.core.models import Department, Membership, Organization
from app.core.permissions import Role

COMMANDS = ("profile", "profiles", "whoami")
_ROLES = {
    Role.ORG_ADMIN: T("Organization administrator", "Адміністратор організації"),
    Role.DEPARTMENT_MANAGER: T("Department manager", "Керівник відділу"),
    Role.EVENT_ORGANIZER: T("Event organizer", "Організатор подій"),
    Role.OFFICE_MANAGER: T("Office manager", "Офіс-менеджер"),
    Role.FINANCE_APPROVER: T("Finance approver", "Погоджувач фінансових заявок"),
    Role.EMPLOYEE: T("Employee", "Працівник"),
}


def _label(value: str) -> str:
    return " ".join(value.split())[:150]


def describe(db, owner, locale):
    # Identity comes from the verified Telegram binding, never an argument, name
    # or contact address. This matches the private channel's one-org requirement.
    stmt = (
        select(Organization.id, Organization.name)
        .join(Membership, Membership.organization_id == Organization.id)
        .where(
            Membership.user_id == owner.id,
            Membership.status == "ACTIVE",
            Membership.kind == "MEMBER",
            Organization.status == "ACTIVE",
        )
        .order_by(Organization.name, Organization.id)
    )
    from app.core.telegram_profile_grants import Scope

    active = db.scalar(
        select(Scope)
        .join(telegram.TelegramAccount, telegram.TelegramAccount.id == Scope.account_id)
        .where(telegram.TelegramAccount.user_id == owner.id)
    )
    if active and (active.epoch or active.organization_id):
        stmt = stmt.where(Organization.id == active.organization_id)
    orgs = db.execute(stmt.limit(7)).all()
    lines = [
        T("Account: {name}", "Обліковий запис: {name}", name=_label(owner.full_name)).render(locale)
    ]
    if not orgs:
        lines.append(T("No active organization.", "Немає активної організації.").render(locale))
    elif len(orgs) > 1:
        lines.append(
            T("No organization selected in Telegram.", "У Telegram не вибрано організацію.").render(
                locale
            )
        )
        names = ", ".join(_label(row.name) for row in orgs[:6]) + ("…" if len(orgs) > 6 else "")
        lines.append(
            T("Your organizations: {names}", "Ваші організації: {names}", names=names).render(
                locale
            )
        )
    else:
        try:
            ctx = resolve_tenant_context(db, owner, orgs[0].id)
        except AppError:
            lines.append(T("No active organization.", "Немає активної організації.").render(locale))
            return "\n".join(lines)
        lines.append(
            T(
                "Organization: {name}", "Організація: {name}", name=_label(ctx.organization.name)
            ).render(locale)
        )
        departments = {scope for _, scope in ctx.assignments if scope is not None}
        if ctx.membership.department_id is not None:
            departments.add(ctx.membership.department_id)
        names = (
            dict(
                db.execute(
                    select(Department.id, Department.name).where(
                        Department.organization_id == ctx.org_id, Department.id.in_(departments)
                    )
                ).all()
            )
            if departments
            else {}
        )
        if ctx.membership.department_id in names:
            lines.append(
                T(
                    "Department: {name}",
                    "Відділ: {name}",
                    name=_label(names[ctx.membership.department_id]),
                ).render(locale)
            )
        roles = []
        for role, scope in sorted(ctx.assignments, key=lambda row: (row[0].value, str(row[1]))):
            label = _ROLES[role].render(locale)
            if scope is not None:
                # Never make a department-limited role look organization-wide.
                restricted = T("department scope", "лише в межах відділу").render(locale)
                label += " (" + (_label(names[scope]) if scope in names else restricted) + ")"
            roles.append(label)
        if roles:
            lines.append(
                T("Role: {roles}", "Роль: {roles}", roles="; ".join(roles)[:1300]).render(locale)
            )
        else:
            lines.append(
                T("No assigned business role.", "Бізнес-роль не призначено.").render(locale)
            )
    return "\n".join(lines)


def profile_command(db, acc, owner, locale, command, arg):
    if (
        command not in COMMANDS
        or arg is not None
        or acc.user_id != owner.id
        or owner.status != "ACTIVE"
        or acc.blocked_at is not None
    ):
        return "ignored"
    text = describe(db, owner, locale)
    from app.core.telegram_profile_grants import switching_enabled

    if switching_enabled():
        text += "\n" + T(
            "Switch account or organization: /profiles",
            "Змінити обліковий запис або організацію: /profiles",
        ).render(locale)
    telegram._refresh_menu(db, acc, locale, T("{text}", "{text}", text=text))
    return "native_profile"
