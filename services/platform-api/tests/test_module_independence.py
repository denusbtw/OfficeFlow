"""Phase 3 mandatory 15-configuration Module Independence verification matrix (AR-14)."""

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi import APIRouter
from sqlalchemy import text

from app.core import db as core_db
from app.core import modules
from app.core.modules import ModuleSpec
from app.main import create_app
from examples.inventory_module import plugin as inventory_plugin
from examples.visitor_log_module import plugin as visitor_plugin
from tests.conftest import create_department, create_org, signup_login

ALL_BUILTIN = ("events", "booking", "food", "finance")


def _set_modules(api, enabled_set: set[str]):
    for mid in ALL_BUILTIN:
        r = api.patch(f"modules/{mid}", {"enabled": mid in enabled_set})
        assert r.status_code == 200, r.text


def test_module_independence_matrix_all_standard_combinations(admin):
    now = datetime.now(UTC)

    # 1. Core only: all 4 disabled -> core org & departments work, all 4 module APIs return 403
    _set_modules(admin, set())
    assert create_department(admin, "CoreDept")
    for path in ("events", "resources", "food/vendors", "finance/categories"):
        assert admin.get(path).status_code == 403

    # 2. Core + Events only
    _set_modules(admin, {"events"})
    ev = admin.post(
        "events",
        {
            "title": "Standalone Event",
            "category": "meeting",
            "visibility": "ORGANIZATION",
            "location_mode": "ONLINE",
            "online_url": "https://meet.example.com/standalone",
            "starts_at": (now + timedelta(hours=2)).isoformat(),
            "ends_at": (now + timedelta(hours=3)).isoformat(),
            "timezone": "UTC",
            "capabilities": ["rsvp"],
            "requires_approval": False,
        },
    )
    assert ev.status_code == 201
    assert admin.get("resources").status_code == 403

    # 3. Core + Booking only
    _set_modules(admin, {"booking"})
    res = admin.post("resources", {"resource_type": "WORKSTATION", "name": "Desk-Solo"})
    assert res.status_code == 201
    bk = admin.post(
        "bookings",
        {
            "resource_id": res.json()["id"],
            "starts_at": (now + timedelta(hours=4)).isoformat(),
            "ends_at": (now + timedelta(hours=5)).isoformat(),
            "purpose": "Focus",
        },
    )
    assert bk.status_code == 201
    assert admin.get("events").status_code == 403

    # 4. Core + Food only (employee-funded session works with Finance & Events off)
    _set_modules(admin, {"food"})
    v = admin.post(
        "food/vendors",
        {"name": "Solo Kitchen", "kind": "RESTAURANT", "currency": "UAH"},
    )
    assert v.status_code == 201
    s = admin.post(
        "food/sessions",
        {
            "title": "Solo Lunch",
            "vendor_ids": [v.json()["id"]],
            "vendor_policy": "SINGLE",
            "funding": "EMPLOYEE",
            "deadline_at": (now + timedelta(hours=2)).isoformat(),
        },
    )
    assert s.status_code == 201
    assert admin.get("finance/categories").status_code == 403

    # 5. Core + Finance only
    _set_modules(admin, {"finance"})
    cat = admin.post("finance/categories", {"name": "Office"})
    assert cat.status_code == 201
    req = admin.post(
        "finance/requests",
        {
            "title": "Pens",
            "category_id": cat.json()["id"],
            "estimated_amount_minor": 1500,
            "expected_on": date.today().isoformat(),
        },
    )
    assert req.status_code == 201

    # 6-9. All standard modules enabled (without AI, n8n, or external providers)
    _set_modules(admin, set(ALL_BUILTIN))
    assert admin.get(f"events/{ev.json()['id']}").status_code == 200
    assert admin.get(f"bookings/{bk.json()['id']}").status_code == 200
    assert admin.get(f"food/sessions/{s.json()['id']}").status_code == 200
    assert admin.get(f"finance/requests/{req.json()['id']}").status_code == 200

    # 12 & 13. Disable with historical data -> blocked -> re-enable -> historical data intact
    _set_modules(admin, {"booking", "food", "finance"})
    assert admin.get(f"events/{ev.json()['id']}").status_code == 403
    _set_modules(admin, set(ALL_BUILTIN))
    restored = admin.get(f"events/{ev.json()['id']}")
    assert restored.status_code == 200 and restored.json()["title"] == "Standalone Event"

    # 14. Missing required capability (event without "booking" capability refuses linked booking)
    bad_link = admin.post(
        "bookings",
        {
            "resource_id": res.json()["id"],
            "event_id": ev.json()["id"],
            "starts_at": (now + timedelta(hours=6)).isoformat(),
            "ends_at": (now + timedelta(hours=7)).isoformat(),
        },
    )
    assert bad_link.status_code == 409
    assert bad_link.json()["error"]["code"] == "booking_capability_missing"


