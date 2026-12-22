"""The set of installed modules: validation, ordering and process-wide wiring."""

import re
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from app.core import domain_events, observability, telegram
from app.core.errors import NotFound
from app.core.module_contracts import ModuleSpec
from app.core.module_versions import parse_constraint, parse_version, satisfies
from app.core.permissions import (
    Perm,
    perm_name,
    register_module_permissions,
    unregister_module_permissions,
)

CORE_API_VERSION = "1.1.0"

# Ids shipped with the platform. Every other module is third party and is held to the
# namespacing rules in `_validate_external`.
BUILTIN_MODULE_IDS = frozenset({"events", "booking", "finance", "food"})
_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")


def _validate_external(spec: ModuleSpec) -> None:
    """A plugin may only declare and grant permissions inside its own namespace."""
    core = {p.value for p in Perm}
    perms = {perm_name(p) for p in spec.access.permissions}
    bad = sorted(p for p in perms if p in core or not p.startswith(f"{spec.id}."))
    if bad:
        raise ValueError(f"Module {spec.id!r} permissions must be '{spec.id}.*': {bad}")
    granted = {perm_name(p) for ps in spec.access.default_role_grants.values() for p in ps}
    foreign = sorted(granted - perms)
    if foreign:
        raise ValueError(f"Module {spec.id!r} grants permissions it does not declare: {foreign}")


def _referenced_permissions(spec: ModuleSpec) -> set[str]:
    used = {t.required_permission for t in spec.ai_tools}
    for route in spec.frontend_routes:
        used |= {route.required_permission, route.create_permission}
        used |= {a.required_permission for a in route.row_actions}
    return {p for p in used if p is not None}


def _validate_declarations(spec: ModuleSpec) -> None:
    known = {p.value for p in Perm} | {perm_name(p) for p in spec.access.permissions}
    unknown = sorted(_referenced_permissions(spec) - known)
    if unknown:
        raise ValueError(f"Module {spec.id!r} refers to unknown permissions: {unknown}")
    foreign = sorted(e for e in spec.events.emits if not e.startswith(f"{spec.id}."))
    if foreign:
        raise ValueError(f"Module {spec.id!r} events must be named '{spec.id}.*': {foreign}")
    undeclared = sorted(set(spec.events.default_group_events) - set(spec.events.emits))
    if undeclared:
        raise ValueError(f"Module {spec.id!r} default group events are not emitted: {undeclared}")


def _dependency_problem(spec: ModuleSpec, installed: dict[str, ModuleSpec]) -> str | None:
    for dep, constraint in spec.compatibility.depends_on.items():
        parse_constraint(constraint)
        if dep not in installed:
            return f"Module {spec.id!r} depends on unregistered module {dep!r}"
        if not satisfies(installed[dep].version, constraint):
            return (
                f"Module {spec.id!r} requires {dep!r} {constraint!r}, "
                f"but installed version is {installed[dep].version!r}"
            )
    return None


