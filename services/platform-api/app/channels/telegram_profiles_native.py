"""Read-only view of the verified private bot identity and its effective scope."""

from sqlalchemy import select

from app.core.context import resolve_tenant_context
from app.core.errors import AppError
from app.core.l10n import T
from app.core.models import Department, Organization
from app.core.permissions import Role
from app.core.telegram_bot import refresh_menu
from app.core.telegram_profile_grants import member_orgs, switching_enabled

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


def describe(db, acc, owner, locale):
    # Identity comes from the verified Telegram binding, never an argument, name
    # or contact address. This matches the private channel's one-org requirement.
    lines = [
        T("Account: {name}", "Обліковий запис: {name}", name=_label(owner.full_name)).render(locale)
    ]
    org_ids = member_orgs(db, acc)
    if len(org_ids) == 1:
        try:
            ctx = resolve_tenant_context(db, owner, org_ids[0])
        except AppError:
            org_ids = []
        else:
            return "\n".join(lines + _membership_lines(db, ctx, locale))
    if not org_ids:
        lines.append(T("No active organization.", "Немає активної організації.").render(locale))
        return "\n".join(lines)
    names = db.scalars(
        select(Organization.name)
        .where(Organization.id.in_(org_ids))
        .order_by(Organization.name, Organization.id)
        .limit(6)
    )
    listed = ", ".join(map(_label, names)) + ("…" if len(org_ids) > 6 else "")
    lines.append(
        T("No organization selected in Telegram.", "У Telegram не вибрано організацію.").render(
            locale
        )
    )
    lines.append(
        T("Your organizations: {names}", "Ваші організації: {names}", names=listed).render(locale)
    )
    return "\n".join(lines)


def _membership_lines(db, ctx, locale):
    home = ctx.membership.department_id
    departments = {scope for _, scope in ctx.assignments if scope is not None}
    if home is not None:
        departments.add(home)
    names = {
        department_id: _label(name)
        for department_id, name in db.execute(
            select(Department.id, Department.name).where(
                Department.organization_id == ctx.org_id, Department.id.in_(departments)
            )
        )
    }
    lines = [
        T("Organization: {name}", "Організація: {name}", name=_label(ctx.organization.name)).render(
            locale
        )
    ]
    if home in names:
        lines.append(T("Department: {name}", "Відділ: {name}", name=names[home]).render(locale))
    # Never make a department-limited role look organization-wide.
    restricted = T("department scope", "лише в межах відділу").render(locale)
    roles = [
        _ROLES[role].render(locale)
        + (f" ({names.get(scope, restricted)})" if scope is not None else "")
        for role, scope in sorted(ctx.assignments, key=lambda row: (row[0].value, str(row[1])))
    ]
    lines.append(
        T("Role: {roles}", "Роль: {roles}", roles="; ".join(roles)[:1300]).render(locale)
        if roles
        else T("No assigned business role.", "Бізнес-роль не призначено.").render(locale)
    )
    return lines


def profile_command(db, acc, owner, locale, command, arg):
    if (
        command not in COMMANDS
        or arg is not None
        or acc.user_id != owner.id
        or owner.status != "ACTIVE"
        or acc.blocked_at is not None
    ):
        return "ignored"
    text = describe(db, acc, owner, locale)
    if switching_enabled():
        text += "\n" + T(
            "Switch account or organization: /profiles",
            "Змінити обліковий запис або організацію: /profiles",
        ).render(locale)
    refresh_menu(db, acc, locale, T("{text}", "{text}", text=text))
    return "native_profile"
