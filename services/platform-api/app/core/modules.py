"""Module registry: declaration, per-organization enablement/settings, API enforcement.

A module is a Python package that builds a ModuleSpec and calls register(). The
core never imports module internals; it only mounts spec.router under /api/v1
behind the require_enabled dependency, so a disabled module is unusable at the
API layer regardless of what the frontend shows. Data is retained on disable.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import DbSession, Tenant, TenantContext
from app.core.errors import Conflict, Forbidden, NotFound
from app.core.models import ModuleConfiguration
from app.core.permissions import Perm


class NoSettings(BaseModel):
    model_config = {"extra": "forbid"}


@dataclass(frozen=True)
class ModuleSpec:
    id: str
    version: str
    description: str
    router_factory: Callable[[], APIRouter]
    permissions: frozenset[Perm] = frozenset()
    depends_on: tuple[str, ...] = ()
    settings_model: type[BaseModel] = NoSettings
    enabled_by_default: bool = True
    business_events: tuple[str, ...] = ()
    on_register: Callable[[], None] | None = field(default=None, compare=False)


_REGISTRY: dict[str, ModuleSpec] = {}


def register(spec: ModuleSpec) -> None:
    if spec.id in _REGISTRY:
        raise ValueError(f"Module {spec.id!r} already registered")
    for dep in spec.depends_on:
        if dep not in _REGISTRY:
            raise ValueError(f"Module {spec.id!r} depends on unregistered module {dep!r}")
    _REGISTRY[spec.id] = spec
    if spec.on_register:
        spec.on_register()


def unregister(module_id: str) -> None:  # tests only
    _REGISTRY.pop(module_id, None)


def registered() -> list[ModuleSpec]:
    return list(_REGISTRY.values())


def get_spec(module_id: str) -> ModuleSpec:
    spec = _REGISTRY.get(module_id)
    if spec is None:
        raise NotFound("Module not found")
    return spec


def _config(db: Session, org_id: uuid.UUID, module_id: str) -> ModuleConfiguration | None:
    return db.get(ModuleConfiguration, (org_id, module_id))


def is_enabled(db: Session, org_id: uuid.UUID, module_id: str) -> bool:
    spec = get_spec(module_id)
    cfg = _config(db, org_id, module_id)
    own = cfg.enabled if cfg is not None else spec.enabled_by_default
    return own and all(is_enabled(db, org_id, d) for d in spec.depends_on)


def module_settings(db: Session, org_id: uuid.UUID, module_id: str) -> BaseModel:
    spec = get_spec(module_id)
    cfg = _config(db, org_id, module_id)
    return spec.settings_model.model_validate(cfg.settings if cfg else {})


def configure(
    db: Session, ctx: TenantContext, module_id: str, enabled: bool | None, settings: dict | None
) -> ModuleConfiguration:
    spec = get_spec(module_id)
    cfg = _config(db, ctx.org_id, module_id)
    if cfg is None:
        cfg = ModuleConfiguration(
            organization_id=ctx.org_id,
            module_id=module_id,
            enabled=spec.enabled_by_default,
            settings={},
        )
        db.add(cfg)
    if enabled is True:
        missing = [d for d in spec.depends_on if not is_enabled(db, ctx.org_id, d)]
        if missing:
            raise Conflict(
                "Required modules are disabled",
                code="module_dependency_disabled",
                details={"missing": missing},
            )
    if enabled is False:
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
    if enabled is not None:
        cfg.enabled = enabled
    if settings is not None:
        cfg.settings = spec.settings_model.model_validate(settings).model_dump(mode="json")
    db.flush()
    return cfg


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
    rows = {
        c.module_id: c.enabled
        for c in db.scalars(
            select(ModuleConfiguration).where(ModuleConfiguration.organization_id == org_id)
        )
    }
    return [s.id for s in _REGISTRY.values() if rows.get(s.id, s.enabled_by_default)]
