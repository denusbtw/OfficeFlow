"""Static + module-extensible permission and role catalog.

Built-in roles and core permissions are code, reviewed and versioned like code.
External/plugin modules can register additional string permissions and default
role grants via `register_module_permissions()` without modifying Core.
Only role *assignments* live in the database (see ADR-0004).
"""

from collections.abc import Iterable
from enum import StrEnum


class Perm(StrEnum):
    ORGANIZATION_MANAGE = "organization.manage"
    USERS_INVITE = "users.invite"
    USERS_ASSIGN_ROLES = "users.assign_roles"
    MODULES_CONFIGURE = "modules.configure"
    EVENTS_CREATE = "events.create"
    EVENTS_UPDATE = "events.update"  # edit/submit events organised by someone else
    EVENTS_PUBLISH = "events.publish"
    EVENTS_CANCEL = "events.cancel"  # cancel events organised by someone else
    EVENTS_APPROVE = "events.approve"
    EVENTS_VIEW_DEPARTMENT = "events.view_department"
    EVENTS_VIEW_ORGANIZATION = "events.view_organization"
    EVENTS_MANAGE_TEMPLATES = "events.manage_templates"
    BOOKINGS_CREATE = "bookings.create"
    BOOKINGS_MANAGE_RESOURCES = "bookings.manage_resources"
    FINANCE_CREATE_REQUEST = "finance.create_request"
    # Marks a role as usable in an approval-policy step. Who approves a given
    # request is decided by the policy, not by this permission alone.
    FINANCE_APPROVE = "finance.approve"
    FINANCE_VIEW_REPORTS = "finance.view_reports"
    FINANCE_MANAGE_POLICIES = "finance.manage_policies"
    OUTBOX_OPERATE = "outbox.operate"
    WEBHOOKS_MANAGE = "integrations.manage_webhooks"
    API_TOKENS_MANAGE = "integrations.manage_api_tokens"
    CALENDARS_MANAGE = "integrations.manage_calendars"
    TELEGRAM_MANAGE = "integrations.manage_telegram"
    FOOD_CREATE_SESSION = "food.create_session"
    FOOD_MANAGE_SESSION = "food.manage_session"  # act on sessions organised by others
    FOOD_MANAGE_VENDORS = "food.manage_vendors"
    # AI service (slice 13). The AI service enforces these; every action it takes
    # on the user's behalf is re-authorized here with the user's own session.
    KNOWLEDGE_UPLOAD = "knowledge.upload"
    KNOWLEDGE_MANAGE_ACL = "knowledge.manage_acl"
    AI_USE_TOOLS = "ai.use_tools"


class Role(StrEnum):
    ORG_ADMIN = "org_admin"
    DEPARTMENT_MANAGER = "department_manager"
    EVENT_ORGANIZER = "event_organizer"  # "HR Manager / Event Organizer"
    OFFICE_MANAGER = "office_manager"
    FINANCE_APPROVER = "finance_approver"
    EMPLOYEE = "employee"


# Roles that are meaningful only with a department scope.
DEPARTMENT_SCOPED_ROLES = {Role.DEPARTMENT_MANAGER}
# Roles that must NEVER carry a department scope.
ORG_WIDE_ROLES = frozenset(Role) - DEPARTMENT_SCOPED_ROLES

_EMPLOYEE = {
    Perm.EVENTS_CREATE,
    Perm.BOOKINGS_CREATE,
    Perm.FINANCE_CREATE_REQUEST,
    Perm.AI_USE_TOOLS,
}

