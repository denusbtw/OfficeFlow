"""Module registry: declaration, per-organization lifecycle/settings, API enforcement.

A module is a Python package that builds a ModuleSpec and registers via the
registry (builtin, OFFICEFLOW_EXTRA_MODULES, or entry_points). Core never
imports module internals; it mounts spec.router under /api/v1 behind
`require_enabled`, merges module permissions/role grants, collects backlog
metrics, runs secret re-encryptors, and exposes AI tools and frontend route
metadata with zero edits to Core.
"""

import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import Connection, Engine, func, select
from sqlalchemy.orm import Session

from app.core import domain_events, observability, telegram
from app.core.context import DbSession, Tenant, TenantContext
from app.core.errors import Conflict, Forbidden, NotFound, UnprocessableEntity
from app.core.models import ModuleConfiguration
from app.core.permissions import (
    Perm,
    Role,
    perm_name,
    register_module_permissions,
    unregister_module_permissions,
)

CORE_API_VERSION = "1.0.0"

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-[0-9A-Za-z.-]+)?$")
_COMPAT_TOKEN_RE = re.compile(r"^(>=|<=|==|!=|>|<)\s*(\d+\.\d+\.\d+)$")


class ModuleLifecycleState(StrEnum):
    INSTALLED = "INSTALLED"
    ENABLED = "ENABLED"
    DISABLED = "DISABLED"
    ARCHIVED = "ARCHIVED"
    UNINSTALLED = "UNINSTALLED"


LIFECYCLE_STATES = tuple(s.value for s in ModuleLifecycleState)

# Allowed lifecycle moves (same-state requests are no-ops). INSTALLED is only reached
# again by reinstalling, and an uninstalled module cannot be archived or disabled.
_S = ModuleLifecycleState
TRANSITIONS: dict[str, frozenset[str]] = {
    _S.INSTALLED: frozenset({_S.ENABLED, _S.DISABLED, _S.UNINSTALLED}),
    _S.ENABLED: frozenset({_S.DISABLED, _S.ARCHIVED, _S.UNINSTALLED}),
    _S.DISABLED: frozenset({_S.ENABLED, _S.ARCHIVED, _S.UNINSTALLED}),
    _S.ARCHIVED: frozenset({_S.ENABLED, _S.DISABLED, _S.UNINSTALLED}),
    _S.UNINSTALLED: frozenset({_S.INSTALLED, _S.ENABLED}),
}

# Ids shipped with the platform. Every other module is third party and is held to the
# namespacing rules in `_validate_external`.
BUILTIN_MODULE_IDS = frozenset({"events", "booking", "finance", "food"})
_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")


class NoSettings(BaseModel):
    model_config = {"extra": "forbid"}


def _parse_semver(version: str) -> tuple[int, int, int]:
    m = _SEMVER_RE.match(version.strip())
    if not m:
        raise ValueError(f"Invalid semantic version: {version!r} (expected MAJOR.MINOR.PATCH)")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def check_core_compat(compat: str, core_version: str = CORE_API_VERSION) -> bool:
    """Evaluate a comma-separated semver range (e.g. '>=1.0.0,<2.0.0')."""
    cur = _parse_semver(core_version)
    parts = [p.strip() for p in compat.split(",") if p.strip()]
    if not parts:
        raise ValueError(f"Empty core_api_compat constraint: {compat!r}")
    for part in parts:
        m = _COMPAT_TOKEN_RE.match(part)
        if not m:
            raise ValueError(f"Unsupported core_api_compat clause: {part!r}")
        op, ver_str = m.group(1), m.group(2)
        target = _parse_semver(ver_str)
        ok = {
            ">=": cur >= target,
            "<=": cur <= target,
            ">": cur > target,
            "<": cur < target,
            "==": cur == target,
            "!=": cur != target,
        }[op]
        if not ok:
            return False
    return True


