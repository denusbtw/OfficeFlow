"""Opt-in normal webhook path on the isolated integration snapshot. Telegram network mocked only."""

import json
import os

import httpx
import pytest

from app.channels import telegram_rsvp_rpc as rpc
from app.core import telegram_ai_jobs as jobs
from app.core.config import get_settings
from app.core.db import session_factory
from tests.conftest import add_member
from tests.test_telegram import SECRET, _private, _published, link, tg  # noqa: F401

pytestmark = pytest.mark.usefixtures("tg")


@pytest.mark.skipif(
    os.getenv("OFFICEFLOW_RSVP_TEST_READY") != "isolated-loopback",
    reason="two disposable DBs, isolated AI peer",
)
def test_normal_private_webhook_command_callback_and_ack(admin, monkeypatch):
    actor = add_member(admin)
    tid = 52167
    link(actor, tid)
    ev = _published(admin, [actor], title="Synthetic Safety Lab")
    _published(admin, [actor], title="Synthetic Reporting Expo")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_ENABLED", "true")
    monkeypatch.setattr(get_settings(), "telegram_mode", "live")
    sent = []
    acks = []

    def bot(request):
        body = json.loads(request.content)
        if request.url.path.endswith("/sendMessage"):
            sent.append(body)
            assert body["chat_id"] == tid
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {"message_id": 872, "chat": {"type": "private", "id": tid}},
                },
            )
        if request.url.path.endswith("/answerCallbackQuery"):
            acks.append(body)
            # ACK must follow the actual business commit, not just a model response.
            rows = admin.get("events/" + ev["id"] + "/participants").json()["items"]
            assert any(
                row["user_id"] == str(actor.user_id) and row["rsvp_status"] == "ACCEPTED"
                for row in rows
            )
            return httpx.Response(200, json={"ok": True, "result": True})
        raise AssertionError("Unexpected Telegram operation")

    transport = httpx.MockTransport(bot)
    real = httpx.Client._transport_for_url

    def route(client, url):
        if url.host == "api.telegram.org":
            return transport
        if url.host not in {"testserver", "localhost", "127.0.0.1", "::1"}:
            raise AssertionError("Unexpected external destination")
        return real(client, url)

    monkeypatch.setattr(httpx.Client, "_transport_for_url", route)

    def post(payload):
        return actor.client.post(
            "/api/v1/telegram/webhook",
            json=payload,
            headers={"X-Telegram-Bot-Api-Secret-Token": SECRET},
        ).json()["outcome"]

    assert (
        post(
            {
                "update_id": 766001,
                "message": _private(
                    tid, "/ai_rsvp I want to attend Synthetic Safety Lab. Mark me as going."
                ),
            }
        )
        == "private_ai_queued"
    )
    assert jobs.process_one(session_factory(), rsvp_consumer=rpc.deliver_card) == "sent"
    assert len(sent) == 1 and "Synthetic Safety Lab" in sent[0]["text"]
    button = sent[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    callback = {
        "id": "test-rsvp-callback",
        "from": {"id": tid, "is_bot": False},
        "message": {"message_id": 872, "chat": {"id": tid, "type": "private"}},
        "data": button,
    }
    assert post({"update_id": 766002, "callback_query": callback}) == "executed"
    assert post({"update_id": 766002, "callback_query": callback}) == "duplicate"
    assert post({"update_id": 766003, "callback_query": callback}) == "ignored"
    assert all(q["callback_query_id"] == "test-rsvp-callback" for q in acks)
    assert len(acks) == 3
    assert rpc.reconcile_one()
