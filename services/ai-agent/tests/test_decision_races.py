"""Two sessions of one person, or a crash, at the moment a run is decided or streamed."""

import uuid

import pytest
from langgraph.types import Command

from app.agents import service
from app.db import get_sessionmaker
from app.errors import Conflict
from app.graphs import planner
from app.models import Action, Conversation, Run
from app.platform.client import PlatformClient
from app.security.access import Access, Caller
from tests.test_agent import propose, setup_org


@pytest.fixture
def proposed(organizer, platform):
    setup_org(platform)
    conv, run = propose(organizer, platform)
    assert run["status"] == "AWAITING_CONFIRMATION"
    access = Access.from_platform(platform.sessions[organizer.token])
    client = PlatformClient(organizer.token, organizer.org, organizer.csrf)
    return Caller(access, client, None), uuid.UUID(conv), run


def confirm(organizer, run):
    act = run["action"]
    return organizer.post(
        f"ai/actions/{act['id']}/confirm", {"proposal_hash": act["proposal_hash"]}
    )


def test_a_confirmed_run_cannot_be_cancelled_from_a_stale_view(organizer, proposed):
    caller, _, run = proposed
    run_id = uuid.UUID(run["id"])
    with get_sessionmaker()() as db:
        seen = db.get(Run, run_id)  # held: the session keeps showing what it read first
        assert seen.status == "AWAITING_CONFIRMATION"
        assert confirm(organizer, run).json()["status"] == "DONE"
        with pytest.raises(Conflict):
            service.cancel(db, caller, run_id)
    assert organizer.get(f"ai/runs/{run_id}").json()["status"] == "DONE"


def test_a_new_message_does_not_supersede_a_proposal_confirmed_meanwhile(organizer, proposed):
    caller, conv, run = proposed
    run_id = uuid.UUID(run["id"])
    with get_sessionmaker()() as db:
        seen = db.get(Run, run_id)
        assert seen.status == "AWAITING_CONFIRMATION"
        assert confirm(organizer, run).json()["status"] == "DONE"
        service.post_message(db, caller, db.get(Conversation, conv), "What is our meal policy?")
    assert organizer.get(f"ai/runs/{run_id}").json()["status"] == "DONE"


def test_a_crash_after_rejection_leaves_the_run_closed(organizer, proposed, monkeypatch):
    caller, _, run = proposed

    class Killed(BaseException):
        pass

    class Dying:
        def invoke(self, command, *_args, **_kw):
            assert isinstance(command, Command)
            raise Killed

    monkeypatch.setattr(planner, "compiled", Dying)
    with get_sessionmaker()() as db, pytest.raises(Killed):
        service.reject(db, caller, uuid.UUID(run["action"]["id"]))
    with get_sessionmaker()() as db:
        assert db.get(Action, uuid.UUID(run["action"]["id"])).status == "REJECTED"
        closed = db.get(Run, uuid.UUID(run["id"]))
        assert closed.status == "REJECTED" and closed.finished_at is not None


def test_a_stream_that_breaks_does_not_leave_the_run_running(organizer, platform, monkeypatch):
    def broken(*_args, **_kw):
        raise RuntimeError("unexpected")
        yield

    monkeypatch.setattr(service.rag, "stream_answer", broken)
    conv = organizer.conversation()
    r = organizer.post(f"ai/conversations/{conv}/messages/stream", {"content": "Meal policy?"})
    assert "event: done" in r.text and "unexpected" not in r.text
    with get_sessionmaker()() as db:
        [run] = db.query(Run).filter(Run.conversation_id == uuid.UUID(conv)).all()
        assert (run.status, run.error_code) == ("FAILED", "internal_error")
    shown = organizer.get(f"ai/conversations/{conv}").json()["messages"]
    assert [m["run_id"] for m in shown] == [str(run.id)] * 2