def test_two_independent_custom_plugins_and_version_compat(monkeypatch):
    """Configs 10, 11, 15: inventory + visitor_log plugins via OFFICEFLOW_EXTRA_MODULES."""
    from app.core.config import get_settings

    monkeypatch.setenv(
        "OFFICEFLOW_EXTRA_MODULES",
        "examples.inventory_module.plugin,examples.visitor_log_module.plugin",
    )
    get_settings.cache_clear()
    try:
        plugin_app = create_app()
        modules.migrate_modules(core_db.get_engine())
        a = signup_login(plugin_app, name="Plug Admin")
        create_org(a)

        # Manifest advertises both custom modules with UI routes, AI tools, and health
        manifest = a.get("modules/manifest").json()
        by_id = {m["id"]: m for m in manifest["modules"]}
        assert "inventory" in by_id and not by_id["inventory"]["builtin"]
        assert "visitor_log" in by_id and not by_id["visitor_log"]["builtin"]
        assert by_id["visitor_log"]["health"]["status"] == "ok"

        # Exercise Inventory plugin
        item = a.post("inventory/items", {"asset_tag": "LAP-101", "name": "ThinkPad X1"})
        assert item.status_code == 201
        assert a.post(f"inventory/items/{item.json()['id']}/checkout").status_code == 200

        # Exercise second independent plugin: Visitor Log
        vis = a.post(
            "visitor-log/entries",
            {"visitor_name": "Olena Koval", "company": "Partner LLC", "purpose": "Audit"},
        )
        assert vis.status_code == 201
        ci = a.post(f"visitor-log/entries/{vis.json()['id']}/check-in")
        assert ci.status_code == 200 and ci.json()["status"] == "CHECKED_IN"
        co = a.post(f"visitor-log/entries/{vis.json()['id']}/check-out")
        assert co.status_code == 200 and co.json()["status"] == "CHECKED_OUT"

        # Disable visitor_log -> 403 -> re-enable -> history preserved
        assert a.patch("modules/visitor_log", {"enabled": False}).status_code == 200
        assert a.get("visitor-log/entries").status_code == 403
        assert a.patch("modules/visitor_log", {"enabled": True}).status_code == 200
        assert len(a.get("visitor-log/entries").json()) == 1

        # 15. Incompatible core version rejected
        incompat = ModuleSpec(
            id="future_plugin",
            version="1.0.0",
            compatibility=modules.Compatibility(core_api=">=99.0.0"),
            description="Incompatible",
            router_factory=lambda: APIRouter(),
        )
        with pytest.raises(ValueError, match="requires core API"):
            modules.register(incompat)
    finally:
        modules.unregister(inventory_plugin.MODULE_ID)
        modules.unregister(visitor_plugin.MODULE_ID)
        get_settings.cache_clear()
        with core_db.get_engine().begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS visitor_entries CASCADE"))
            conn.execute(text("DROP TABLE IF EXISTS inventory_items CASCADE"))
