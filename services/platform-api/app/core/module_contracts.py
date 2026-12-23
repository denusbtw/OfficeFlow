"""What a module may declare: the typed half of the module SDK.

`ModuleSpec` groups these contracts by concern (compatibility, access, events, user
interface, AI, operations, lifecycle). The ones that leave the process are Pydantic
models, so a typo in a manifest stops startup, and the OpenAPI contract, the web
client's types and the AI service all see the same shape.
"""

import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import Connection
from sqlalchemy.orm import Session

from app.core.permissions import Perm, Role

_SEGMENT = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}"
_PLACEHOLDER = r"\{[a-z][a-z0-9_]{0,39}\}"

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
PermissionName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{1,99}$")]
FieldName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
PagePath = Annotated[str, StringConstraints(pattern=r"^(/[a-z0-9][a-z0-9_-]{0,63}){1,6}$")]
# Relative to /api/v1, without a leading slash, e.g. "visitor-log/entries".
ApiPath = Annotated[str, StringConstraints(pattern=rf"^{_SEGMENT}(/{_SEGMENT})*$")]
RowPath = Annotated[
    str, StringConstraints(pattern=rf"^{_SEGMENT}(/({_SEGMENT}|\{{id\}}))*/\{{id\}}(/{_SEGMENT})*$")
]
ToolPath = Annotated[str, StringConstraints(pattern=rf"^/api/v1(/({_SEGMENT}|{_PLACEHOLDER}))+$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FormField(Contract):
    name: FieldName
    label: Label
    label_uk: Label | None = None
    type: Literal["text", "multiline", "integer", "date"] = "text"
    required: bool = False
    max_length: int | None = Field(default=None, ge=1, le=10_000)


class RowAction(Contract):
    label: Label
    label_uk: Label | None = None
    method: Literal["POST", "PATCH", "DELETE"] = "POST"
    path_template: RowPath
    # Show the action only for rows in this status.
    when_status: str | None = Field(default=None, max_length=40)
    required_permission: PermissionName | None = None


class FrontendRoute(Contract):
    """A page. With `api_list_path` the web portal renders it generically."""

    path: PagePath
    label: Label
    label_uk: Label | None = None
    icon: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{0,39}$")
    required_permission: PermissionName | None = None
    api_list_path: ApiPath | None = None
    columns: tuple[FieldName, ...] = ()
    api_create_path: ApiPath | None = None
    create_permission: PermissionName | None = None
    create_fields: tuple[FormField, ...] = ()
    row_actions: tuple[RowAction, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.api_create_path is not None and not self.create_fields:
            raise ValueError(f"Route {self.path!r} has api_create_path but no create_fields")
        if self.api_create_path is None and (self.create_fields or self.create_permission):
            raise ValueError(f"Route {self.path!r} describes a form but has no api_create_path")
        needs_list = self.columns or self.row_actions or self.api_create_path
        if needs_list and self.api_list_path is None:
            raise ValueError(f"Route {self.path!r} needs api_list_path")
        names = [f.name for f in self.create_fields]
        if len(names) != len(set(names)):
            raise ValueError(f"Route {self.path!r} repeats a form field")
        return self


class ToolParameter(Contract):
    """One value the assistant fills in from the conversation, or asks for."""

    name: FieldName
    type: Literal["string", "integer", "number", "boolean", "date", "datetime"] = "string"
    description: str = Field(min_length=1, max_length=200)
    required: bool = True


class AiTool(Contract):
    """An API operation the assistant may offer. The platform re-authorizes every call.

    `parameters` go to the placeholder of the same name in `path`, otherwise to the query of
    a GET or the JSON body of a write. A write runs only after the person confirms it."""

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{1,79}$")
    description: str = Field(min_length=1, max_length=300)
    method: Literal["GET", "POST", "PATCH", "DELETE"]
    path: ToolPath
    side_effect: Literal["read", "write"] | None = None
    required_permission: PermissionName | None = None
    parameters: tuple[ToolParameter, ...] = ()

    @model_validator(mode="after")
    def _side_effect_follows_method(self) -> Self:
        expected = "read" if self.method == "GET" else "write"
        if self.side_effect is None:
            object.__setattr__(self, "side_effect", expected)
        elif self.side_effect != expected:
            raise ValueError(
                f"Tool {self.name!r}: side_effect {self.side_effect!r} contradicts {self.method}"
            )
        placeholders = re.findall(r"\{(\w+)\}", self.path)
        if len(placeholders) != len(set(placeholders)):
            raise ValueError(f"Tool {self.name!r} repeats a path placeholder")
        names = [p.name for p in self.parameters]
        if len(names) != len(set(names)):
            raise ValueError(f"Tool {self.name!r} repeats a parameter")
        required = {p.name for p in self.parameters if p.required}
        # Modules written for core API 1.0 declare no parameters at all; they still load.
        if self.parameters and (missing := set(placeholders) - required):
            raise ValueError(
                f"Tool {self.name!r} must declare required parameters for {sorted(missing)}"
            )
        return self


class HealthReport(Contract):
    status: Literal["ok", "degraded", "disabled"] = "ok"
    detail: str | None = Field(default=None, max_length=300)
    metrics: dict[str, int | float | str] = Field(default_factory=dict)


class NoSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------- in-process contracts


@dataclass(frozen=True, kw_only=True)
class Compatibility:
    core_api: str = ">=1.0.0,<2.0.0"
    # Module id -> version range. Every dependency states the range it was tested with.
    depends_on: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class AccessContract:
    permissions: frozenset[Perm | str] = frozenset()
    default_role_grants: Mapping[Role, frozenset[str]] = field(default_factory=dict)
    # Permissions an API token may never carry.
    forbidden_token_scopes: frozenset[str] = frozenset()


@dataclass(frozen=True, kw_only=True)
class EventContract:
    # Outbox event types the module emits, all named "<module id>.<event>".
    emits: tuple[str, ...] = ()
    # The subset switched on when an organization connects a Telegram group.
    default_group_events: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class BacklogMetric:
    name: str
    help: str
    sql: str


@dataclass(frozen=True, kw_only=True)
class Operations:
    health_check: Callable[[Session, uuid.UUID], HealthReport] | None = None
    backlog_metrics: tuple[BacklogMetric, ...] = ()
    secret_reencryptors: tuple[Callable[..., Any], ...] = ()


@dataclass(frozen=True, kw_only=True)
class LifecycleHooks:
    on_register: Callable[[], None] | None = None
    # Creates or upgrades tables the module owns. Must be idempotent. Built-ins use Alembic.
    migrate: Callable[[Connection], None] | None = None
    # (db, organization_id, old_state, new_state), inside the configuring transaction.
    on_state_change: Callable[[Session, uuid.UUID, str, str], None] | None = None
    on_member_deactivated: Callable[[Session, dict[str, Any]], None] | None = None


@dataclass(frozen=True, kw_only=True)
class ModuleSpec:
    id: str
    version: str
    description: str
    router_factory: Callable[[], APIRouter]
    settings_model: type[BaseModel] = NoSettings
    enabled_by_default: bool = True
    capabilities: tuple[str, ...] = ()
    compatibility: Compatibility = Compatibility()
    access: AccessContract = AccessContract()
    events: EventContract = EventContract()
    frontend_routes: tuple[FrontendRoute, ...] = ()
    ai_tools: tuple[AiTool, ...] = ()
    operations: Operations = Operations()
    hooks: LifecycleHooks = LifecycleHooks()


# ------------------------------------------------------------------- API responses


class AiToolOut(AiTool):
    module_id: str


class ModuleManifestOut(BaseModel):
    id: str
    version: str
    core_api_compat: str
    schema_version: str
    description: str
    builtin: bool
    enabled: bool
    lifecycle_state: str
    depends_on: list[str]
    depends_on_versions: dict[str, str]
    capabilities: list[str]
    permissions: list[str]
    business_events: list[str]
    frontend_routes: list[FrontendRoute]
    ai_tools: list[AiToolOut]
    health: HealthReport


class ManifestOut(BaseModel):
    core_api_version: str
    organization_id: uuid.UUID
    enabled_modules: list[str]
    modules: list[ModuleManifestOut]
