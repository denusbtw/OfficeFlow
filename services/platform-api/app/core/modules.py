"""Module lifecycle: per-organization state and settings, API enforcement, manifests.

A module is a Python package that exposes a `ModuleSpec` (`app.core.module_contracts`)
and is discovered from the built-ins, OFFICEFLOW_EXTRA_MODULES or entry points. Core
never imports module internals: it mounts `spec.router_factory()` under /api/v1 behind
`require_enabled` and works from the declared contracts. The set of installed modules
lives in `app.core.module_registry`.
"""

import logging
import uuid
from collections.abc import Callable, Iterable, Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.core.context import DbSession, Tenant, TenantContext
from app.core.errors import Conflict, Forbidden, UnprocessableEntity
from app.core.models import ModuleConfiguration
from app.core.module_contracts import (
    AccessContract,
    AiTool,
    AiToolOut,
    BacklogMetric,
    Compatibility,
    EventContract,
    FormField,
    FrontendRoute,
    HealthReport,
    LifecycleHooks,
    ManifestOut,
    ModuleManifestOut,
    ModuleSpec,
    NoSettings,
    Operations,
    RowAction,
    ToolParameter,
)
from app.core.module_registry import BUILTIN_MODULE_IDS, CORE_API_VERSION, ModuleRegistry
from app.core.permissions import perm_name
from app.core.tenancy import protect_module_tables

# What a plugin author imports; docs/module-development.md documents each name.
__all__ = [
    "BUILTIN_MODULE_IDS",
    "CORE_API_VERSION",
    "AccessContract",
    "AiTool",
    "BacklogMetric",
    "Compatibility",
    "EventContract",
    "FormField",
    "FrontendRoute",
    "HealthReport",
    "LifecycleHooks",
    "ModuleSpec",
    "NoSettings",
    "Operations",
    "RowAction",
    "ToolParameter",
    "require_enabled",
]

log = logging.getLogger("officeflow.modules")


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

# The modules this process runs. The API and the worker fill it once at startup.
registry = ModuleRegistry()


def register(spec: ModuleSpec) -> None:
    registry.register(spec)


def register_many(specs: Sequence[ModuleSpec]) -> None:
    registry.register_many(specs)


def unregister(module_id: str) -> None:  # tests only
    registry.unregister(module_id)


def registered() -> list[ModuleSpec]:
    return registry.all()


def get_spec(module_id: str) -> ModuleSpec:
    return registry.get(module_id)


def _config(db: Session, org_id: uuid.UUID, module_id: str) -> ModuleConfiguration | None:
    return db.get(ModuleConfiguration, (org_id, module_id))


def lifecycle_state(db: Session, org_id: uuid.UUID, module_id: str) -> str:
    spec = get_spec(module_id)
    cfg = _config(db, org_id, module_id)
    if cfg is not None:
        return cfg.lifecycle_state
    return _default_state(spec)


def is_enabled(db: Session, org_id: uuid.UUID, module_id: str) -> bool:
    spec = get_spec(module_id)
    cfg = _config(db, org_id, module_id)
    own = (
        (cfg.enabled and cfg.lifecycle_state == ModuleLifecycleState.ENABLED.value)
        if cfg is not None
        else spec.enabled_by_default
    )
    return own and all(is_enabled(db, org_id, d) for d in spec.compatibility.depends_on)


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
    # Dependency checks read other modules' rows, so changes in one organization queue up.
    db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"modules:{ctx.org_id}", 0)))
    )
    cfg = db.get(ModuleConfiguration, (ctx.org_id, module_id), populate_existing=True)
    if cfg is None:
        cfg = _default_configuration(ctx.org_id, spec)
        db.add(cfg)

    old_state = cfg.lifecycle_state
    new_state = _requested_state(old_state, enabled, target_state)
    if new_state is not None:
        if new_state == _S.ENABLED:
            _require_dependencies(db, ctx.org_id, spec)
        else:
            _require_removable(db, ctx.org_id, spec, new_state, confirm)
        cfg.lifecycle_state = new_state
        cfg.enabled = new_state == _S.ENABLED
    cfg.schema_version = spec.version

    if settings is not None:
        merged = {**(cfg.settings or {}), **settings}
        cfg.settings = spec.settings_model.model_validate(merged).model_dump(mode="json")
    db.flush()
    if new_state is not None and spec.hooks.on_state_change is not None:
        spec.hooks.on_state_change(db, ctx.org_id, old_state, new_state)
    return cfg


def _default_state(spec: ModuleSpec) -> str:
    return (_S.ENABLED if spec.enabled_by_default else _S.INSTALLED).value


def _default_configuration(org_id: uuid.UUID, spec: ModuleSpec) -> ModuleConfiguration:
    return ModuleConfiguration(
        organization_id=org_id,
        module_id=spec.id,
        enabled=spec.enabled_by_default,
        lifecycle_state=_default_state(spec),
        settings={},
    )


def _requested_state(old: str, enabled: bool | None, target: str | None) -> str | None:
    """The state to move to, or None when nothing changes."""
    if target is not None:
        if target not in LIFECYCLE_STATES:
            raise UnprocessableEntity(
                f"Invalid lifecycle_state: {target}", code="invalid_lifecycle_state"
            )
        if enabled is not None and enabled != (target == _S.ENABLED):
            raise UnprocessableEntity(
                "enabled conflicts with lifecycle_state", code="invalid_lifecycle_state"
            )
    elif enabled is None:
        return None
    elif enabled:
        target = _S.ENABLED.value
    elif old in (_S.ARCHIVED, _S.UNINSTALLED):
        return None  # already inactive: keep the more specific state
    else:
        target = _S.DISABLED.value
    if target == old:
        return None
    if target not in TRANSITIONS[old]:
        raise Conflict(
            f"Module cannot move from {old} to {target}",
            code="invalid_lifecycle_transition",
            details={"from": old, "to": target},
        )
    return target