@dataclass(frozen=True)
class ModuleSpec:
    id: str
    version: str
    description: str
    router_factory: Callable[[], APIRouter]
    core_api_compat: str = ">=1.0.0,<2.0.0"
    permissions: frozenset[Perm | str] = frozenset()
    default_role_grants: dict[Role, frozenset[str]] = field(default_factory=dict, compare=False)
    forbidden_token_scopes: frozenset[str] = frozenset()
    depends_on: tuple[str, ...] = ()
    # Optional module-to-module semver constraints, e.g. {"events": ">=1.0.0,<2.0.0"} (AR-03).
    depends_on_versions: dict[str, str] = field(default_factory=dict, compare=False)
    capabilities: tuple[str, ...] = ()
    settings_model: type[BaseModel] = NoSettings
    enabled_by_default: bool = True
    business_events: tuple[str, ...] = ()
    # Events enabled by default when connecting a Telegram group chat (D-004).
    default_group_events: tuple[str, ...] = ()
    ai_tools: tuple[dict[str, Any], ...] = ()
    frontend_routes: tuple[dict[str, Any], ...] = ()
    # (metric_name, sql) or (metric_name, doc, sql)
    backlog_queries: tuple[tuple[str, ...], ...] = ()
    secret_reencryptors: tuple[Callable[..., Any], ...] = ()
    # Optional per-organization module health check (D-001).
    health_check: Callable[[Session, uuid.UUID], dict[str, Any]] | None = field(
        default=None, compare=False
    )
    on_member_deactivated: Callable[[Session, dict[str, Any]], None] | None = field(
        default=None, compare=False
    )
    on_register: Callable[[], None] | None = field(default=None, compare=False)
    # Creates/upgrades tables the module owns (idempotent). Built-ins use Alembic.
    migrate: Callable[[Connection], None] | None = field(default=None, compare=False)
    # (db, organization_id, old_state, new_state), inside the configuring transaction.
    on_state_change: Callable[[Session, uuid.UUID, str, str], None] | None = field(
        default=None, compare=False
    )


_REGISTRY: dict[str, ModuleSpec] = {}


def resolve_load_order(specs: Sequence[ModuleSpec]) -> list[ModuleSpec]:
    """Topologically sort `specs` by `depends_on`, rejecting cycles and missing deps."""
    by_id: dict[str, ModuleSpec] = {}
    for spec in specs:
        if spec.id in by_id:
            raise ValueError(f"Duplicate module id {spec.id!r}")
        by_id[spec.id] = spec

    visiting: set[str] = set()
    visited: set[str] = set()
    ordered: list[ModuleSpec] = []

    def _visit(mid: str, stack: list[str]) -> None:
        if mid in visited:
            return
        if mid in visiting:
            cycle = " -> ".join(stack[stack.index(mid) :] + [mid])
            raise ValueError(f"Circular module dependency detected: {cycle}")
        spec = by_id.get(mid)
        if spec is None:
            if mid in _REGISTRY:
                return
            raise ValueError(f"Unknown module dependency {mid!r}")
        visiting.add(mid)
        for dep in spec.depends_on:
            if dep not in by_id and dep not in _REGISTRY:
                raise ValueError(f"Module {mid!r} depends on unregistered module {dep!r}")
            _visit(dep, stack + [mid])
        visiting.remove(mid)
        visited.add(mid)
        ordered.append(spec)

    for spec in specs:
        _visit(spec.id, [])
    return ordered


def _register_backlog(spec: ModuleSpec) -> None:
    for entry in spec.backlog_queries:
        if len(entry) == 2:
            name, sql = entry
            observability.register_backlog_query(name, sql)
        elif len(entry) == 3:
            name, doc, sql = entry
            observability.register_backlog_query(name, sql, doc=doc)
        else:
            raise ValueError(f"Invalid backlog_queries entry in module {spec.id!r}: {entry!r}")


def _validate_external(spec: ModuleSpec) -> None:
    """A plugin may only declare and grant permissions inside its own namespace."""
    core = {p.value for p in Perm}
    perms = {perm_name(p) for p in spec.permissions}
    bad = sorted(p for p in perms if p in core or not p.startswith(f"{spec.id}."))
    if bad:
        raise ValueError(f"Module {spec.id!r} permissions must be '{spec.id}.*': {bad}")
    granted = {perm_name(p) for ps in spec.default_role_grants.values() for p in ps}
    foreign = sorted(granted - perms)
    if foreign:
        raise ValueError(f"Module {spec.id!r} grants permissions it does not declare: {foreign}")