ROLE_PERMISSIONS: dict[Role, frozenset[Perm]] = {
    Role.ORG_ADMIN: frozenset(Perm),
    Role.DEPARTMENT_MANAGER: frozenset(
        _EMPLOYEE
        | {
            Perm.EVENTS_VIEW_DEPARTMENT,
            Perm.EVENTS_APPROVE,
            Perm.EVENTS_PUBLISH,
            Perm.FINANCE_APPROVE,
            Perm.FINANCE_VIEW_REPORTS,
            Perm.FOOD_CREATE_SESSION,
        }
    ),
    Role.EVENT_ORGANIZER: frozenset(
        _EMPLOYEE
        | {
            Perm.EVENTS_UPDATE,
            Perm.EVENTS_PUBLISH,
            Perm.EVENTS_CANCEL,
            Perm.EVENTS_APPROVE,
            Perm.EVENTS_VIEW_ORGANIZATION,
            Perm.EVENTS_MANAGE_TEMPLATES,
            Perm.FOOD_CREATE_SESSION,
            Perm.KNOWLEDGE_UPLOAD,
        }
    ),
    Role.OFFICE_MANAGER: frozenset(
        _EMPLOYEE
        | {
            Perm.BOOKINGS_MANAGE_RESOURCES,
            Perm.FOOD_CREATE_SESSION,
            Perm.FOOD_MANAGE_SESSION,
            Perm.FOOD_MANAGE_VENDORS,
            Perm.KNOWLEDGE_UPLOAD,
        }
    ),
    Role.FINANCE_APPROVER: frozenset(
        _EMPLOYEE | {Perm.FINANCE_APPROVE, Perm.FINANCE_VIEW_REPORTS, Perm.FINANCE_MANAGE_POLICIES}
    ),
    Role.EMPLOYEE: frozenset(_EMPLOYEE),
}

# Dynamic registries populated by registered modules (no edits to Perm needed).
_MODULE_PERMISSIONS: dict[str, frozenset[str]] = {}
_MODULE_ROLE_GRANTS: dict[str, dict[Role, frozenset[str]]] = {}
_MODULE_FORBIDDEN_TOKEN_SCOPES: dict[str, frozenset[str]] = {}


def perm_name(perm: Perm | str) -> str:
    return perm.value if isinstance(perm, Perm) else str(perm)


def register_module_permissions(
    module_id: str,
    permissions: Iterable[Perm | str],
    default_role_grants: dict[Role, frozenset[str]] | None = None,
    forbidden_token_scopes: Iterable[Perm | str] | None = None,
) -> None:
    perms = frozenset(perm_name(p) for p in permissions)
    _MODULE_PERMISSIONS[module_id] = perms
    if default_role_grants:
        _MODULE_ROLE_GRANTS[module_id] = {
            role: frozenset(perm_name(p) for p in ps) for role, ps in default_role_grants.items()
        }
    else:
        _MODULE_ROLE_GRANTS.pop(module_id, None)
    if forbidden_token_scopes:
        _MODULE_FORBIDDEN_TOKEN_SCOPES[module_id] = frozenset(
            perm_name(p) for p in forbidden_token_scopes
        )
    else:
        _MODULE_FORBIDDEN_TOKEN_SCOPES.pop(module_id, None)


def unregister_module_permissions(module_id: str) -> None:
    _MODULE_PERMISSIONS.pop(module_id, None)
    _MODULE_ROLE_GRANTS.pop(module_id, None)
    _MODULE_FORBIDDEN_TOKEN_SCOPES.pop(module_id, None)


def all_permissions() -> frozenset[str]:
    base = {p.value for p in Perm}
    for perms in _MODULE_PERMISSIONS.values():
        base |= perms
    return frozenset(base)


def role_permissions(role: Role) -> frozenset[str]:
    perms = {p.value for p in ROLE_PERMISSIONS[role]}
    if role == Role.ORG_ADMIN:
        for mod_perms in _MODULE_PERMISSIONS.values():
            perms |= mod_perms
    for grants in _MODULE_ROLE_GRANTS.values():
        if role in grants:
            perms |= grants[role]
    return frozenset(perms)


def extra_forbidden_token_scopes() -> frozenset[str]:
    out: set[str] = set()
    for scopes in _MODULE_FORBIDDEN_TOKEN_SCOPES.values():
        out |= scopes
    return frozenset(out)
