"""The assistant runs the tools of installed modules: reads at once, writes after a
confirmation, nothing twice."""

import uuid
from datetime import UTC, datetime

import httpx
import pytest

from app.agents import module_tools
from app.db import get_sessionmaker
from app.evaluations.sandbox_platform import ALL_EMPLOYEE
from app.models import Action
from app.tools import catalog
from tests.conftest import Api

VISITOR = str(uuid.uuid4())
TOOLS = [
    {
        "module_id": "visitor_log",
        "name": "list_visitors",
        "description": "List registered office visitors",
        "method": "GET",
        "path": "/api/v1/visitor-log/entries",
        "parameters": [
            {"name": "day", "type": "date", "description": "Which day", "required": False}
        ],
    },
    {
        "module_id": "visitor_log",
        "name": "register_visitor",
        "description": "Register an expected office visitor",
        "method": "POST",
        "path": "/api/v1/visitor-log/entries",
        "required_permission": "visitor_log.manage",
        "parameters": [
            {"name": "visitor_name", "type": "string", "description": "Full name of the visitor"},
            {"name": "company", "type": "string", "description": "Company", "required": False},
        ],
    },
]


@pytest.fixture
def visitors(platform):
    """A plugin's API: remembers what it was asked."""
    platform.ai_tools = TOOLS
    calls = []

    def entries(q, body, prof):
        calls.append(("GET", dict(q)))
        row = {"id": VISITOR, "visitor_name": "Ada", "status": "EXPECTED", "host_user_id": "x"}
        return httpx.Response(200, json={"items": [row], "total": 1, "limit": 50, "offset": 0})

    def register(q, body, prof):
        calls.append(("POST", body))
        return httpx.Response(201, json={"id": VISITOR, "status": "EXPECTED", **body})

    platform.custom_routes[("GET", "/visitor-log/entries")] = entries
    platform.custom_routes[("POST", "/visitor-log/entries")] = register
    return calls


@pytest.fixture
def user(app, platform, visitors):
    return Api(
        app,
        platform,
        [*ALL_EMPLOYEE, "visitor_log.manage"],
        enabled_modules=[*catalog.MODULE_IDS, "visitor_log"],
    )


def say(api, text, conversation=None):
    return api.ask(conversation or api.conversation(), text)["run"]


def test_a_read_answers_with_the_modules_own_data(user, visitors):
    run = say(user, "list visitors day: 2026-12-22")
    assert run["status"] == "ANSWERED"
    assert visitors == [("GET", {"day": "2026-12-22"})]
    reply = user.get(f"ai/conversations/{run['conversation_id']}").json()["messages"][-1]
    assert reply["content"] == (
        "List registered office visitors:\n- visitor name: Ada; status: EXPECTED"
    )
    trace = user.get(f"ai/runs/{run['id']}").json()["tool_calls"]
    assert [(t["tool"], t["side_effect"], t["status"]) for t in trace] == [
        ("list_visitors", "read", "OK")
    ]


def test_a_write_asks_for_what_is_missing_then_for_a_confirmation(user, visitors):
    run = say(user, "register visitor")
    assert run["status"] == "NEEDS_INPUT"
    assert run["result"]["data"]["missing"] == ["visitor_name"]
    run = say(user, "visitor_name: Ada Lovelace, company: Engines", run["conversation_id"])
    assert run["status"] == "AWAITING_CONFIRMATION"
    given = {"visitor_name": "Ada Lovelace", "company": "Engines"}
    assert run["action"]["proposal"]["arguments"] == given
    assert visitors == []

    action = run["action"]
    path = f"ai/actions/{action['id']}/confirm"
    assert user.post(path, {"proposal_hash": "0" * 64}).status_code == 409
    done = user.post(path, {"proposal_hash": action["proposal_hash"]}).json()
    assert done["status"] == "DONE" and done["action"]["status"] == "EXECUTED"
    assert visitors == [("POST", given)]
    assert user.post(path, {"proposal_hash": action["proposal_hash"]}).status_code == 409
    assert len(visitors) == 1


