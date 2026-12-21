def test_people_only_and_session_required(organizer, platform):
    r = organizer.get("ai/conversations", headers={"Authorization": "Bearer oft_x"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "tokens_not_accepted"
    organizer.client.cookies.clear()
    assert organizer.get("ai/conversations").status_code == 401


def test_csrf_enforced_by_platform_on_unsafe_methods(organizer):
    r = organizer.post("ai/conversations", {}, csrf=False)
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
    assert organizer.get("ai/conversations", csrf=False).status_code == 200


def test_wrong_organization_is_not_found(organizer):
    r = organizer.get(
        "ai/conversations", headers={"X-Organization-Id": "00000000-0000-0000-0000-000000000000"}
    )
    assert r.status_code == 404


def test_conversations_are_private(app, platform, organizer, employee):
    conv = organizer.conversation()
    organizer.ask(conv, "What is the meal policy?")
    assert employee.get(f"ai/conversations/{conv}").status_code == 404
    assert employee.get("ai/conversations").json() == []
    r = employee.post(f"ai/conversations/{conv}/messages", {"content": "hi"})
    assert r.status_code == 404
    run_id = organizer.get(f"ai/conversations/{conv}").json()["messages"][1]["run_id"]
    assert employee.get(f"ai/runs/{run_id}").status_code == 404


def test_platform_paths_are_allowlisted():
    import pytest

    from app.platform.client import PlatformClient
    from app.tools import catalog

    c = PlatformClient(session_token="t", organization_id="o")
    for bad in ("http://evil/x", "/a/../b", "//evil.com/x", "/x?y=1"):
        with pytest.raises(ValueError):
            c.request("GET", bad)
    with pytest.raises(ValueError):
        catalog._id("../../admin")
    assert all(t.side_effect in ("read", "write") for t in catalog.TOOLS.values())
    writes = {n for n, t in catalog.TOOLS.items() if t.side_effect == "write"}
    assert all(catalog.TOOLS[n].permission for n in writes)


def test_status_reports_test_implementation(organizer):
    body = organizer.get("ai/status").json()
    assert body["model"] == {
        "provider": "fake",
        "model": "deterministic-test",
        "test_implementation": True,
    }


def test_access_department_scope_and_enabled_modules(app, platform):
    import uuid

    from app.security.access import Access
    from tests.conftest import Api

    dept_a = uuid.uuid4()
    dept_b = uuid.uuid4()
    acc = Access(
        user_id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        timezone="UTC",
        currency="UAH",
        department_id=dept_a,
        roles=(("department_manager", dept_a),),
        organization_permissions=frozenset({"ai.use_tools"}),
        department_permissions={dept_a: frozenset({"events.create"})},
        enabled_modules=frozenset({"events", "bookings"}),
    )
    # Org-wide grant satisfies any department and None.
    assert acc.has("ai.use_tools") is True
    assert acc.has("ai.use_tools", dept_b) is True
    # Dept-scoped grant satisfies ONLY matching department (or explicit any_department=True).
    assert acc.has("events.create", dept_a) is True
    assert acc.has("events.create", dept_b) is False
    assert acc.has("events.create") is False
    assert acc.has("events.create", any_department=True) is True
    # Enabled modules check.
    assert acc.module_enabled("events") is True
    assert acc.module_enabled("food") is False

    # End-to-end: disabled bookings module blocks room search.
    limited = Api(
        app,
        platform,
        ["ai.use_tools", "events.create", "bookings.create"],
        enabled_modules=["events"],
    )
    conv = limited.conversation()
    out = limited.ask(conv, "Find a free meeting room on 2027-01-10 at 10:00 for 5 people")
    assert out["run"]["status"] == "FAILED" and out["run"]["error_code"] == "module_disabled"
