"""Static permission and role catalog.

Roles and their permissions are code, reviewed and versioned like code. Only
role *assignments* live in the database. A future need for tenant-defined
custom roles would move ROLE_PERMISSIONS into tables (see ADR-0004).
"""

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
