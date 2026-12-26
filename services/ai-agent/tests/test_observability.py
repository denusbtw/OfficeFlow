"""Metrics, health split and log hygiene for the AI service (ADR-0019)."""

import re

from fastapi.testclient import TestClient

from app.config import get_settings
from tests.test_agent import plan_msg, setup_org


def _value(text: str, name: str, **labels) -> float:
    want = sorted(f'{k}="{v}"' for k, v in labels.items())
    for m in re.finditer(rf"^{re.escape(name)}(?:\{{(.*?)\}})? (\S+)$", text, re.M):
        if sorted(filter(None, (m.group(1) or "").split(","))) == want:
            return float(m.group(2))
    return 0.0


def test_metrics_count_runs_tools_and_llm_calls(app, organizer, platform):
    client = TestClient(app)
    before = client.get("/metrics").text
    setup_org(platform)
    conv = organizer.conversation()
    out = organizer.ask(conv, plan_msg())
    assert out["run"]["status"] == "AWAITING_CONFIRMATION"
    text = client.get("/metrics").text
    assert _value(
        text, "officeflow_ai_runs_total", kind="agent", status="awaiting_confirmation"
    ) == (
        _value(before, "officeflow_ai_runs_total", kind="agent", status="awaiting_confirmation") + 1
    )
    assert _value(
        text, "officeflow_ai_tool_calls_total", tool="find_available_rooms", result="ok"
    ) > (_value(before, "officeflow_ai_tool_calls_total", tool="find_available_rooms", result="ok"))
    assert "officeflow_ai_run_duration_seconds_bucket" in text
    assert _value(text, "officeflow_ai_llm_up") == 1.0  # fake provider is always "up"
    # The user's words never become label values.
    assert "team building" not in text.lower()


def test_indexing_counter(organizer):
    client = TestClient(organizer.client.app)
    ok = _value(client.get("/metrics").text, "officeflow_ai_indexing_total", result="ok")
    r = organizer.upload(
        "Travel policy", "# Travel\n\nTrains are preferred for trips under 500 km."
    )
    assert r.status_code == 201, r.text
    assert (
        _value(client.get("/metrics").text, "officeflow_ai_indexing_total", result="ok") == ok + 1
    )


def test_readiness_is_separate_from_llm_availability(app, monkeypatch):
    client = TestClient(app)
    assert client.get("/readyz").json() == {"status": "ready"}
    assert client.get("/llmz").status_code == 200  # fake provider
    s = get_settings()
    monkeypatch.setattr(s, "llm_provider", "ollama")
    monkeypatch.setattr(s, "llm_base_url", "http://127.0.0.1:9")  # nothing listens here
    r = client.get("/llmz")
    assert r.status_code == 503 and r.json()["llm"] == "down"
    # The application itself stays ready.
    assert client.get("/readyz").status_code == 200


def test_metrics_token(app, monkeypatch):
    from pydantic import SecretStr

    monkeypatch.setattr(get_settings(), "metrics_token", SecretStr("tok-123"))
    from app.main import create_app

    client = TestClient(create_app())
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer tok-123"}).status_code == 200


def test_llmz_verifies_ollama_models_in_tags(app, monkeypatch):
    import httpx

    s = get_settings()
    monkeypatch.setattr(s, "llm_provider", "ollama")
    monkeypatch.setattr(s, "embedding_provider", "ollama")
    monkeypatch.setattr(s, "llm_base_url", "http://ollama.local:11434")
    monkeypatch.setattr(s, "embedding_base_url", "http://ollama.local:11434")
    monkeypatch.setattr(s, "llm_model", "qwen3:4b-instruct")
    monkeypatch.setattr(s, "embedding_model", "mxbai-embed-large")

    tags = {"models": [{"name": "qwen3:4b-instruct"}]}

    def fake_get(url, **kw):
        return httpx.Response(200, json=tags)

    monkeypatch.setattr(httpx, "get", fake_get)
    client = TestClient(app)
    r = client.get("/llmz")
    assert r.status_code == 503 and "mxbai-embed-large" in r.json()["detail"]

    tags["models"].append({"name": "mxbai-embed-large:latest"})
    r2 = client.get("/llmz")
    assert r2.status_code == 200 and r2.json()["llm"] == "up"


def test_llm_post_timeout_metric_records_timeout(monkeypatch):
    import time

    import pytest
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from app.observability import metrics_payload
    from app.providers import llm

    class SlowOk(FakeListChatModel):
        def _call(self, *a, **k):
            time.sleep(0.05)
            return '{"ok": true}'

    s = get_settings()
    monkeypatch.setattr(s, "llm_timeout", 0.01)
    llm.OVERRIDE = SlowOk(responses=['{"ok": true}'])
    before = metrics_payload()[0].decode()
    with pytest.raises(llm.LLMTimeout):
        llm._invoke("sys", "usr")
    after = metrics_payload()[0].decode()
    assert (
        _value(after, "officeflow_ai_llm_calls_total", provider="override", result="timeout")
        == _value(before, "officeflow_ai_llm_calls_total", provider="override", result="timeout")
        + 1
    )
    assert _value(after, "officeflow_ai_llm_calls_total", provider="override", result="ok") == (
        _value(before, "officeflow_ai_llm_calls_total", provider="override", result="ok")
    )


def test_confirm_and_reject_record_run_metrics(app, organizer, platform):
    client = TestClient(app)
    setup_org(platform)
    before = client.get("/metrics").text
    conv = organizer.conversation()
    out = organizer.ask(conv, plan_msg())
    act = out["run"]["action"]
    assert (
        organizer.post(
            f"ai/actions/{act['id']}/confirm", {"proposal_hash": act["proposal_hash"]}
        ).status_code
        == 200
    )
    out2 = organizer.ask(organizer.conversation(), plan_msg())
    act2 = out2["run"]["action"]
    assert organizer.post(f"ai/actions/{act2['id']}/reject").status_code == 200
    after = client.get("/metrics").text
    assert (
        _value(after, "officeflow_ai_runs_total", kind="agent", status="done")
        == _value(before, "officeflow_ai_runs_total", kind="agent", status="done") + 1
    )
    assert (
        _value(after, "officeflow_ai_runs_total", kind="agent", status="rejected")
        == _value(before, "officeflow_ai_runs_total", kind="agent", status="rejected") + 1
    )


def test_production_rejects_test_providers():
    import pytest

    from app.config import Settings

    for llm, embedding in (("fake", "ollama"), ("ollama", "fake")):
        with pytest.raises(ValueError, match="Production requires real"):
            Settings(environment="production", llm_provider=llm, embedding_provider=embedding)
