"""The module ids the agent gates on must be the ones the platform registers. The
sandbox platform cannot catch a mismatch by itself, so read the real declarations."""

import ast
from pathlib import Path

from app.evaluations.sandbox_platform import ALL_EMPLOYEE, FakePlatform
from app.tools import catalog

PLATFORM_MODULES = Path(__file__).parents[2] / "platform-api" / "app" / "modules"


def registered_ids() -> set[str]:
    ids = set()
    for path in PLATFORM_MODULES.glob("*/__init__.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "ModuleSpec":
                ids |= {k.value.value for k in node.keywords if k.arg == "id"}
    return ids


def test_agent_module_ids_are_the_platforms():
    assert set(catalog.MODULE_IDS) == registered_ids()
    assert {t.module for t in catalog.TOOLS.values() if t.module} <= registered_ids()


def test_sandbox_reports_enabled_modules():
    platform = FakePlatform()
    token, _, _ = platform.user(ALL_EMPLOYEE)
    assert set(platform.sessions[token]["enabled_modules"]) == registered_ids()