def register(spec: ModuleSpec) -> None:
    if not _ID_RE.match(spec.id):
        raise ValueError(f"Invalid module id {spec.id!r} (expected {_ID_RE.pattern})")
    if spec.id not in BUILTIN_MODULE_IDS:
        _validate_external(spec)
    if spec.id in _REGISTRY:
        raise ValueError(f"Module {spec.id!r} already registered")
    _parse_semver(spec.version)
    if not check_core_compat(spec.core_api_compat):
        raise ValueError(
            f"Module {spec.id!r} requires core API {spec.core_api_compat!r}, "
            f"but core API is {CORE_API_VERSION!r}"
        )
    undeclared = sorted(set(spec.depends_on_versions) - set(spec.depends_on))
    if undeclared:
        raise ValueError(
            f"Module {spec.id!r} declares version constraints for "
            f"undeclared dependencies: {undeclared}"
        )
    for dep in spec.depends_on:
        if dep not in _REGISTRY:
            raise ValueError(f"Module {spec.id!r} depends on unregistered module {dep!r}")
        ver_constraint = spec.depends_on_versions.get(dep)
        if ver_constraint and not check_core_compat(ver_constraint, _REGISTRY[dep].version):
            raise ValueError(
                f"Module {spec.id!r} requires {dep!r} {ver_constraint!r}, "
                f"but installed version is {_REGISTRY[dep].version!r}"
            )
    _REGISTRY[spec.id] = spec
    register_module_permissions(
        spec.id,
        spec.permissions,
        default_role_grants=spec.default_role_grants,
        forbidden_token_scopes=spec.forbidden_token_scopes,
    )
    _register_backlog(spec)
    if spec.default_group_events:
        telegram.register_default_group_events(spec.id, spec.default_group_events)
    if spec.on_member_deactivated is not None:
        domain_events.subscribe("core.member_deactivated", spec.on_member_deactivated)
    if spec.on_register:
        spec.on_register()


def register_many(specs: Sequence[ModuleSpec]) -> None:
    pending = [s for s in specs if s.id not in _REGISTRY]
    for spec in resolve_load_order(pending):
        register(spec)


def unregister(module_id: str) -> None:  # tests only
    spec = _REGISTRY.pop(module_id, None)
    if spec is None:
        return
    unregister_module_permissions(module_id)
    telegram.unregister_default_group_events(module_id)
    for entry in spec.backlog_queries:
        observability.unregister_backlog_query(entry[0])
    if spec.on_member_deactivated is not None:
        domain_events.unsubscribe("core.member_deactivated", spec.on_member_deactivated)


def registered() -> list[ModuleSpec]:
    return list(_REGISTRY.values())


def get_spec(module_id: str) -> ModuleSpec:
    spec = _REGISTRY.get(module_id)
    if spec is None:
        raise NotFound("Module not found")
    return spec


def _config(db: Session, org_id: uuid.UUID, module_id: str) -> ModuleConfiguration | None:
    return db.get(ModuleConfiguration, (org_id, module_id))


def lifecycle_state(db: Session, org_id: uuid.UUID, module_id: str) -> str:
    spec = get_spec(module_id)
    cfg = _config(db, org_id, module_id)
    if cfg is not None:
        return cfg.lifecycle_state
    return (
        ModuleLifecycleState.ENABLED.value
        if spec.enabled_by_default
        else ModuleLifecycleState.INSTALLED.value
    )


def is_enabled(db: Session, org_id: uuid.UUID, module_id: str) -> bool:
    spec = get_spec(module_id)
    cfg = _config(db, org_id, module_id)
    own = (
        (cfg.enabled and cfg.lifecycle_state == ModuleLifecycleState.ENABLED.value)
        if cfg is not None
        else spec.enabled_by_default
    )
    return own and all(is_enabled(db, org_id, d) for d in spec.depends_on)