def _require_dependencies(db: Session, org_id: uuid.UUID, spec: ModuleSpec) -> None:
    missing = [d for d in spec.compatibility.depends_on if not is_enabled(db, org_id, d)]
    if missing:
        raise Conflict(
            "Required modules are disabled",
            code="module_dependency_disabled",
            details={"missing": missing},
        )


def _require_removable(
    db: Session, org_id: uuid.UUID, spec: ModuleSpec, new_state: str, confirm: bool
) -> None:
    if new_state == _S.UNINSTALLED and not confirm:
        raise UnprocessableEntity(
            "Uninstalling a module requires confirm=true",
            code="uninstall_confirmation_required",
        )
    dependents = [s.id for s in registry.dependents(spec.id) if is_enabled(db, org_id, s.id)]
    if dependents:
        raise Conflict(
            "Other enabled modules depend on this module",
            code="module_has_dependents",
            details={"dependents": dependents},
        )


def migrate_modules(engine: Engine) -> None:
    """Run module-owned schema setup. The advisory lock serialises API and worker."""
    pending = [s for s in registry.all() if s.hooks.migrate is not None]
    if not pending:
        return
    with engine.begin() as conn:
        conn.execute(select(func.pg_advisory_xact_lock(func.hashtext("officeflow.modules"))))
        for spec in pending:
            if spec.hooks.migrate:
                spec.hooks.migrate(conn)
        for table in protect_module_tables(conn):
            log.info("Tenant isolation enabled on module table %s", table)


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
        spec = registry.find(mid)
        if spec is None:
            memo[mid] = False
            return False
        own = rows.get(mid, spec.enabled_by_default)
        res = own and all(_effective(dep) for dep in spec.compatibility.depends_on)
        memo[mid] = res
        return res

    return [s.id for s in registry.all() if _effective(s.id)]


def _permitted[T](items: Iterable[T], ctx: TenantContext, permission: Callable[[T], str | None]):
    for item in items:
        needed = permission(item)
        if needed is None or ctx.has_any_scope(needed):
            yield item


def _tools_for(spec: ModuleSpec, ctx: TenantContext) -> list[AiToolOut]:
    return [
        AiToolOut(module_id=spec.id, **tool.model_dump())
        for tool in _permitted(spec.ai_tools, ctx, lambda t: t.required_permission)
    ]


def _routes_for(spec: ModuleSpec, ctx: TenantContext) -> list[FrontendRoute]:
    """Pages the caller may open, without the buttons they may not press."""
    routes: list[FrontendRoute] = []
    for route in _permitted(spec.frontend_routes, ctx, lambda r: r.required_permission):
        actions = _permitted(route.row_actions, ctx, lambda a: a.required_permission)
        update: dict[str, Any] = {"row_actions": tuple(actions)}
        if route.create_permission and not ctx.has_any_scope(route.create_permission):
            update |= {"api_create_path": None, "create_permission": None, "create_fields": ()}
        routes.append(route.model_copy(update=update))
    return routes


def ai_tools_for_org(db: Session, ctx: TenantContext) -> list[AiToolOut]:
    """AI tools of all enabled modules that the caller has the permission for."""
    enabled = set(enabled_modules(db, ctx.org_id))
    return [t for spec in registry.all() if spec.id in enabled for t in _tools_for(spec, ctx)]


def secret_reencryptors() -> list[tuple[str, Callable[..., Any]]]:
    return [
        (f"{spec.id}.{fn.__name__}", fn)
        for spec in registry.all()
        for fn in spec.operations.secret_reencryptors
    ]


def _health(db: Session, org_id: uuid.UUID, spec: ModuleSpec) -> HealthReport:
    """Run one health check. A failing check must not break the transaction for the rest."""
    if spec.operations.health_check is None:
        return HealthReport()
    try:
        with db.begin_nested():
            return HealthReport.model_validate(spec.operations.health_check(db, org_id))
    except Exception as exc:  # noqa: BLE001 - plugin code; reported as degraded
        log.warning("Health check of module %s failed", spec.id, exc_info=True)
        return HealthReport(status="degraded", detail=type(exc).__name__)


def manifest_for_org(db: Session, ctx: TenantContext) -> ManifestOut:
    """The runtime manifest of every installed module, as this caller may see it."""
    enabled = set(enabled_modules(db, ctx.org_id))
    items: list[ModuleManifestOut] = []
    for spec in registry.all():
        on = spec.id in enabled
        cfg = _config(db, ctx.org_id, spec.id)
        items.append(
            ModuleManifestOut(
                id=spec.id,
                version=spec.version,
                core_api_compat=spec.compatibility.core_api,
                schema_version=cfg.schema_version if cfg is not None else spec.version,
                description=spec.description,
                builtin=spec.id in BUILTIN_MODULE_IDS,
                enabled=on,
                lifecycle_state=lifecycle_state(db, ctx.org_id, spec.id),
                depends_on=list(spec.compatibility.depends_on),
                depends_on_versions=dict(spec.compatibility.depends_on),
                capabilities=list(spec.capabilities),
                permissions=sorted(perm_name(p) for p in spec.access.permissions),
                business_events=list(spec.events.emits),
                frontend_routes=_routes_for(spec, ctx) if on else [],
                ai_tools=_tools_for(spec, ctx) if on else [],
                health=(_health(db, ctx.org_id, spec) if on else HealthReport(status="disabled")),
            )
        )
    return ManifestOut(
        core_api_version=CORE_API_VERSION,
        organization_id=ctx.org_id,
        enabled_modules=sorted(enabled),
        modules=items,
    )
