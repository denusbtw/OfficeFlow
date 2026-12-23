"""The typed module SDK: contracts, semantic versions, registry isolation and wiring."""

import json
import os
import threading
from pathlib import Path

import pytest
from fastapi import APIRouter
from pydantic import ValidationError
from sqlalchemy import text

from app.core import db as core_db
from app.core import domain_events, modules, observability
from app.core.module_registry import ModuleRegistry
from app.core.module_versions import satisfies
from app.core.modules import (
    AccessContract,
    AiTool,
    BacklogMetric,
    Compatibility,
    EventContract,
    FrontendRoute,
    HealthReport,
    LifecycleHooks,
    ModuleSpec,
    Operations,
    RowAction,
    ToolParameter,
)
from app.core.permissions import all_permissions


def _spec(module_id: str = "sdk_t", version: str = "1.0.0", **kw) -> ModuleSpec:
    return ModuleSpec(
        id=module_id, version=version, description="t", router_factory=APIRouter, **kw
    )


# ------------------------------------------------------------------ versions (AR-03)


@pytest.mark.parametrize(
    ("version", "constraint", "expected"),
    [
        ("1.0.0", ">=1.0.0,<2.0.0", True),
        ("1.10.0", ">=1.9.0", True),  # numeric, not text order
        ("2.0.0", ">=1.0.0,<2.0.0", False),
        ("1.2.3+build.7", "==1.2.3", True),  # build metadata has no precedence
        ("1.0.0-rc.1", ">=1.0.0", False),
        ("2.0.0-alpha", ">=1.0.0,<2.0.0", False),  # a 2.x preview is not the 1.x API
        ("2.0.0-rc.2", ">=2.0.0-rc.1,<3.0.0", True),
        ("2.0.0-rc.1", ">=2.0.0-rc.2", False),
        ("2.0.0-rc.11", ">2.0.0-rc.2", True),
        ("2.0.0", ">=2.0.0-rc.1", True),
        ("1.0.1", "!=1.0.0", True),
        ("1.0.0", ">=1.0.0,!=1.0.0", False),
    ],
)
def test_version_ranges_follow_semver_precedence(version, constraint, expected):
    assert satisfies(version, constraint) is expected


@pytest.mark.parametrize(
    "bad", ["1", "1.0", "01.0.0", "1.0.0-01", "1.0.0-", "v1.0.0", "", "1.0.0 "]
)
def test_malformed_versions_are_rejected(bad):
    with pytest.raises(ValueError, match="Invalid semantic version"):
        modules.register(_spec(version=bad))


# ----------------------------------------------------------------- contracts (AR-04)


@pytest.mark.parametrize(
    "build",
    [
        lambda: FrontendRoute(path="/x", label="X", api_prefix="x/items"),  # unknown key
        lambda: FrontendRoute(path="javascript:alert(1)", label="X"),
        lambda: FrontendRoute(path="/x", label="X", api_list_path="../auth/me"),
        lambda: FrontendRoute(path="/x", label="X", api_list_path="https://evil.example/x"),
        lambda: FrontendRoute(path="/x", label="X", columns=("a",)),  # table without a source
        lambda: FrontendRoute(path="/x", label="X", api_list_path="x", api_create_path="x"),
        lambda: RowAction(label="Go", path_template="x/items/go"),  # no {id}
        lambda: AiTool(name="t1", description="d", method="GET", path="/internal/x"),
        lambda: AiTool(name="t1", description="d", method="GET", path="/api/v1/../x"),
        lambda: AiTool(
            name="t1", description="d", method="POST", path="/api/v1/x", side_effect="read"
        ),
        lambda: ToolParameter(name="Bad Name", type="string", description="d"),
        lambda: ToolParameter(name="n", type="object", description="d"),
        lambda: AiTool(  # the placeholder is not declared
            name="t1",
            description="d",
            method="POST",
            path="/api/v1/x/{item_id}",
            parameters=(ToolParameter(name="note", type="string", description="d"),),
        ),
        lambda: AiTool(  # a placeholder cannot be left out
            name="t1",
            description="d",
            method="GET",
            path="/api/v1/x/{item_id}",
            parameters=(
                ToolParameter(name="item_id", type="string", description="d", required=False),
            ),
        ),
        lambda: AiTool(  # the same name twice
            name="t1",
            description="d",
            method="GET",
            path="/api/v1/x",
            parameters=(ToolParameter(name="a", type="string", description="d"),) * 2,
        ),
        lambda: HealthReport(status="fine"),
    ],
)
def test_malformed_manifest_entries_fail_at_import(build):
    with pytest.raises(ValidationError):
        build()


def test_a_tool_written_for_core_api_1_0_still_loads():
    tool = AiTool(name="t1", description="d", method="GET", path="/api/v1/x/{item_id}")
    assert tool.parameters == ()


@pytest.mark.parametrize(
    ("kw", "message"),
    [
        ({"events": EventContract(emits=("other.happened",))}, "must be named"),
        ({"events": EventContract(default_group_events=("sdk_t.x",))}, "not emitted"),
        (
            {
                "ai_tools": (
                    AiTool(
                        name="t1",
                        description="d",
                        method="GET",
                        path="/api/v1/x",
                        required_permission="sdk_t.typo",
                    ),
                )
            },
            "unknown permissions",
        ),
        (
            {
                "ai_tools": (
                    AiTool(name="list_events", description="d", method="GET", path="/api/v1/x"),
                )
            },
            "already used by 'events'",
        ),
        ({"frontend_routes": (FrontendRoute(path="/events", label="X"),)}, "already used"),
    ],
)
def test_inconsistent_declarations_are_rejected(app, kw, message):
    with pytest.raises(ValueError, match=message):
        modules.register(_spec(**kw))
    assert modules.registry.find("sdk_t") is None


