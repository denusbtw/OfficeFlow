"""The signed Telegram action endpoints, and the ledger they share with the browser."""

import hashlib
import hmac
import json
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app.agents.service import expire_due
from app.db import get_sessionmaker
from app.models import Action, Run
from app.providers import llm

# Synthetic fixture key; never a deployed credential.
KEY = "telegram-action-test-only-not-a-real-secret"
RSVP, CANCEL = "telegram-rsvp", "telegram-booking-cancel"
CHANNELS = {
    RSVP: (
        "AI_TELEGRAM_RSVP_SECRET",
        b"officeflow:telegram-private-rsvp:v1\n",
        "X-OfficeFlow-RSVP-Signature",
    ),
    CANCEL: (
        "AI_TELEGRAM_BOOKING_CANCEL_SECRET",
        b"officeflow:telegram-private-booking-cancel:v1\n",
        "X-OfficeFlow-Booking-Cancel-Signature",
    ),
}
QUESTIONS = {
    RSVP: {
        "question": "I will attend the safety training",
        "visible_events": [{"title": "Safety training", "starts_at": "2030-01-05T10:00:00+00:00"}],
    },
    CANCEL: {
        "question": "Cancel my Atrium booking",
        "bookings": [
            {
                "resource": "Atrium",
                "starts_at": "2030-01-05T10:00:00+00:00",
                "ends_at": "2030-01-05T11:00:00+00:00",
            }
        ],
    },
}


class Channel:
    """The platform's side of one channel."""

    def __init__(self, client: TestClient, name: str, access: dict):
        self.client, self.name, self.access = client, name, access
        self.account = str(uuid.uuid4())

    def action(self, **changes) -> dict:
        common = {
            "action_id": str(uuid.uuid4()),
            "account_id": self.account,
            "user_id": self.access["user_id"],
            "organization_id": self.access["organization_id"],
            "expires_at": (datetime.now(UTC) + timedelta(minutes=4)).isoformat(),
        }
        if self.name == RSVP:
            own = {
                "kind": "telegram_private_rsvp_v1",
                "event_id": str(uuid.uuid4()),
                "event_version": 1,
                "participant_revision": "1" * 64,
                "choice": "ACCEPTED",
            }
        else:
            own = {
                "kind": "telegram_own_booking_cancel_v1",
                "profile_epoch": 0,
                "booking_id": str(uuid.uuid4()),
                "booking_version": 1,
                "resource_id": str(uuid.uuid4()),
                "display_hash": "1" * 64,
            }
        return common | own | changes

    def post(self, op: str, *, sign_as: str | None = None, key: str = KEY, headers=None, **body):
        _, domain, header = CHANNELS[self.name]
        payload = {
            "issued_at": int(time.time()),
            "account_id": self.account,
            "telegram_user_id": 101,
            "private_chat_id": 101,
            "access": self.access,
        } | body
        raw = json.dumps(payload).encode()
        signed = domain + (sign_as or op).encode() + b"\n" + raw
        signature = hmac.new(key.encode(), signed, hashlib.sha256).hexdigest()
        return self.client.post(
            f"/internal/v1/{self.name}/{op}",
            content=raw,
            headers={header: signature, **(headers or {})},
        )


@pytest.fixture(params=[RSVP, CANCEL])
def channel(request, app, employee, platform, monkeypatch):
    for env, _, _ in CHANNELS.values():
        monkeypatch.setenv(env, KEY)
    client = TestClient(app, raise_server_exceptions=False)
    return Channel(client, request.param, platform.sessions[employee.token])


def test_an_action_is_staged_decided_once_and_settled(channel):
    action = channel.action()
    staged = channel.post("stage", action=action)
    assert staged.status_code == 200, staged.text
    # The platform hashes the same canonical JSON and refuses a card on any difference.
    canonical = json.dumps(action, sort_keys=True, separators=(",", ":"))
    assert staged.json() == {"proposal_hash": hashlib.sha256(canonical.encode()).hexdigest()}
    assert channel.post("stage", action=action).json() == staged.json()

    decided = channel.post("decide", action=action, decision="confirm")
    assert decided.json() == {
        "action_id": action["action_id"],
        "proposal_hash": staged.json()["proposal_hash"],
        "actor_account_id": channel.account,
        "decision": "confirm",
    }
    assert channel.post("decide", action=action, decision="cancel").status_code == 409
    assert channel.post("stage", action=action).status_code == 409
    settled = channel.post("settle", action=action, outcome="EXECUTED")
    assert settled.json() == {"action_id": action["action_id"], "outcome": "EXECUTED"}
    assert channel.post("settle", action=action, outcome="STALE").status_code == 409


def test_a_request_must_be_signed_fresh_private_and_for_this_operation(channel):
    action = channel.action()
    now = int(time.time())
    refused = {
        "other key": channel.post("stage", action=action, key="x" * 40),
        "other operation": channel.post("stage", action=action, sign_as="settle"),
        "stale": channel.post("stage", action=action, issued_at=now - 60),
        "future": channel.post("stage", action=action, issued_at=now + 60),
        "group chat": channel.post("stage", action=action, private_chat_id=102),
        "cookie": channel.post("stage", action=action, headers={"Cookie": "of_session=x"}),
        "token": channel.post("stage", action=action, headers={"Authorization": "Bearer x"}),
    }
    assert {k: r.status_code for k, r in refused.items()} == dict.fromkeys(refused, 401)
    assert channel.post("stage", action=action, extra=1).status_code == 422
    assert channel.post("stage", action=action, padding="x" * 33_000).status_code == 422
    assert channel.post("erase", action=action).status_code == 404
    with get_sessionmaker()() as db:
        assert db.get(Action, uuid.UUID(action["action_id"])) is None


