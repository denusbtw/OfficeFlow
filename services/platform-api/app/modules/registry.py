"""Zero-core-edit module loader & plugin discovery.

Loads built-in modules plus any third-party modules declared via:
1. `OFFICEFLOW_EXTRA_MODULES` (comma-separated Python module paths)
2. Python package entry points in group `"officeflow.modules"`
"""

import importlib
import importlib.metadata
import logging
from typing import Any

from app.core import modules
from app.core.config import get_settings
from app.core.modules import ModuleSpec

log = logging.getLogger("officeflow.modules")


def _extract_spec(obj: Any, source: str) -> ModuleSpec:
    if isinstance(obj, ModuleSpec):
        return obj
    if hasattr(obj, "SPEC") and isinstance(obj.SPEC, ModuleSpec):
        return obj.SPEC
    if hasattr(obj, "get_spec") and callable(obj.get_spec):
        spec = obj.get_spec()
        if isinstance(spec, ModuleSpec):
            return spec
    if callable(obj):
        spec = obj()
        if isinstance(spec, ModuleSpec):
            return spec
    raise ValueError(f"Plugin {source!r} did not expose a ModuleSpec")


def discover_specs() -> list[ModuleSpec]:
    from app.modules import booking, events, finance, food

    specs: list[ModuleSpec] = [events.SPEC, booking.SPEC, finance.SPEC, food.SPEC]

    def _add(spec: ModuleSpec) -> None:
        # The same object may be listed twice (env var and entry point); a different
        # module reusing an id must stop startup instead of being silently ignored.
        for known in specs:
            if known.id == spec.id:
                if known is not spec:
                    raise ValueError(f"Duplicate module id {spec.id!r}")
                return
        specs.append(spec)

    extra_raw = get_settings().extra_modules
    for mod_path in filter(None, (p.strip() for p in extra_raw.split(","))):
        _add(_extract_spec(importlib.import_module(mod_path), mod_path))

    for ep in importlib.metadata.entry_points(group="officeflow.modules"):
        _add(_extract_spec(ep.load(), f"entry_point:{ep.name}"))

    return specs


def load_all() -> list[ModuleSpec]:
    specs = discover_specs()
    modules.register_many(specs)
    return specs
