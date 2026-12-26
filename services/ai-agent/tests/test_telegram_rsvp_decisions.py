"""Real AI action gate in Postgres. Model-only test is explicit opt-in."""

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.agents import telegram_rsvp as graph
from app.agents import telegram_rsvp_decisions as d
from app.config import get_settings
from app.db import get_sessionmaker
from app.errors import Conflict, NotFound
from app.models import Action
from app.providers import llm
from app.security.access import Access


@pytest.fixture
def scope(employee, platform):
    a = Access.from_platform(dict(platform.sessions[employee.token], enabled_modules=["events"]))
    c = d.Contract(
        action_id=uuid.uuid4(),
        account_id=uuid.uuid4(),
        user_id=a.user_id,
        organization_id=a.organization_id,
        event_id=uuid.uuid4(),
        event_version=3,
        participant_revision="1" * 64,
        choice="ACCEPTED",
        expires_at=datetime.now(UTC) + timedelta(minutes=3),
    )
    return a, c


@pytest.mark.parametrize("decision", ["confirm", "cancel"])
def test_authoritative_action_transition_is_exact_owner_bound(scope, decision):
    a, c = scope
    with get_sessionmaker().begin() as db:
        digest = d.persist(db, a, c.account_id, c)
    with get_sessionmaker()() as db:
        with pytest.raises(NotFound):
            d.decide(db, a, uuid.uuid4(), c, decision)
        with pytest.raises(NotFound):
            d.decide(db, a, c.account_id, c.model_copy(update={"choice": "DECLINED"}), decision)
        response = d.decide(db, a, c.account_id, c, decision)
        assert response["proposal_hash"] == digest
        assert d.decide(db, a, c.account_id, c, decision) == response
        with pytest.raises(Conflict):
            d.decide(db, a, c.account_id, c, "cancel" if decision == "confirm" else "confirm")
        assert db.get(Action, c.action_id).status == (
            "CONFIRMED" if decision == "confirm" else "REJECTED"
        )


@pytest.mark.skipif(
    os.getenv("OFFICEFLOW_RUN_NATIVE_OLLAMA_TEST") != "1", reason="requires real local Ollama model"
)
def test_real_model_selects_visible_event_and_explicit_choice(monkeypatch):
    settings = get_settings()
    for k, v in {
        "llm_provider": "ollama",
        "llm_model": "qwen3:4b-instruct",
        "llm_base_url": "http://127.0.0.1:11434",
        "llm_timeout": 120.0,
    }.items():
        monkeypatch.setattr(settings, k, v)
    llm.get_chat_model.cache_clear()
    try:
        result = graph.suggest(
            graph.Request(
                question="Я точно беру участь у навчанні з безпеки; підтвердь мою участь.",
                visible_events=[
                    graph.EventLabel(title="Навчання з безпеки", starts_at="2027-01-05T10:00:00Z"),
                    graph.EventLabel(title="Огляд логістики", starts_at="2027-01-08T15:00:00Z"),
                ],
            )
        )
        assert result == graph.Selection(event_index=1, choice="ACCEPTED")
    finally:
        llm.get_chat_model.cache_clear()


def test_private_rpc_rejects_unsigned_and_public_session(app, monkeypatch):
    from fastapi.testclient import TestClient

    client = TestClient(app, raise_server_exceptions=False)
    url = "/internal/v1/telegram-rsvp/stage"
    monkeypatch.delenv("AI_TELEGRAM_RSVP_SECRET", raising=False)
    assert client.post(url, json={}).status_code == 404
    monkeypatch.setenv("AI_TELEGRAM_RSVP_SECRET", "isolated-test-authentication-key-not-for-live")
    assert client.post(url, json={}).status_code == 401
    assert (
        client.post(url, json={}, headers={"Authorization": "Bearer synthetic-test"}).status_code
        == 401
    )
