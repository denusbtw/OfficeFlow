"""End-to-end tests for zero-core-edit third-party module SDK, discovery, lifecycle,
permissions, AI tool catalog, and offboarding hooks using `examples.inventory_module.plugin`."""

import pytest
from fastapi.testclient import TestClient

from app.core import db as dbmod
from app.core import modules
from app.core.config import get_settings
from app.core.modules import Compatibility, ModuleSpec
from tests.conftest import add_member


def _membership_id(admin, user) -> str:
    members = admin.get("organizations/current/members", params={"limit": 200}).json()["items"]
    return next(m["membership_id"] for m in members if m["user_id"] == user.user_id)


def test_topological_sort_and_cycle_detection():
    def _dummy_router():
        from fastapi import APIRouter

        return APIRouter()

    a = ModuleSpec(
        id="mod_a",
        version="1.0.0",
        description="A",
        router_factory=_dummy_router,
        compatibility=Compatibility(depends_on={"mod_b": ">=1.0.0"}),
    )
    b = ModuleSpec(id="mod_b", version="1.0.0", description="B", router_factory=_dummy_router)
    ordered = modules.registry.load_order([a, b])
    assert [s.id for s in ordered] == ["mod_b", "mod_a"]

    c1 = ModuleSpec(
        id="cyc_1",
        version="1.0.0",
        description="C1",
        router_factory=_dummy_router,
        compatibility=Compatibility(depends_on={"cyc_2": ">=1.0.0"}),
    )
    c2 = ModuleSpec(
        id="cyc_2",
        version="1.0.0",
        description="C2",
        router_factory=_dummy_router,
        compatibility=Compatibility(depends_on={"cyc_1": ">=1.0.0"}),
    )
    with pytest.raises(ValueError, match="Circular module dependency"):
        modules.registry.load_order([c1, c2])

    bad_compat = ModuleSpec(
        id="bad_compat",
        version="1.0.0",
        compatibility=Compatibility(core_api=">=2.0.0"),
        description="future core",
        router_factory=_dummy_router,
    )
    with pytest.raises(ValueError, match="requires core API"):
        modules.register(bad_compat)


def test_transitive_enabled_modules(admin):
    def _dummy_router():
        from fastapi import APIRouter

        return APIRouter()

    p = ModuleSpec(id="t_parent", version="1.0.0", description="P", router_factory=_dummy_router)
    c = ModuleSpec(
        id="t_child",
        version="1.0.0",
        description="C",
        router_factory=_dummy_router,
        compatibility=Compatibility(depends_on={"t_parent": ">=1.0.0"}),
    )
    modules.register_many([c, p])
    try:
        from app.core.models import ModuleConfiguration

        dbmod.get_engine()
        # Simulate parent disabled directly in DB while child row still defaults to enabled
        with dbmod._SessionLocal() as db:
            db.add(
                ModuleConfiguration(
                    organization_id=admin.org,
                    module_id="t_parent",
                    enabled=False,
                    lifecycle_state="DISABLED",
                    settings={},
                )
            )
            db.commit()
            eff = modules.enabled_modules(db, __import__("uuid").UUID(admin.org))
            assert "t_parent" not in eff
            assert "t_child" not in eff
    finally:
        modules.unregister("t_child")
        modules.unregister("t_parent")


