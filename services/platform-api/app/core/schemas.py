import uuid
from datetime import datetime
from typing import Annotated, Generic, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Query
from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field

from app.core.module_contracts import AiTool, FrontendRoute
from app.core.permissions import Role

T = TypeVar("T")


class Strict(BaseModel):
    """Input models reject unknown fields: protection against mass assignment."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


def _tz(v: str) -> str:
    try:
        ZoneInfo(v)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("Unknown IANA time zone") from None
    return v


TimeZoneName = Annotated[str, Field(max_length=64), AfterValidator(_tz)]


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int


class PageParams(BaseModel):
    limit: int = Field(50, ge=1, le=200)
    offset: int = Field(0, ge=0, le=100_000)


def page_params(
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> PageParams:
    return PageParams(limit=limit, offset=offset)


# ------------------------------------------------------------------ identity


class SignupIn(Strict):
    email: EmailStr
    password: str = Field(min_length=12, max_length=256)
    full_name: str = Field(min_length=1, max_length=200)


class PasswordChangeIn(Strict):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)


class PasswordResetIn(Strict):
    email: EmailStr


class PasswordResetConfirmIn(Strict):
    token: str = Field(min_length=20, max_length=100)
    new_password: str = Field(min_length=12, max_length=256)


class LoginIn(Strict):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class UserOut(Out):
    id: uuid.UUID
    email: str
    full_name: str


class MembershipSummary(BaseModel):
    organization_id: uuid.UUID
    organization_name: str
    organization_slug: str
    membership_id: uuid.UUID
    roles: list["RoleAssignmentOut"]


class MeOut(BaseModel):
    is_platform_operator: bool
    user: UserOut
    memberships: list[MembershipSummary]


class LoginOut(BaseModel):
    user: UserOut
    csrf_token: str
    expires_at: datetime


# ------------------------------------------------------------------ tenancy

Slug = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


class OrganizationCreate(Strict):
    name: str = Field(min_length=1, max_length=200)
    slug: Slug
    timezone: TimeZoneName
    currency: Currency
    locale: str = Field("en", pattern=r"^[a-z]{2}(-[A-Z]{2})?$")


class OrganizationUpdate(Strict):
    name: str | None = Field(None, min_length=1, max_length=200)
    timezone: TimeZoneName | None = None
    currency: Currency | None = None
    locale: str | None = Field(None, pattern=r"^[a-z]{2}(-[A-Z]{2})?$")


class OrganizationStatusUpdate(Strict):
    status: str = Field(pattern=r"^(ACTIVE|SUSPENDED)$")
    reason: str | None = Field(None, max_length=500)


class OrganizationOut(Out):
    id: uuid.UUID
    name: str
    slug: str
    timezone: str
    currency: str
    locale: str
    status: str
    created_at: datetime


class DepartmentCreate(Strict):
    name: str = Field(min_length=1, max_length=200)
    parent_id: uuid.UUID | None = None


class DepartmentUpdate(Strict):
    name: str | None = Field(None, min_length=1, max_length=200)
    parent_id: uuid.UUID | None = None


class DepartmentOut(Out):
    id: uuid.UUID
    name: str
    parent_id: uuid.UUID | None


class OrgUnitCreate(Strict):
    unit_type: str = Field(pattern=r"^(BRANCH|OFFICE|FLOOR|TEAM)$")
    name: str = Field(min_length=1, max_length=200)
    code: str | None = Field(None, min_length=1, max_length=64)
    parent_id: uuid.UUID | None = None
    location: str | None = Field(None, max_length=300)


class OrgUnitUpdate(Strict):
    name: str | None = Field(None, min_length=1, max_length=200)
    code: str | None = Field(None, min_length=1, max_length=64)
    parent_id: uuid.UUID | None = None
    location: str | None = Field(None, max_length=300)


class OrgUnitOut(Out):
    id: uuid.UUID
    unit_type: str
    name: str
    code: str | None
    parent_id: uuid.UUID | None
    location: str | None
    created_at: datetime


class OrgUnitMemberIn(Strict):
    user_id: uuid.UUID
    role_in_unit: str = Field("MEMBER", min_length=1, max_length=40)


class OrgUnitMemberOut(BaseModel):
    org_unit_id: uuid.UUID
    user_id: uuid.UUID
    full_name: str
    role_in_unit: str
    created_at: datetime


class RoleAssignmentIn(Strict):
    role: Role
    department_id: uuid.UUID | None = None


class RoleOut(BaseModel):
    role: str
    permissions: list[str]


class RoleAssignmentOut(BaseModel):
    role: Role
    department_id: uuid.UUID | None


class MemberOut(BaseModel):
    membership_id: uuid.UUID
    user_id: uuid.UUID
    email: str
    full_name: str
    department_id: uuid.UUID | None
    status: str
    roles: list[RoleAssignmentOut]


class MemberUpdate(Strict):
    department_id: uuid.UUID | None = None
    status: str | None = Field(None, pattern=r"^(ACTIVE|DEACTIVATED)$")


class RolesReplace(Strict):
    assignments: list[RoleAssignmentIn] = Field(min_length=1, max_length=20)


class InvitationCreate(Strict):
    email: EmailStr
    roles: list[RoleAssignmentIn] = Field(
        default_factory=lambda: [RoleAssignmentIn(role=Role.EMPLOYEE)], min_length=1, max_length=20
    )
    department_id: uuid.UUID | None = None


class InvitationOut(BaseModel):
    id: uuid.UUID
    email: str
    status: str
    expires_at: datetime
    department_id: uuid.UUID | None = None
    created_at: datetime | None = None
    # Returned exactly once, at creation.
    token: str | None = None


class InvitationAccept(Strict):
    token: str = Field(min_length=10, max_length=200)


class ModuleOut(BaseModel):
    id: str
    version: str
    description: str
    enabled: bool
    lifecycle_state: str
    depends_on: list[str]
    capabilities: list[str] = []
    permissions: list[str]
    settings: dict
    settings_schema: dict = {}
    business_events: list[str]
    frontend_routes: list[FrontendRoute] = []
    ai_tools: list[AiTool] = []


class ModuleUpdate(Strict):
    enabled: bool | None = None
    lifecycle_state: str | None = Field(
        None, pattern=r"^(INSTALLED|ENABLED|DISABLED|ARCHIVED|UNINSTALLED)$"
    )
    confirm: bool = False
    settings: dict | None = None


class ModuleLifecycleIn(Strict):
    lifecycle_state: str = Field(pattern=r"^(INSTALLED|ENABLED|DISABLED|ARCHIVED|UNINSTALLED)$")
    confirm: bool = False


class AuditEventOut(Out):
    id: int
    actor_user_id: uuid.UUID | None
    action: str
    entity_type: str
    entity_id: str | None
    data: dict
    correlation_id: str | None
    created_at: datetime


class DepartmentPermissionsOut(Out):
    department_id: uuid.UUID
    permissions: list[str]


class MyAccessOut(Out):
    """The caller's effective access in the current organization. Consumed by the
    UI and by the AI service, which filters knowledge and tools with it; the
    platform still re-authorizes every action on its own."""

    user_id: uuid.UUID
    organization_id: uuid.UUID
    timezone: str
    currency: str
    membership_kind: str
    department_id: uuid.UUID | None
    roles: list[RoleAssignmentOut]
    organization_permissions: list[str]
    department_permissions: list[DepartmentPermissionsOut]
    enabled_modules: list[str] = []
    is_token: bool
