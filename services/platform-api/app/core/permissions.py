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


class Role(StrEnum):
    ORG_ADMIN = "org_admin"
    DEPARTMENT_MANAGER = "department_manager"
    EVENT_ORGANIZER = "event_organizer"  # "HR Manager / Event Organizer"
    OFFICE_MANAGER = "office_manager"
    EMPLOYEE = "employee"


# Roles that are meaningful only with a department scope.
DEPARTMENT_SCOPED_ROLES = {Role.DEPARTMENT_MANAGER}

_EMPLOYEE = {Perm.EVENTS_CREATE, Perm.BOOKINGS_CREATE}

ROLE_PERMISSIONS: dict[Role, frozenset[Perm]] = {
    Role.ORG_ADMIN: frozenset(Perm),
    Role.DEPARTMENT_MANAGER: frozenset(
        _EMPLOYEE | {Perm.EVENTS_VIEW_DEPARTMENT, Perm.EVENTS_APPROVE, Perm.EVENTS_PUBLISH}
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
        }
    ),
    Role.OFFICE_MANAGER: frozenset(_EMPLOYEE | {Perm.BOOKINGS_MANAGE_RESOURCES}),
    Role.EMPLOYEE: frozenset(_EMPLOYEE),
}