def module_settings(db: Session, org_id: uuid.UUID, module_id: str) -> BaseModel:
    spec = get_spec(module_id)
    cfg = _config(db, org_id, module_id)
    return spec.settings_model.model_validate(cfg.settings if cfg else {})


def configure(
    db: Session,
    ctx: TenantContext,
    module_id: str,
    enabled: bool | None,
    settings: dict[str, Any] | None,
    *,
    target_state: str | None = None,
    confirm: bool = False,
) -> ModuleConfiguration:
    spec = get_spec(module_id)
    cfg = _config(db, ctx.org_id, module_id)
    if cfg is None:
        default_enabled = spec.enabled_by_default
        cfg = ModuleConfiguration(
            organization_id=ctx.org_id,
            module_id=module_id,
            enabled=default_enabled,
            lifecycle_state=(
                ModuleLifecycleState.ENABLED.value
                if default_enabled
                else ModuleLifecycleState.INSTALLED.value
            ),
            settings={},
        )
        db.add(cfg)
    old_state = cfg.lifecycle_state

    desired_state: str | None = target_state
    if desired_state is not None:
        if desired_state not in LIFECYCLE_STATES:
            raise UnprocessableEntity(
                f"Invalid lifecycle_state: {desired_state}", code="invalid_lifecycle_state"
            )
        if enabled is not None and enabled != (desired_state == ModuleLifecycleState.ENABLED.value):
            raise UnprocessableEntity(
                "enabled conflicts with lifecycle_state", code="invalid_lifecycle_state"
            )
    elif enabled is not None:
        desired_state = (
            ModuleLifecycleState.ENABLED.value if enabled else ModuleLifecycleState.DISABLED.value
        )
        # `enabled: false` on an already inactive module keeps its more specific state.
        if not enabled and old_state in (_S.ARCHIVED, _S.UNINSTALLED):
            desired_state = None

    if desired_state == old_state:
        desired_state = None
    if desired_state is not None and desired_state not in TRANSITIONS[old_state]:
        raise Conflict(
            f"Module cannot move from {old_state} to {desired_state}",
            code="invalid_lifecycle_transition",
            details={"from": old_state, "to": desired_state},
        )

    if desired_state == ModuleLifecycleState.ENABLED.value:
        missing = [d for d in spec.depends_on if not is_enabled(db, ctx.org_id, d)]
        if missing:
            raise Conflict(
                "Required modules are disabled",
                code="module_dependency_disabled",
                details={"missing": missing},
            )
    elif desired_state is not None:
        if desired_state == ModuleLifecycleState.UNINSTALLED.value and not confirm:
            raise UnprocessableEntity(
                "Uninstalling a module requires confirm=true",
                code="uninstall_confirmation_required",
            )
        dependents = [
            s.id
            for s in _REGISTRY.values()
            if module_id in s.depends_on and is_enabled(db, ctx.org_id, s.id)
        ]
        if dependents:
            raise Conflict(
                "Other enabled modules depend on this module",
                code="module_has_dependents",
                details={"dependents": dependents},
            )

    if desired_state is not None:
        cfg.lifecycle_state = desired_state
        cfg.enabled = desired_state == ModuleLifecycleState.ENABLED.value
    cfg.schema_version = spec.version

    if settings is not None:
        merged = {**(cfg.settings or {}), **settings}
        cfg.settings = spec.settings_model.model_validate(merged).model_dump(mode="json")
    db.flush()
    if desired_state is not None and spec.on_state_change is not None:
        spec.on_state_change(db, ctx.org_id, old_state, desired_state)
    return cfg


def migrate_modules(engine: Engine) -> None:
    """Run module-owned schema setup. The advisory lock serialises API and worker."""
    pending = [s for s in _REGISTRY.values() if s.migrate is not None]
    if not pending:
        return
    with engine.begin() as conn:
        conn.execute(select(func.pg_advisory_xact_lock(func.hashtext("officeflow.modules"))))
        for spec in pending:
            if spec.migrate:
                spec.migrate(conn)