def test_an_action_belongs_to_one_person_link_and_organization(channel):
    action = channel.action()
    for field in ("user_id", "organization_id", "account_id"):
        other = channel.action(**{field: str(uuid.uuid4())})
        assert channel.post("stage", action=other).status_code == 404, field
    too_long = (datetime.now(UTC) + timedelta(minutes=6)).isoformat()
    assert channel.post("stage", action=channel.action(expires_at=too_long)).status_code == 404

    assert channel.post("stage", action=action).status_code == 200
    changed = action | {"expires_at": (datetime.now(UTC) + timedelta(minutes=3)).isoformat()}
    assert channel.post("stage", action=changed).status_code == 409
    assert channel.post("decide", action=changed, decision="confirm").status_code == 404


def test_module_and_permission_are_required(channel):
    needed = "events" if channel.name == RSVP else "booking"
    full = channel.access
    without_module = [m for m in full["enabled_modules"] if m != needed]
    channel.access = full | {"enabled_modules": without_module}
    assert channel.post("stage", action=channel.action()).status_code == 404
    lost = ["ai.use_tools"] if channel.name == RSVP else ["ai.use_tools", "bookings.create"]
    for perm in lost:
        kept = [p for p in full["organization_permissions"] if p != perm]
        channel.access = full | {"organization_permissions": kept}
        assert channel.post("stage", action=channel.action()).status_code == 404, perm


def test_the_model_only_picks_from_the_list(channel):
    def suggest(reply: str) -> dict:
        llm.OVERRIDE = FakeListChatModel(responses=[reply])
        r = channel.post("suggest", question=QUESTIONS[channel.name])
        assert r.status_code == 200, r.text
        return r.json()

    if channel.name == RSVP:
        chosen = {"event_index": 1, "choice": "ACCEPTED"}
        assert suggest(json.dumps(chosen)) == {"selection": chosen}
        assert suggest('{"event_index": 2, "choice": "ACCEPTED"}') == {"selection": None}
        assert suggest('{"event_index": 1, "choice": null}') == {"selection": None}
    else:
        assert suggest('{"booking_index": 1}') == {"booking_index": 1}
        assert suggest('{"booking_index": 2}') == {"booking_index": None}
        assert suggest('{"booking_index": null}') == {"booking_index": None}


def test_a_failing_model_is_unavailable_not_an_internal_error(channel):
    llm.OVERRIDE = FakeListChatModel(responses=["not json"])
    r = channel.post("suggest", question=QUESTIONS[channel.name])
    assert r.status_code == 503
    assert "not json" not in r.text


@pytest.mark.parametrize("ended", ["REJECTED", "CANCELLED", "EXPIRED"])
def test_the_platform_can_close_an_action_that_ended_without_effect(channel, employee, ended):
    """The platform reports STALE until it is acknowledged. A rejection whose receipt was
    lost, or a proposal withdrawn or expired here, ended without effect as well."""
    action = channel.action()
    assert channel.post("stage", action=action).status_code == 200
    action_id = uuid.UUID(action["action_id"])
    with get_sessionmaker()() as db:
        run_id = db.get(Action, action_id).run_id
    if ended == "REJECTED":
        assert channel.post("decide", action=action, decision="cancel").status_code == 200
    elif ended == "CANCELLED":
        assert employee.post(f"ai/runs/{run_id}/cancel").status_code == 200
    else:
        with get_sessionmaker()() as db:
            db.get(Action, action_id).expires_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()
            assert expire_due(db) == 1
    for _ in range(2):  # the acknowledgement may be lost too
        r = channel.post("settle", action=action, outcome="STALE")
        assert r.status_code == 200, r.text
    assert channel.post("settle", action=action, outcome="EXECUTED").status_code == 409


def test_the_browser_neither_decides_nor_disturbs_a_telegram_action(channel, employee):
    action = channel.action()
    digest = channel.post("stage", action=action).json()["proposal_hash"]
    url = f"ai/actions/{action['action_id']}"
    assert employee.post(f"{url}/confirm", {"proposal_hash": digest}).status_code == 404
    assert employee.post(f"{url}/reject").status_code == 404
    assert employee.post(f"{url}/resume").status_code == 404

    [conv] = employee.get("ai/conversations").json()
    run = employee.ask(conv["id"], "What is our meal policy?")["run"]
    assert run["status"] == "ANSWERED", run
    r = employee.post(f"ai/conversations/{conv['id']}/messages/stream", {"content": "And food?"})
    assert "event: done" in r.text
    assert channel.post("decide", action=action, decision="confirm").status_code == 200


def test_ledger_rejects_an_unknown_outcome(channel):
    action = channel.action()
    assert channel.post("stage", action=action).status_code == 200
    with get_sessionmaker()() as db:
        run = db.get(Run, db.get(Action, uuid.UUID(action["action_id"])).run_id)
        assert run.status == "AWAITING_CONFIRMATION"
    assert channel.post("settle", action=action, outcome="CANCELLED").status_code == 409
    assert channel.post("settle", action=action, outcome="DONE").status_code == 422
