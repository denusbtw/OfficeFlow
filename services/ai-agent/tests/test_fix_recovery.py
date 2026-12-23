"""Interrupted or unanswered executions report what is known and can be resumed."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import update

from app.db import get_sessionmaker
from app.models import Run
from tests.test_agent import propose, setup_org


def confirm(api, act):
    return api.post(f"ai/actions/{act['id']}/confirm", {"proposal_hash": act["proposal_hash"]})


def test_unanswered_write_is_reported_as_unknown_and_resumes(organizer, platform):
    setup_org(platform)
    conv, run = propose(organizer, platform)
    act = run["action"]
    platform.fail_once[r"POST /events"] = 504
    body = confirm(organizer, act).json()
    assert body["status"] == "EXECUTING" and body["error_code"] == "outcome_unknown", body
    assert body["action"]["resumable"] is True
    last = organizer.get(f"ai/conversations/{conv}").json()["messages"][-1]["content"]
    assert "not known" in last and "Nothing was created" not in last

    done = organizer.post(f"ai/actions/{act['id']}/resume").json()
    assert done["status"] == "DONE", done
    assert [k for k, _ in platform.writes].count("event") == 1
    resources = done["result"]["verification"]["resources"]
    assert {"event", "booking", "food_session", "expense"} <= set(resources)
    assert all(r["verified"] for r in resources.values())
    assert organizer.post(f"ai/actions/{act['id']}/resume").status_code == 409


def test_crash_can_be_retried_at_once_and_keeps_record_when_permission_revoked(organizer, platform):
    setup_org(platform)
    _, run = propose(organizer, platform)
    act = run["action"]
    platform.fail_once[r"POST /food/sessions"] = RuntimeError("killed")
    assert confirm(organizer, act).status_code == 500
    stored = organizer.get(f"ai/runs/{run['id']}").json()
    assert stored["error_code"] == "execution_interrupted" and stored["action"]["resumable"]

    prof = platform.sessions[organizer.token]
    prof["organization_permissions"].remove("finance.create_request")
    body = confirm(organizer, act).json()
    assert body["status"] == "FAILED" and body["error_code"] == "permission_denied", body
    steps = {s["step"] for s in body["action"]["results"]["steps"] if s["status"] == "done"}
    assert {"create_event_draft", "prepare_booking_request"} <= steps
    msg = organizer.get(f"ai/conversations/{body['conversation_id']}").json()["messages"][-1]
    assert "Already completed on the platform" in msg["content"]
    assert "Nothing was created" not in msg["content"]


def test_unrunning_execution_is_not_taken_over(organizer, platform):
    setup_org(platform)
    _, run = propose(organizer, platform)
    act = run["action"]
    platform.fail_once[r"POST /food/sessions"] = RuntimeError("killed")
    confirm(organizer, act)
    with get_sessionmaker()() as db:  # as if the process died without recording anything
        db.execute(update(Run).values(error_code=None, updated_at=datetime.now(UTC)))
        db.commit()
    r = confirm(organizer, act)
    assert r.status_code == 409 and r.json()["error"]["code"] == "execution_in_progress"
    with get_sessionmaker()() as db:
        db.execute(update(Run).values(updated_at=datetime.now(UTC) - timedelta(days=2)))
        db.commit()
    abandoned = organizer.get(f"ai/runs/{run['id']}").json()
    assert abandoned["status"] == "FAILED" and abandoned["error_code"] == "execution_abandoned"