def test_third_party_inventory_module_via_extra_modules_zero_core_edits(admin, monkeypatch):
    """Load `examples.inventory_module.plugin` via OFFICEFLOW_EXTRA_MODULES, create its
    own table, exercise custom permissions, lifecycle state machine, AI tools, and offboarding."""
    monkeypatch.setenv("OFFICEFLOW_EXTRA_MODULES", "examples.inventory_module.plugin")
    get_settings.cache_clear()

    try:
        from app.main import create_app

        plugin_app = create_app()
        modules.migrate_modules(dbmod.get_engine())  # what startup does
        emp = add_member(admin, name="Bob Borrower")
        om = add_member(admin, roles=[{"role": "office_manager"}], name="Olena Ops")

        def _client_for(api):
            c = TestClient(plugin_app)
            c.cookies = api.client.cookies
            h = {"X-Organization-Id": api.org, "X-CSRF-Token": api.csrf}
            return c, h

        ac, ah = _client_for(admin)
        ec, eh = _client_for(emp)
        oc, oh = _client_for(om)

        # 1. Module metadata, settings_schema, frontend_routes, ai_tools exposed
        mods = {
            m["id"]: m for m in ac.get("/api/v1/organizations/current/modules", headers=ah).json()
        }
        assert "inventory" in mods
        inv_meta = mods["inventory"]
        assert inv_meta["lifecycle_state"] == "ENABLED"
        assert inv_meta["enabled"] is True
        assert "max_items_per_user" in inv_meta["settings_schema"]["properties"]
        assert inv_meta["frontend_routes"][0]["path"] == "/inventory"
        assert inv_meta["ai_tools"][0]["name"] == "list_inventory_items"

        # 2. my-access includes enabled_modules & dynamic permissions
        emp_access = ec.get("/api/v1/organizations/current/my-access", headers=eh).json()
        assert "inventory" in emp_access["enabled_modules"]
        assert "inventory.view" in emp_access["organization_permissions"]
        assert "inventory.checkout" in emp_access["organization_permissions"]
        assert "inventory.manage" not in emp_access["organization_permissions"]

        # 3. AI tools endpoint returns inventory tool when enabled
        ai_tools = ec.get("/api/v1/organizations/current/ai-tools", headers=eh).json()
        assert any(t["name"] == "list_inventory_items" for t in ai_tools)

        # 4. Forbidden token scope respected dynamically
        r = ac.post(
            "/api/v1/api-tokens",
            json={"name": "bad-inv-bot", "scopes": ["inventory.manage"]},
            headers=ah,
        )
        assert r.status_code == 422
        r = ac.post(
            "/api/v1/api-tokens",
            json={"name": "ok-inv-bot", "scopes": ["inventory.view"]},
            headers=ah,
        )
        assert r.status_code == 201

        # 5. Permissions enforced: employee cannot create item, office_manager can
        assert (
            ec.post(
                "/api/v1/inventory/items",
                json={"asset_tag": "LAP-001", "name": "MacBook Pro 16"},
                headers=eh,
            ).status_code
            == 403
        )
        created = oc.post(
            "/api/v1/inventory/items",
            json={"asset_tag": "LAP-001", "name": "MacBook Pro 16"},
            headers=oh,
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]

        # Employee checks out laptop
        co = ec.post(f"/api/v1/inventory/items/{item_id}/checkout", headers=eh)
        assert co.status_code == 200 and co.json()["status"] == "CHECKED_OUT"

        # 6. Lifecycle: ENABLED -> DISABLED -> ENABLED -> ARCHIVED -> UNINSTALLED (confirm required)
        r = ac.patch("/api/v1/modules/inventory", json={"enabled": False}, headers=ah)
        assert r.status_code == 200 and r.json()["lifecycle_state"] == "DISABLED"
        assert ec.get("/api/v1/inventory/items", headers=eh).status_code == 403
        # AI tool disappears when disabled
        ai_tools = ec.get("/api/v1/organizations/current/ai-tools", headers=eh).json()
        assert not any(t["name"] == "list_inventory_items" for t in ai_tools)

        # Re-enable: data preserved!
        r = ac.patch("/api/v1/modules/inventory", json={"enabled": True}, headers=ah)
        assert r.status_code == 200 and r.json()["lifecycle_state"] == "ENABLED"
        items = ec.get("/api/v1/inventory/items", headers=eh).json()
        assert len(items) == 1 and items[0]["status"] == "CHECKED_OUT"

        # Archive
        r = ac.post(
            "/api/v1/modules/inventory/lifecycle",
            json={"lifecycle_state": "ARCHIVED"},
            headers=ah,
        )
        assert r.status_code == 200 and r.json()["lifecycle_state"] == "ARCHIVED"
        assert r.json()["enabled"] is False
        assert ec.get("/api/v1/inventory/items", headers=eh).status_code == 403

        # Uninstall without confirm -> 422
        r = ac.patch(
            "/api/v1/modules/inventory",
            json={"lifecycle_state": "UNINSTALLED"},
            headers=ah,
        )
        assert (
            r.status_code == 422 and r.json()["error"]["code"] == "uninstall_confirmation_required"
        )

        # Uninstall with confirm=True -> 200, data & audit preserved
        r = ac.patch(
            "/api/v1/modules/inventory",
            json={"lifecycle_state": "UNINSTALLED", "confirm": True},
            headers=ah,
        )
        assert r.status_code == 200 and r.json()["lifecycle_state"] == "UNINSTALLED"
        assert r.json()["enabled"] is False

        # Re-enable and verify offboarding hook auto-returns laptop when Bob is deactivated!
        assert (
            ac.post(
                "/api/v1/modules/inventory/lifecycle",
                json={"lifecycle_state": "ENABLED"},
                headers=ah,
            ).status_code
            == 200
        )
        bob_mid = _membership_id(admin, emp)
        r = ac.patch(
            f"/api/v1/organizations/current/members/{bob_mid}",
            json={"status": "DEACTIVATED"},
            headers=ah,
        )
        assert r.status_code == 200
        after_items = oc.get("/api/v1/inventory/items", headers=oh).json()
        assert after_items[0]["status"] == "AVAILABLE"
        assert after_items[0]["checked_out_by_user_id"] is None
        assert "Auto-returned on member offboarding" in after_items[0]["notes"]
    finally:
        modules.unregister("inventory")
        get_settings.cache_clear()
        with dbmod.get_engine().begin() as conn:
            conn.exec_driver_sql("DROP TABLE IF EXISTS inventory_items CASCADE")
