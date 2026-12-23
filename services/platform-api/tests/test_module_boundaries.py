"""ADR-0021, decision 3: modules reach each other only through `app.core.contracts`
and events, so any of them can be read, changed or removed on its own."""

import ast
import pathlib
import re

import pytest

from app.core import contracts

MODULES = pathlib.Path(__file__).parents[1] / "app" / "modules"
# Event names are the published language between modules, not a dependency on code.
# Only the declared foreign keys may name another module's tables (ADR-0026).
TABLE = re.compile(r"\b(events|booking|finance|food)\.([a-z_]+)\b")
FOREIGN_KEYS = {
    ("booking", "events.events"),
    ("finance", "events.events"),
    ("food", "events.events"),
    ("food", "finance.categories"),
    ("food", "finance.expense_requests"),
}


def _imports(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative imports hide the boundary"
            yield from (f"{node.module}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Import):
            yield from (a.name for a in node.names)


def _files():
    return [(p.parent.name, p) for p in sorted(MODULES.glob("*/*.py"))]


def test_no_module_imports_another():
    bad = [
        (str(path.relative_to(MODULES)), target)
        for owner, path in _files()
        for target in _imports(ast.parse(path.read_text()))
        if target.startswith("app.modules.") and target.split(".")[2] != owner
    ]
    assert bad == []


def test_only_declared_foreign_keys_name_another_modules_tables():
    from app.core.db import Base

    tables = {t.fullname for t in Base.metadata.tables.values()}
    found = set()
    for owner, path in _files():
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for schema, table in TABLE.findall(node.value):
                    name = f"{schema}.{table}"
                    if schema != owner and name in tables:
                        assert path.name == "models.py", f"{path}:{node.lineno} reads {name}"
                        found.add((owner, name))
    assert found == FOREIGN_KEYS


def test_contracts_are_provided_with_the_declared_signatures(app):
    import inspect

    for protocol, provider in (
        (contracts.EventsContract, contracts.events()),
        (contracts.FinanceContract, contracts.finance()),
    ):
        for name, declared in inspect.getmembers(protocol, inspect.isfunction):
            if name.startswith("_"):
                continue
            want = [p for p in inspect.signature(declared).parameters.values()][1:]
            have = inspect.signature(getattr(provider, name)).parameters.values()
            assert [(p.name, p.kind) for p in want] == [(p.name, p.kind) for p in have], name


def test_a_missing_provider_is_a_clear_error(monkeypatch):
    monkeypatch.setattr(contracts, "_providers", {})
    with pytest.raises(RuntimeError, match="finance"):
        contracts.finance()


def test_core_does_not_hardcode_module_default_group_events():
    """D-004: Core telegram module must not hardcode domain event names."""
    core_dir = pathlib.Path(__file__).parents[1] / "app" / "core"
    src = (core_dir / "telegram.py").read_text()
    assert "events.event_published" not in src
    assert "events.event_cancelled" not in src