def require_enabled(module_id: str):
    def _dep(ctx: Tenant, db: DbSession) -> TenantContext:
        if not is_enabled(db, ctx.org_id, module_id):
            raise Forbidden(
                f"Module '{module_id}' is disabled for this organization",
                code="module_disabled",
                details={"module": module_id},
            )
        return ctx

    return _dep


def enabled_modules(db: Session, org_id: uuid.UUID) -> list[str]:
    """Return enabled module ids taking transitive `depends_on` into account."""
    rows = {
        c.module_id: (c.enabled and c.lifecycle_state == ModuleLifecycleState.ENABLED.value)
        for c in db.scalars(
            select(ModuleConfiguration).where(ModuleConfiguration.organization_id == org_id)
        )
    }
    memo: dict[str, bool] = {}

    def _effective(mid: str) -> bool:
        if mid in memo:
            return memo[mid]
        spec = _REGISTRY.get(mid)
        if spec is None:
            memo[mid] = False
            return False
        own = rows.get(mid, spec.enabled_by_default)
        res = own and all(_effective(dep) for dep in spec.depends_on)
        memo[mid] = res
        return res

    return [s.id for s in _REGISTRY.values() if _effective(s.id)]


def ai_tools_for_org(db: Session, ctx: TenantContext) -> list[dict[str, Any]]:
    """Return AI tool metadata from all enabled modules accessible to `ctx`."""
    enabled = set(enabled_modules(db, ctx.org_id))
    tools: list[dict[str, Any]] = []
    for spec in _REGISTRY.values():
        if spec.id not in enabled:
            continue
        for tool in spec.ai_tools:
            req_perm = tool.get("required_permission")
            if req_perm and not ctx.has_any_scope(req_perm):
                continue
            tools.append({"module_id": spec.id, **tool})
    return tools


def secret_reencryptors() -> list[tuple[str, Callable[..., Any]]]:
    out: list[tuple[str, Callable[..., Any]]] = []
    for spec in _REGISTRY.values():
        for fn in spec.secret_reencryptors:
            out.append((f"{spec.id}.{fn.__name__}", fn))
    return out


def manifest_for_org(db: Session, ctx: TenantContext) -> dict[str, Any]:
    """Return the full runtime manifest for enabled and registered modules (D-006)."""
    enabled = set(enabled_modules(db, ctx.org_id))
    items: list[dict[str, Any]] = []
    for spec in _REGISTRY.values():
        is_on = spec.id in enabled
        cfg = _config(db, ctx.org_id, spec.id)
        health: dict[str, Any] = {"status": "disabled" if not is_on else "ok"}
        if is_on and spec.health_check is not None:
            try:
                health = spec.health_check(db, ctx.org_id)
            except Exception as exc:
                health = {"status": "degraded", "error": type(exc).__name__}
        routes = []
        if is_on:
            for route in spec.frontend_routes:
                req = route.get("required_permission")
                if req and not ctx.has_any_scope(req):
                    continue
                routes.append(route)
        tools = []
        if is_on:
            for tool in spec.ai_tools:
                req = tool.get("required_permission")
                if req and not ctx.has_any_scope(req):
                    continue
                tools.append({"module_id": spec.id, **tool})
        items.append(
            {
                "id": spec.id,
                "version": spec.version,
                "core_api_compat": spec.core_api_compat,
                "schema_version": cfg.schema_version if cfg is not None else spec.version,
                "description": spec.description,
                "builtin": spec.id in BUILTIN_MODULE_IDS,
                "enabled": is_on,
                "lifecycle_state": lifecycle_state(db, ctx.org_id, spec.id),
                "depends_on": list(spec.depends_on),
                "depends_on_versions": dict(spec.depends_on_versions),
                "capabilities": list(spec.capabilities),
                "permissions": sorted(perm_name(p) for p in spec.permissions),
                "business_events": list(spec.business_events),
                "frontend_routes": routes,
                "ai_tools": tools,
                "health": health,
            }
        )
    return {
        "core_api_version": CORE_API_VERSION,
        "organization_id": str(ctx.org_id),
        "enabled_modules": sorted(enabled),
        "modules": items,
    }
