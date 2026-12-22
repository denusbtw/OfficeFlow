from fastapi import APIRouter, Depends

from app.core import modules
from app.core.modules import Compatibility, ModuleSpec, require_enabled
from tests.conftest import add_member


def test_list_modules(admin):
    mods = {m["id"]: m for m in admin.get("modules").json()}
    assert mods["events"]["enabled"] and mods["booking"]["enabled"]
    assert mods["events"]["settings"] == {
        "require_approval_for_all": False,
        "max_capacity": None,
        "auto_lifecycle": True,
        "reminder_hours_before": 24,
    }


def test_disabled_module_is_enforced_at_api_and_data_retained(admin):
    r = admin.post("resources", {"resource_type": "ROOM", "name": "Room A", "capacity": 6})
    assert r.status_code == 201
    assert admin.patch("modules/booking", {"enabled": False}).status_code == 200
    r = admin.get("resources")
    assert r.status_code == 403 and r.json()["error"]["code"] == "module_disabled"
    assert admin.patch("modules/booking", {"enabled": True}).status_code == 200
    assert [x["name"] for x in admin.get("resources").json()] == ["Room A"]


def test_module_settings_validated(admin):
    r = admin.patch("modules/events", {"settings": {"require_approval_for_all": "maybe"}})
    assert r.status_code == 422
    r = admin.patch("modules/events", {"settings": {"unknown": 1}})
    assert r.status_code == 422
    r = admin.patch("modules/events", {"settings": {"require_approval_for_all": True}})
    assert r.status_code == 200 and r.json()["settings"]["require_approval_for_all"] is True


def test_only_admin_configures_modules(admin):
    emp = add_member(admin)
    assert emp.patch("modules/booking", {"enabled": False}).status_code == 403


def test_extension_contract(app, admin):
    """A new module plugs in through ModuleSpec alone, gets dependency checks and
    API-level enforcement without touching other modules."""

    def router():
        r = APIRouter()

        @r.get("/demo-ping")
        def ping(ctx=Depends(require_enabled("demo"))):
            return {"org": str(ctx.org_id)}

        return r

    spec = ModuleSpec(
        id="demo",
        version="0.0.1",
        description="contract test",
        router_factory=router,
        compatibility=Compatibility(depends_on={"events": ">=1.0.0,<2.0.0"}),
    )
    modules.register(spec)
    try:
        from fastapi.testclient import TestClient

        from app.main import create_app

        local = create_app()
        client = TestClient(local)
        client.cookies = admin.client.cookies
        h = {"X-Organization-Id": admin.org, "X-CSRF-Token": admin.csrf}
        assert client.get("/api/v1/demo-ping", headers=h).status_code == 200
        # Disabling a dependency is refused while the dependent is enabled.
        r = client.patch("/api/v1/modules/events", json={"enabled": False}, headers=h)
        assert r.status_code == 409 and r.json()["error"]["code"] == "module_has_dependents"
        assert (
            client.patch("/api/v1/modules/demo", json={"enabled": False}, headers=h).status_code
            == 200
        )
        assert client.get("/api/v1/demo-ping", headers=h).status_code == 403
        assert (
            client.patch("/api/v1/modules/events", json={"enabled": False}, headers=h).status_code
            == 200
        )
        r = client.patch("/api/v1/modules/demo", json={"enabled": True}, headers=h)
        assert r.status_code == 409 and r.json()["error"]["code"] == "module_dependency_disabled"
    finally:
        modules.unregister("demo")


def test_module_archive_and_uninstall_preserve_historical_resources(admin):
    created = admin.post(
        "resources", {"resource_type": "ROOM", "name": "Retained room", "capacity": 6}
    )
    assert created.status_code == 201, created.text
    resource_id = created.json()["id"]
    for state in ("ARCHIVED", "UNINSTALLED"):
        changed = admin.patch("modules/booking", {"lifecycle_state": state, "confirm": True})
        assert changed.status_code == 200, changed.text
        assert changed.json()["lifecycle_state"] == state
        blocked = admin.get("resources")
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == "module_disabled"
        restored = admin.patch("modules/booking", {"enabled": True})
        assert restored.status_code == 200, restored.text
        assert restored.json()["lifecycle_state"] == "ENABLED"
        resources = admin.get("resources")
        assert resources.status_code == 200, resources.text
        assert any(
            row["id"] == resource_id and row["name"] == "Retained room" for row in resources.json()
        )