class ModuleRegistry:
    """Installed modules of one process.

    `wire=False` gives a registry that validates without touching permissions, metrics
    or event subscriptions, for tooling that inspects a plugin before installing it.
    """

    def __init__(self, *, wire: bool = True) -> None:
        self._specs: dict[str, ModuleSpec] = {}
        self._wire = wire
        self._lock = threading.RLock()

    def all(self) -> list[ModuleSpec]:
        return list(self._specs.values())

    def find(self, module_id: str) -> ModuleSpec | None:
        return self._specs.get(module_id)

    def get(self, module_id: str) -> ModuleSpec:
        spec = self._specs.get(module_id)
        if spec is None:
            raise NotFound("Module not found")
        return spec

    def dependents(self, module_id: str) -> list[ModuleSpec]:
        return [s for s in self.all() if module_id in s.compatibility.depends_on]

    def register(self, spec: ModuleSpec) -> None:
        with self._lock:
            self._validate(spec)
            self._specs[spec.id] = spec
            if not self._wire:
                return
            try:
                _connect(spec)
            except Exception:
                # Never leave a half-installed module behind.
                self.unregister(spec.id)
                raise

    def register_many(self, specs: Sequence[ModuleSpec]) -> None:
        with self._lock:
            pending = [s for s in specs if s.id not in self._specs]
            for spec in self.load_order(pending):
                self.register(spec)

    def unregister(self, module_id: str) -> None:
        """Remove a module from the process. Installed deployments never do this."""
        with self._lock:
            spec = self._specs.pop(module_id, None)
            if spec is not None and self._wire:
                _disconnect(spec)

    @contextmanager
    def installed(self, *specs: ModuleSpec) -> Iterator[None]:
        """Register `specs` for the duration of a block, e.g. one test."""
        added = [s for s in specs if s.id not in self._specs]
        try:
            self.register_many(added)
            yield
        finally:
            for spec in reversed(added):
                self.unregister(spec.id)

    def load_order(self, specs: Sequence[ModuleSpec]) -> list[ModuleSpec]:
        """Sort `specs` so dependencies come first, rejecting cycles and missing modules."""
        by_id: dict[str, ModuleSpec] = {}
        for spec in specs:
            if spec.id in by_id:
                raise ValueError(f"Duplicate module id {spec.id!r}")
            by_id[spec.id] = spec

        ordered: dict[str, ModuleSpec] = {}

        def visit(spec: ModuleSpec, stack: tuple[str, ...]) -> None:
            if spec.id in ordered:
                return
            if spec.id in stack:
                cycle = " -> ".join((*stack[stack.index(spec.id) :], spec.id))
                raise ValueError(f"Circular module dependency detected: {cycle}")
            for dep in spec.compatibility.depends_on:
                if dep in by_id:
                    visit(by_id[dep], (*stack, spec.id))
                elif dep not in self._specs:
                    raise ValueError(f"Module {spec.id!r} depends on unregistered module {dep!r}")
            ordered[spec.id] = spec

        for spec in specs:
            visit(spec, ())
        return list(ordered.values())

    def _validate(self, spec: ModuleSpec) -> None:
        if not _ID_RE.match(spec.id):
            raise ValueError(f"Invalid module id {spec.id!r} (expected {_ID_RE.pattern})")
        if spec.id in self._specs:
            raise ValueError(f"Module {spec.id!r} already registered")
        parse_version(spec.version)
        if spec.id not in BUILTIN_MODULE_IDS:
            _validate_external(spec)
        _validate_declarations(spec)
        if not satisfies(CORE_API_VERSION, spec.compatibility.core_api):
            raise ValueError(
                f"Module {spec.id!r} requires core API {spec.compatibility.core_api!r}, "
                f"but core API is {CORE_API_VERSION!r}"
            )
        problem = _dependency_problem(spec, self._specs)
        if problem:
            raise ValueError(problem)
        self._reject_collisions(spec)

    def _reject_collisions(self, spec: ModuleSpec) -> None:
        """Two modules must not claim one page or one AI tool name: the later one would
        silently never be reachable."""
        pages = {r.path: s.id for s in self.all() for r in s.frontend_routes}
        tools = {t.name: s.id for s in self.all() for t in s.ai_tools}
        own_pages = [r.path for r in spec.frontend_routes]
        own_tools = [t.name for t in spec.ai_tools]
        for kind, taken, own in (("page", pages, own_pages), ("AI tool", tools, own_tools)):
            for name in own:
                if name in taken:
                    raise ValueError(
                        f"Module {spec.id!r} {kind} {name!r} is already used by {taken[name]!r}"
                    )
            if len(own) != len(set(own)):
                raise ValueError(f"Module {spec.id!r} declares a {kind} twice")


def _connect(spec: ModuleSpec) -> None:
    register_module_permissions(
        spec.id,
        spec.access.permissions,
        default_role_grants=dict(spec.access.default_role_grants),
        forbidden_token_scopes=spec.access.forbidden_token_scopes,
    )
    for metric in spec.operations.backlog_metrics:
        observability.register_backlog_query(metric.name, metric.sql, doc=metric.help)
    telegram.register_default_group_events(spec.id, spec.events.default_group_events)
    if spec.hooks.on_member_deactivated is not None:
        domain_events.subscribe(domain_events.MEMBER_DEACTIVATED, spec.hooks.on_member_deactivated)
    if spec.hooks.on_register is not None:
        spec.hooks.on_register()


def _disconnect(spec: ModuleSpec) -> None:
    unregister_module_permissions(spec.id)
    telegram.unregister_default_group_events(spec.id)
    for metric in spec.operations.backlog_metrics:
        observability.unregister_backlog_query(metric.name)
    if spec.hooks.on_member_deactivated is not None:
        domain_events.unsubscribe(
            domain_events.MEMBER_DEACTIVATED, spec.hooks.on_member_deactivated
        )
