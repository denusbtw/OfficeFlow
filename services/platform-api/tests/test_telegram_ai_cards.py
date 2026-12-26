"""AI cards from the queued question to the business effect, against a stand-in AI service.

The stand-in checks what the real one checks first: the HMAC over the domain, the operation
and the exact body. The opt-in tests exercise the real service and model.
"""

import hashlib
import hmac
import json
from datetime import timedelta

import httpx
import pytest

from app.channels import telegram_booking_cancel, telegram_rsvp_rpc
from app.core import telegram_ai_jobs as jobs
from app.core.config import get_settings
from tests.conftest import add_member, future, iso
from tests.test_telegram import _private, _published, _sf, _sql, _update, link, tg  # noqa: F401

pytestmark = pytest.mark.usefixtures("tg")
SECRETS = {
    "telegram-rsvp": (
        "OFFICEFLOW_TELEGRAM_RSVP_SECRET",
        "X-OfficeFlow-RSVP-Signature",
        b"officeflow:telegram-private-rsvp:v1\n",
    ),
    "telegram-booking-cancel": (
        "OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_SECRET",
        "X-OfficeFlow-Booking-Cancel-Signature",
        b"officeflow:telegram-private-booking-cancel:v1\n",
    ),
}


class Peers:
    """Telegram and the AI service behind one transport."""

    def __init__(self, tg_id):
        self.tg_id, self.sent, self.calls, self.answer = tg_id, [], [], {}
        self.secrets = {}

    def __call__(self, request):
        if request.url.host == "api.telegram.org":
            return self._telegram(request)
        assert request.url.host == "127.0.0.1"
        _, _, _, area, operation = request.url.path.split("/")
        variable, header, domain = SECRETS[area]
        expected = hmac.new(
            self.secrets[variable].encode(),
            domain + operation.encode() + b"\n" + request.content,
            hashlib.sha256,
        ).hexdigest()
        assert request.headers[header] == expected
        body = json.loads(request.content)
        assert body["telegram_user_id"] == body["private_chat_id"] == self.tg_id
        self.calls.append((operation, body))
        return httpx.Response(200, json=getattr(self, operation)(body))

    def _telegram(self, request):
        body = json.loads(request.content)
        if request.url.path.endswith("/sendMessage"):
            self.sent.append(body)
        chat = {"type": "private", "id": self.tg_id}
        return httpx.Response(
            200, json={"ok": True, "result": {"message_id": 900 + len(self.sent), "chat": chat}}
        )

    def suggest(self, _body):
        return self.answer

    def stage(self, body):
        action = dict(body["action"])
        # The AI service hashes the same canonical action.
        text = json.dumps(action, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return {"proposal_hash": hashlib.sha256(text.encode()).hexdigest()}

    def decide(self, body):
        return {
            "action_id": body["action"]["action_id"],
            "actor_account_id": body["account_id"],
            "proposal_hash": self.stage(body)["proposal_hash"],
            "decision": body["decision"],
        }

    def settle(self, body):
        return {"action_id": body["action"]["action_id"], "outcome": body["outcome"]}


@pytest.fixture
def peers(admin, monkeypatch):
    person = add_member(admin)
    peers = Peers(8800)
    peers.person = person
    link(person, peers.tg_id)
    for name, letter in (("RSVP", "r"), ("BOOKING_CANCEL", "b"), ("AI", "a")):
        secret = f"OFFICEFLOW_TELEGRAM_{name}_SECRET"
        peers.secrets[secret] = letter * 32
        monkeypatch.setenv(f"OFFICEFLOW_TELEGRAM_{name}_ENABLED", "true")
        monkeypatch.setenv(secret, letter * 32)
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(get_settings(), "telegram_mode", "live")
    transport, real = httpx.MockTransport(peers), httpx.Client._transport_for_url

    def route(client, url):
        return real(client, url) if url.host == "testserver" else transport

    monkeypatch.setattr(httpx.Client, "_transport_for_url", route)
    return peers


def _work(peers, question):
    queued = _update(peers.person, _private(peers.tg_id, question)).json()["outcome"]
    assert queued == "private_ai_queued"
    return jobs.process_one(
        _sf(),
        rsvp_consumer=telegram_rsvp_rpc.deliver_card,
        booking_cancel_consumer=telegram_booking_cancel.deliver,
    )


def _press(peers, index):
    card = peers.sent[-1]
    callback = {
        "id": "ai-card",
        "from": {"id": peers.tg_id, "is_bot": False},
        "message": {
            "message_id": 900 + len(peers.sent),
            "chat": {"id": peers.tg_id, "type": "private"},
        },
        "data": card["reply_markup"]["inline_keyboard"][0][index]["callback_data"],
    }
    return _update(peers.person, callback_query=callback).json()["outcome"]


def _rsvp(admin, peers, event):
    rows = admin.get(f"events/{event['id']}/participants").json()["items"]
    return next(r["rsvp_status"] for r in rows if r["user_id"] == peers.person.user_id)


@pytest.mark.parametrize(
    ("button", "outcome", "status"), [(0, "executed", "ACCEPTED"), (1, "cancelled", "INVITED")]
)
def test_rsvp_card(admin, peers, button, outcome, status):
    event = _published(admin, [peers.person], title="Fire drill")
    peers.answer = {"selection": {"event_index": 1, "choice": "ACCEPTED"}}
    assert _work(peers, "/ai_rsvp Count me in") == "sent"
    assert peers.sent[-1]["text"].startswith("Fire drill\n")
    question = peers.calls[0][1]["question"]
    assert question["question"] == "Count me in"
    assert [e["title"] for e in question["visible_events"]] == ["Fire drill"]
    assert _rsvp(admin, peers, event) == "INVITED"
    assert _press(peers, button) == outcome
    assert _rsvp(admin, peers, event) == status
    assert _press(peers, button) == "ignored"
    assert telegram_rsvp_rpc.reconcile_one()
    assert peers.calls[-1][0] == "settle"
    assert peers.calls[-1][1]["outcome"] == ("EXECUTED" if button == 0 else "CANCELLED")
    assert not telegram_rsvp_rpc.reconcile_one()


@pytest.mark.parametrize(
    "selection",
    [
        None,
        {"event_index": 2, "choice": "ACCEPTED"},
        {"event_index": 0, "choice": "ACCEPTED"},
        {"event_index": True, "choice": "ACCEPTED"},
        {"event_index": 1, "choice": "CANCELLED"},
        {"event_index": 1, "choice": "ACCEPTED", "note": "more"},
    ],
)
def test_an_unusable_rsvp_suggestion_sends_nothing(admin, peers, selection):
    _published(admin, [peers.person], title="Fire drill")
    peers.answer = {"selection": selection}
    assert _work(peers, "/ai_rsvp Count me in") == "suppressed"
    assert peers.sent == [] and [op for op, _ in peers.calls] == ["suggest"]


def _booking(admin, person):
    room = admin.post("resources", {"resource_type": "ROOM", "name": "Cedar", "capacity": 4})
    start = future(48)
    booked = person.post(
        "bookings",
        {
            "resource_id": room.json()["id"],
            "starts_at": iso(start),
            "ends_at": iso(start + timedelta(minutes=45)),
            "purpose": "Private",
        },
    )
    assert booked.status_code == 201, booked.text
    return booked.json()["id"]


@pytest.mark.parametrize(
    ("button", "outcome", "status"),
    [(0, "ai_booking_cancelled", "CANCELLED"), (1, "ai_booking_kept", "CONFIRMED")],
)
def test_booking_cancellation_card(admin, peers, button, outcome, status):
    booking = _booking(admin, peers.person)
    peers.answer = {"booking_index": 1}
    assert _work(peers, "/ai_cancel_booking Cedar") == "sent"
    assert "Cedar" in peers.sent[-1]["text"]
    assert peers.person.get(f"bookings/{booking}").json()["status"] == "CONFIRMED"
    assert _press(peers, button) == outcome
    assert peers.person.get(f"bookings/{booking}").json()["status"] == status
    assert _press(peers, button) == "ignored"
    assert telegram_booking_cancel.reconcile_one()
    assert peers.calls[-1][0] == "settle"
    assert not telegram_booking_cancel.reconcile_one()


@pytest.mark.parametrize("index", [None, 0, 2, True, "1"])
def test_an_unclear_booking_asks_for_details(admin, peers, index):
    _booking(admin, peers.person)
    peers.answer = {"booking_index": index}
    assert _work(peers, "/ai_cancel_booking Something") == "sent"
    assert peers.sent[-1]["text"].startswith("Nothing changed.")
    assert "reply_markup" not in peers.sent[-1]
    assert _sql("select count(*) from integration.telegram_ai_booking_cancel_grants") == [(0,)]


def test_access_lost_while_the_model_thinks_sends_nothing(admin, peers):
    _booking(admin, peers.person)
    member = peers.person.user_id

    def suggest(_body):
        _sql(
            "update core.memberships set status = 'DEACTIVATED' where user_id = :u returning id",
            u=member,
        )
        return {"booking_index": 1}

    peers.suggest = suggest
    assert _work(peers, "/ai_cancel_booking Cedar") == "suppressed"
    assert peers.sent == []