def proposed(user):
    run = say(user, "register visitor, visitor_name: Ada")
    return run["action"]


def test_a_rejected_write_never_happens(user, visitors):
    action = proposed(user)
    assert user.post(f"ai/actions/{action['id']}/reject").json()["status"] == "REJECTED"
    assert visitors == []


def test_a_permission_lost_before_the_confirmation_stops_the_write(user, visitors, platform):
    action = proposed(user)
    platform.sessions[user.token]["organization_permissions"].remove("visitor_log.manage")
    done = user.post(
        f"ai/actions/{action['id']}/confirm", {"proposal_hash": action["proposal_hash"]}
    ).json()
    assert (done["status"], done["error_code"]) == ("FAILED", "tool_unavailable")
    assert visitors == []


def test_a_write_without_an_answer_is_reported_and_not_repeated(user, visitors, platform):
    action = proposed(user)

    def lost(q, body, prof):
        visitors.append(("POST", body))
        return httpx.Response(
            502, json={"error": {"code": "bad_gateway", "message": "no answer", "details": None}}
        )

    platform.custom_routes[("POST", "/visitor-log/entries")] = lost
    path = f"ai/actions/{action['id']}"
    done = user.post(f"{path}/confirm", {"proposal_hash": action["proposal_hash"]}).json()
    assert (done["status"], done["error_code"]) == ("FAILED", "outcome_unknown")
    before = len(visitors)
    assert user.post(f"{path}/resume").status_code == 409
    assert len(visitors) == before


def test_a_crash_during_the_write_does_not_run_it_again(user, visitors, monkeypatch):
    action = proposed(user)

    def crash(*args, **kwargs):
        raise RuntimeError("the process died")

    with monkeypatch.context() as m:
        m.setattr(module_tools, "run", crash)
        body = {"proposal_hash": action["proposal_hash"]}
        assert user.post(f"ai/actions/{action['id']}/confirm", body).status_code == 500
    with get_sessionmaker()() as db:
        assert db.get(Action, uuid.UUID(action["id"])).status == "CONFIRMED"
    done = user.post(f"ai/actions/{action['id']}/resume").json()
    assert (done["status"], done["error_code"]) == ("FAILED", "outcome_unknown")
    assert visitors == []


def test_organizations_without_extra_modules_pay_nothing(app, platform, visitors):
    plain = Api(app, platform, ALL_EMPLOYEE)
    run = say(plain, "list visitors")
    assert run["intent"]["intent"] != module_tools.INTENT
    assert visitors == []


def test_values_must_fit_their_declared_type():
    tool = catalog.validate_dynamic_tool(
        {
            "module_id": "m",
            "name": "make_it",
            "description": "Make",
            "method": "POST",
            "path": "/api/v1/m/{item_id}/make",
            "parameters": [
                {"name": "item_id", "type": "string", "description": "Item"},
                {"name": "count", "type": "integer", "description": "Count"},
                {"name": "on", "type": "date", "description": "Day"},
                {"name": "urgent", "type": "boolean", "description": "Urgent"},
            ],
        }
    )
    bad = {"item_id": "../admin", "count": "2.5", "on": "soon", "urgent": "yes", "other": 1}
    assert module_tools.valid_arguments(tool, bad) == {}
    good = {"item_id": VISITOR, "count": "2", "on": "2026-12-22", "urgent": False}
    fixed = module_tools.valid_arguments(tool, good)
    assert fixed == {**good, "count": 2}
    assert module_tools.split(tool, fixed) == {
        "path_params": {"item_id": VISITOR},
        "body": {"count": 2, "on": "2026-12-22", "urgent": False},
    }


def test_an_invented_tool_name_is_no_tool(monkeypatch):
    tool = catalog.validate_dynamic_tool(TOOLS[1])
    monkeypatch.setattr(
        module_tools,
        "complete_json",
        lambda *a, **k: module_tools.Selection(tool="delete_everything", arguments={}),
    )
    now = datetime.now(UTC)
    assert module_tools.select("x", now=now, tools={tool.name: tool}, prior=None) is None
