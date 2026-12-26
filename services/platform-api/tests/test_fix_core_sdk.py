"""Module SDK guard rails, lifecycle transitions and module-owned tables."""

import os

import psycopg
import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.core import modules
from app.core.config import get_settings
from app.core.modules import AccessContract, Compatibility, LifecycleHooks, ModuleSpec
from app.core.permissions import Perm, Role
from app.modules import registry
from tests.conftest import TEST_URL


def _spec(module_id: str, **kw) -> ModuleSpec:
    return ModuleSpec(
        id=module_id, version="1.0.0", description="t", router_factory=APIRouter, **kw
    )


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        (_spec("Bad Id/.."), "Invalid module id"),
        (
            _spec("plug", access=AccessContract(permissions=frozenset({Perm.FINANCE_APPROVE}))),
            "must be",
        ),
        (_spec("plug", access=AccessContract(permissions=frozenset({"other.view"}))), "must be"),
        (
            _spec(
                "plug",
                access=AccessContract(
                    default_role_grants={Role.EMPLOYEE: frozenset({"organization.manage"})}
                ),
            ),
            "does not declare",
        ),
    ],
)
def test_unsafe_specs_are_rejected(spec, message):
    with pytest.raises(ValueError, match=message):
        modules.register(spec)
    assert spec.id not in {s.id for s in modules.registered()}


def test_every_dependency_states_a_valid_version_range():
    # A dependency and its range are one entry, so a range for an undeclared dependency
    # can no longer be written; an empty or malformed range is refused.
    for bad in ("", "1.0.0", ">=1", "~1.2.0", ">=1.0.0,"):
        spec = _spec("versioned", compatibility=Compatibility(depends_on={"events": bad}))
        with pytest.raises(ValueError, match="version"):
            modules.register(spec)
        assert spec.id not in {s.id for s in modules.registered()}


def test_plugin_reusing_a_builtin_id_stops_discovery(monkeypatch):
    import sys
    import types

    fake = types.ModuleType("fake_food_plugin")
    fake.SPEC = _spec("food")
    monkeypatch.setitem(sys.modules, "fake_food_plugin", fake)
    monkeypatch.setenv("OFFICEFLOW_EXTRA_MODULES", "fake_food_plugin")
    get_settings.cache_clear()
    try:
        with pytest.raises(ValueError, match="Duplicate module id 'food'"):
            registry.discover_specs()
    finally:
        monkeypatch.delenv("OFFICEFLOW_EXTRA_MODULES")
        get_settings.cache_clear()


def test_lifecycle_transitions_are_guarded(admin):
    changes: list[tuple[str, str]] = []
    modules.register(
        _spec(
            "lifecycle_t",
            hooks=LifecycleHooks(
                on_state_change=lambda db, org, old, new: changes.append((old, new))
            ),
        )
    )
    try:

        def move(**body):
            return admin.patch("modules/lifecycle_t", body)

        assert move(lifecycle_state="UNINSTALLED", confirm=True).status_code == 200
        r = move(lifecycle_state="ARCHIVED")
        assert r.status_code == 409, r.text
        assert r.json()["error"]["code"] == "invalid_lifecycle_transition"
        assert move(enabled=False).json()["lifecycle_state"] == "UNINSTALLED"
        assert move(lifecycle_state="INSTALLED").status_code == 200
        assert move(enabled=True).status_code == 200
        assert move(enabled=True).status_code == 200  # no-op, no second hook call
        assert move(lifecycle_state="INSTALLED").status_code == 409
        assert changes == [
            ("ENABLED", "UNINSTALLED"),
            ("UNINSTALLED", "INSTALLED"),
            ("INSTALLED", "ENABLED"),
        ]
    finally:
        modules.unregister("lifecycle_t")


def test_plugin_tables_are_created_at_startup(database):
    from app.main import create_app
    from examples.inventory_module import plugin

    url = TEST_URL.replace("+psycopg", "")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS public.inventory_items")
    added = plugin.SPEC.id not in {s.id for s in modules.registered()}
    if added:
        modules.register(plugin.SPEC)
    try:
        with TestClient(create_app()), psycopg.connect(url) as conn:
            found = conn.execute("SELECT to_regclass('public.inventory_items')").fetchone()[0]
        assert found == "inventory_items", os.environ["OFFICEFLOW_DATABASE_URL"]
    finally:
        if added:
            modules.unregister(plugin.SPEC.id)


def test_image_ships_the_example_plugin():
    dockerfile = os.path.join(os.path.dirname(__file__), "..", "Dockerfile")
    with open(dockerfile, encoding="utf-8") as f:
        assert "COPY examples ./examples" in f.read()