# ------------------------------------------------------------------ registry (AR-02)


def test_registries_are_independent(app):
    lab = ModuleRegistry(wire=False)
    lab.register(_spec("lab_only", access=AccessContract(permissions=frozenset({"lab_only.view"}))))
    assert [s.id for s in lab.all()] == ["lab_only"]
    assert modules.registry.find("lab_only") is None
    assert "lab_only.view" not in all_permissions()


def test_failed_registration_leaves_nothing_behind(app):
    def left(db, payload):
        raise AssertionError("must not be subscribed")

    def explode():
        raise RuntimeError("broken plugin")

    spec = _spec(
        access=AccessContract(permissions=frozenset({"sdk_t.view"})),
        operations=Operations(
            backlog_metrics=(BacklogMetric(name="sdk_t_open", help="h", sql="SELECT 1"),)
        ),
        hooks=LifecycleHooks(on_register=explode, on_member_deactivated=left),
    )
    with pytest.raises(RuntimeError, match="broken plugin"):
        modules.register(spec)
    assert modules.registry.find("sdk_t") is None
    assert "sdk_t.view" not in all_permissions()
    assert b"sdk_t_open" not in observability.metrics_payload()[0]
    domain_events.publish(None, domain_events.MEMBER_DEACTIVATED + ".none", {})
    assert left not in domain_events._subscribers[domain_events.MEMBER_DEACTIVATED]


def test_installed_block_restores_the_registry(app):
    child = _spec("sdk_child", compatibility=Compatibility(depends_on={"sdk_t": ">=1.0.0"}))
    before = [s.id for s in modules.registered()]
    with modules.registry.installed(child, _spec()):
        assert [s.id for s in modules.registered()] == [*before, "sdk_t", "sdk_child"]
    assert [s.id for s in modules.registered()] == before


# ------------------------------------------------------------- behaviour in production


def test_broken_health_check_does_not_poison_the_manifest(admin):
    def bad(db, org_id):
        db.execute(text("SELECT * FROM no_such_table"))

    after = _spec(
        "sdk_after",
        operations=Operations(health_check=lambda db, org: HealthReport(metrics={"n": 1})),
    )
    with modules.registry.installed(_spec(operations=Operations(health_check=bad)), after):
        r = admin.get("modules/manifest")
    assert r.status_code == 200, r.text
    health = {m["id"]: m["health"] for m in r.json()["modules"]}
    assert health["sdk_t"] == {"status": "degraded", "detail": "ProgrammingError", "metrics": {}}
    assert health["sdk_after"] == {"status": "ok", "detail": None, "metrics": {"n": 1}}


def test_broken_module_metric_does_not_hide_platform_metrics(app, database):
    broken = BacklogMetric(name="sdk_t_backlog", help="h", sql="SELECT * FROM no_such_table")
    with modules.registry.installed(_spec(operations=Operations(backlog_metrics=(broken,)))):
        body = observability.metrics_payload()[0]
    assert b"officeflow_outbox_pending" in body
    assert b"sdk_t_backlog" not in body


def test_dependency_checks_are_serialized_per_organization(admin):
    """Disabling a module and enabling its dependent at once must not both succeed."""
    child = _spec(
        "sdk_child",
        enabled_by_default=False,
        compatibility=Compatibility(depends_on={"sdk_t": ">=1.0.0"}),
    )
    with modules.registry.installed(_spec(), child):
        for _ in range(8):
            assert admin.patch("modules/sdk_child", {"enabled": False}).status_code == 200
            assert admin.patch("modules/sdk_t", {"enabled": True}).status_code == 200
            gate = threading.Barrier(2)
            codes: dict[str, int] = {}

            def move(module_id: str, enabled: bool, gate=gate, codes=codes) -> None:
                gate.wait()
                r = admin.patch(f"modules/{module_id}", {"enabled": enabled})
                codes[module_id] = r.status_code

            threads = [
                threading.Thread(target=move, args=("sdk_t", False)),
                threading.Thread(target=move, args=("sdk_child", True)),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            assert sorted(codes.values()) == [200, 409], codes


def test_manifest_hides_controls_the_caller_may_not_use(admin):
    from examples.visitor_log_module.plugin import SPEC
    from tests.conftest import add_member

    try:
        with modules.registry.installed(SPEC):
            modules.migrate_modules(core_db.get_engine())
            employee = add_member(admin)

            def page(api):
                items = {m["id"]: m for m in api.get("modules/manifest").json()["modules"]}
                return items["visitor_log"]["frontend_routes"][0]

            assert [a["label"] for a in page(admin)["row_actions"]] == ["Check in", "Check out"]
            assert page(admin)["api_create_path"] == "visitor-log/entries"
            assert page(employee)["row_actions"] == []  # needs visitor_log.checkin
            assert page(employee)["api_create_path"] == "visitor-log/entries"
    finally:
        with core_db.get_engine().begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS visitor_entries CASCADE"))


WEB_FIXTURE = Path(__file__).parents[3] / "apps/web/src/test/visitorLogRoute.json"


def test_web_portal_tests_use_the_real_example_manifest():
    """The web test renders this file. If the contract or the example changes, both fail."""
    from examples.visitor_log_module.plugin import SPEC

    route = SPEC.frontend_routes[0].model_dump(mode="json")
    if os.environ.get("UPDATE_FIXTURES"):
        WEB_FIXTURE.write_text(json.dumps(route, ensure_ascii=False, indent=2) + "\n", "utf-8")
    assert json.loads(WEB_FIXTURE.read_text("utf-8")) == route
