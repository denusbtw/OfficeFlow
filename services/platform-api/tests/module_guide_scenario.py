"""Run by test_module_guide.py in its own process, with the guide's module installed."""

import json
import os
import sys
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.core.db import get_engine  # noqa: E402
from app.main import app  # noqa: E402
from tests.conftest import Api, add_member, create_org, signup_login  # noqa: E402


def _entry(api: Api) -> dict:
    items = api.get("modules/manifest").json()["modules"]
    return next(m for m in items if m["id"] == "lost_found")


def _actions(api: Api) -> list[str]:
    return [a["label"] for a in _entry(api)["frontend_routes"][0]["row_actions"]]


def _tools(api: Api) -> list[str]:
    tools = api.get("organizations/current/ai-tools").json()
    return [t["name"] for t in tools if t["module_id"] == "lost_found"]


def _column(sql: str) -> list[str]:
    with get_engine().connect() as conn:
        return list(conn.scalars(text(sql)))


def scenario() -> dict:
    admin = signup_login(app, name="Admin")
    create_org(admin)
    employee = add_member(admin, name="Employee")
    facts: dict = {
        "admin_sees_actions": _actions(admin),
        "employee_sees_actions": _actions(employee),
        "ai_tools": _tools(employee),
    }

    settings = admin.patch("modules/lost_found", {"settings": {"default_place": "Front desk"}})
    assert settings.status_code == 200, settings.text
    bad = admin.patch("modules/lost_found", {"settings": {"no_such_setting": 1}})
    facts["bad_setting"] = bad.status_code

    item = employee.post("lost-found/items", {"title": "Umbrella"})
    assert item.status_code == 201, item.text
    facts["place_from_settings"] = item.json()["place"]
    facts["health_metrics"] = _entry(admin)["health"]["metrics"]
    back = f"lost-found/items/{item.json()['id']}/return"
    facts["employee_return_status"] = employee.post(back).status_code
    assert admin.post(back).json()["status"] == "RETURNED"
    facts["events"] = _column(
        "SELECT event_type FROM integration.outbox_events "
        "WHERE event_type LIKE 'lost_found.%' ORDER BY event_type"
    )
    facts["audit"] = _column(
        "SELECT action FROM audit.audit_events WHERE action LIKE 'lost_found.%' ORDER BY id"
    )

    states: list[str] = []

    def move(state: str, **extra) -> int:
        r = admin.patch("modules/lost_found", {"lifecycle_state": state, **extra})
        if r.status_code == 200:
            states.append(r.json()["lifecycle_state"])
        return r.status_code

    move("DISABLED")
    facts["disabled_api"] = employee.get("lost-found/items").status_code
    facts["tools_when_disabled"] = _tools(employee)
    move("ENABLED")
    move("ARCHIVED")
    facts["uninstall_without_confirm"] = move("UNINSTALLED")
    move("UNINSTALLED", confirm=True)
    move("ENABLED")
    facts["states"] = states
    facts["rows_after_reinstall"] = employee.get("lost-found/items").json()["total"]

    stranger = signup_login(app, name="Stranger")
    create_org(stranger)
    facts["foreign_rows"] = stranger.get("lost-found/items").json()["total"]
    facts["row_security"] = _column(
        "SELECT relrowsecurity FROM pg_class WHERE relname = 'lost_found_items'"
    )[0]
    return facts


if __name__ == "__main__":
    with TestClient(app):  # runs startup, which creates the module's table
        result = scenario()
    Path(os.environ["SCENARIO_OUT"]).write_text(json.dumps(result), "utf-8")
