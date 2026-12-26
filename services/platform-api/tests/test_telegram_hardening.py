"""Edge cases of the private bot: revoked access, unreachable peers, readable times and texts."""

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select

from app.channels import telegram_booking_cancel as cancel
from app.channels import telegram_rsvp_rpc as rsvp_rpc
from app.core import telegram
from app.core import telegram_group_announcements as group
from app.core import telegram_profile_grants as profiles
from app.core.config import get_settings
from tests import test_telegram_multi_profile as multi
from tests.conftest import (
    add_member,
    create_department,
    future,
    iso,
)
from tests.test_telegram import (  # noqa: F401
    _messages,
    _private,
    _published,
    _sf,
    _sql,
    _update,
    init_data,
    link,
    tg,
)
from tests.test_telegram_multi_profile import stage  # noqa: F401
from tests.test_telegram_rsvp_grants import MID
from tests.test_telegram_rsvp_grants import TG as RSVP_TG
from tests.test_telegram_rsvp_grants import send as present
from tests.test_telegram_rsvp_grants import stage as rsvp_card  # noqa: F401

pytestmark = pytest.mark.usefixtures("tg")
KYIV = ZoneInfo("Europe/Kyiv")


def _say(api, tg_id, text, language=None):
    message = _private(tg_id, text)
    if language:
        message["from"]["language_code"] = language
    response = _update(api, message)
    assert response.status_code == 200, response.text
    return response.json()["outcome"]


def _click(api, tg_id, data, **message):
    response = _update(
        api,
        callback_query={
            "id": "hardening",
            "from": {"id": tg_id, "is_bot": False},
            "message": {"message_id": 1, "chat": {"id": tg_id, "type": "private"}, **message},
            "data": data,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["outcome"]


def _buttons(tg_id):
    rows = _sql(
        "select reply_markup from integration.telegram_messages "
        "where chat_id = :c and reply_markup is not null order by created_at desc",
        c=tg_id,
    )
    return [
        button["callback_data"]
        for (markup,) in rows
        for row in (markup or {}).get("inline_keyboard", [])
        for button in row
        if "callback_data" in button
    ]


def _room(admin, name="Oak", **extra):
    body = {"resource_type": "ROOM", "name": name, "capacity": 4, **extra}
    response = admin.post("resources", body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_a_suspended_organization_gets_an_answer_not_an_error(stage):  # noqa: F811
    person, host = multi.selected_member(stage)
    event = _published(host, [], title="Before suspension")
    card = multi._rsvp_data(person, event["id"])
    suspended = host.post(
        "organizations/current/status", {"status": "SUSPENDED", "reason": "review"}
    )
    assert suspended.status_code == 200, suspended.text
    for command in ("events_chat", "bookings_chat", "food_chat", "finance_mine", "finance_chat"):
        assert _say(person, multi.TG, f"/{command}") == "native_org_required"
    assert _click(person, multi.TG, card) == "ignored"
    assert _say(person, multi.TG, "/menu") == "help"


def test_a_group_code_dies_with_the_authority_of_its_author(admin):
    second = add_member(admin, roles=[{"role": "org_admin"}])
    command = second.post("telegram/destinations/link-code").json()["command"]
    members = admin.get("organizations/current/members").json()["items"]
    mid = next(m["membership_id"] for m in members if m["user_id"] == second.user_id)
    replaced = admin.put(
        f"organizations/current/members/{mid}/roles", {"assignments": [{"role": "employee"}]}
    )
    assert replaced.status_code == 200, replaced.text
    message = _private(71, command)
    message["chat"] = {"id": -7100, "type": "supergroup", "title": "Lobby"}
    assert _update(admin, message).json()["outcome"] == "invalid_code"
    assert admin.get("telegram/destinations").json() == []


def test_times_are_shown_in_the_local_time_zone(admin):
    link(admin, 7201)
    start = future(48)
    shown = f"{start.astimezone(KYIV):%Y-%m-%d %H:%M}"
    _published(admin, [], title="Zoned event")
    _say(admin, 7201, "/events_chat")
    _room(admin)
    when = start.astimezone(KYIV).strftime("%Y-%m-%dT%H:%M%z")
    assert _say(admin, 7201, f"/book_room {when[:-2]}:{when[-2:]},60") == "native_room_options"
    booking = next(b for b in _buttons(7201) if b.startswith("b:"))
    assert _click(admin, 7201, booking) == "booking_created"
    _say(admin, 7201, "/bookings_chat")
    texts = _messages(7201)
    for title in ("Zoned event", "Oak"):
        cards = [t for t in texts if t.startswith(title)]
        assert cards and all(shown in t and "Europe/Kyiv" in t for t in cards), cards
    assert not [t for t in texts if "+00:00" in t]


def test_a_booking_that_needs_approval_is_not_reported_as_booked(admin):
    user = add_member(admin)
    link(user, 7301)
    _room(admin, requires_approval=True)
    start = future(48).isoformat()
    assert _say(user, 7301, f"/book_room {start},60") == "native_room_options"
    booking = next(b for b in _buttons(7301) if b.startswith("b:"))
    assert _click(user, 7301, booking) == "booking_created"
    assert user.get("bookings", params={"mine": True}).json()["items"][0]["status"] == (
        "PENDING_APPROVAL"
    )
    assert "approval" in _messages(7301)[-1]


def test_the_persons_language_wins_over_the_language_of_telegram(admin, monkeypatch):
    link(admin, 7401)
    admin.patch("auth/me/preferences", {"locale": "uk"}, org=None)
    assert _say(admin, 7401, "/ask Where?", language="en") == "private_ai_disabled"
    assert _messages(7401)[-1].startswith("AI у Telegram недоступний")
    assert _say(admin, 7401, "/ai_rsvp yes", language="en") == "private_ai_unavailable"
    assert _messages(7401)[-1] == "AI RSVP недоступний."
    answers = []

    def bot(request):
        answers.append(httpx.Response(200, content=request.content).json())
        return httpx.Response(200, json={"ok": True, "result": True})

    monkeypatch.setattr(telegram, "TRANSPORT", httpx.MockTransport(bot))
    assert _click(admin, 7401, "r:broken") == "ignored"
    assert answers[-1]["text"].startswith("Дія недоступна")


@pytest.mark.parametrize("button", [0, 1])
def test_an_unreachable_ai_service_leaves_the_card_open(admin, rsvp_card, monkeypatch, button):  # noqa: F811
    present(rsvp_card)
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_RSVP_ENABLED", "true")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_RSVP_SECRET", "r" * 32)
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_SECRET", "a" * 32)
    data = rsvp_card.markup["inline_keyboard"][0][button]["callback_data"]
    assert _click(admin, RSVP_TG, data, message_id=MID) == "not_confirmed"
    status = _sql("select status from integration.telegram_ai_rsvp_grants")
    assert status == [("PRESENTED",)]
    assert rsvp_rpc.configured()


def _cancel_card(user, tg_id, booking_id):
    """What the AI worker stores after it presented a cancellation card."""
    now = datetime.now(UTC)
    with _sf().begin() as db:
        actor, ctx = cancel._ctx(db, tg_id)
        booking = cancel.service.get_booking(db, ctx, uuid.UUID(booking_id))
        intent = cancel.Intent(
            uuid.uuid4(),
            actor.account_id,
            actor.user_id,
            ctx.org_id,
            actor.epoch,
            booking.id,
            booking.version,
            booking.resource_id,
            cancel._digest(cancel._label(db, ctx, booking, now)),
            now + timedelta(minutes=3),
        )
        db.add(
            cancel.CancelGrant(
                **cancel.asdict(intent),
                digest=intent.digest(),
                yes=cancel._token("y" * 32),
                no=cancel._token("n" * 32),
                status="PRESENTED",
                message_id=55,
            )
        )
    return intent


def test_ai_booking_cancellation_card(admin, monkeypatch):
    user = add_member(admin)
    link(user, 7501)
    start = future(48)
    body = {
        "resource_id": _room(admin),
        "starts_at": iso(start),
        "ends_at": iso(start + timedelta(hours=1)),
        "purpose": "Sync",
    }
    booking = user.post("bookings", body).json()
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_ENABLED", "true")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_SECRET", "c" * 32)
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_SECRET", "a" * 32)
    intent = _cancel_card(user, 7501, booking["id"])

    def press(letter="y", **message):
        return _click(user, 7501, "acb:" + letter * 32, **{"message_id": 55, **message})

    def status():
        return user.get(f"bookings/{booking['id']}").json()["status"]

    assert press() == "not_confirmed"  # the AI service does not answer
    assert press(message_id=56) == "ignored"
    assert press(chat={"id": -5, "type": "group"}) == "ignored"
    assert _click(user, 7501, "acb:" + "z" * 32, message_id=55) == "ignored"
    assert status() == "CONFIRMED"

    def receipt(_op, actor, _access, _tg_id, data):
        return {
            "action_id": str(intent.action_id),
            "actor_account_id": str(actor.account_id),
            "proposal_hash": intent.digest(),
            "decision": data["decision"],
        }

    monkeypatch.setattr(cancel, "_rpc", receipt)
    assert press() == "ai_booking_cancelled"
    assert status() == "CANCELLED"
    assert press() == "ignored" and press("n") == "ignored"


def test_ai_booking_cancellation_card_of_a_changed_booking_is_stale(admin, monkeypatch):
    user = add_member(admin)
    link(user, 7502)
    start = future(48)
    body = {
        "resource_id": _room(admin),
        "starts_at": iso(start),
        "ends_at": iso(start + timedelta(hours=1)),
        "purpose": "Sync",
    }
    booking = user.post("bookings", body).json()
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_ENABLED", "true")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_SECRET", "c" * 32)
    _cancel_card(user, 7502, booking["id"])
    _sql(
        "update booking.bookings set version = version + 1 where id = :b returning id",
        b=booking["id"],
    )
    monkeypatch.setattr(cancel, "_rpc", lambda *_: pytest.fail("a stale card reached the AI"))
    assert _click(user, 7502, "acb:" + "y" * 32, message_id=55) == "stale"
    assert user.get(f"bookings/{booking['id']}").json()["status"] == "CONFIRMED"


def test_one_unrenderable_message_does_not_stop_the_queue(admin, monkeypatch):
    link(admin, 7601)
    telegram.send_due(_sf())
    code = admin.post("telegram/destinations/link-code").json()["command"]
    message = _private(7601, code)
    message["chat"] = {"id": -7600, "type": "supergroup", "title": "Lobby"}
    assert _update(admin, message).json()["outcome"] == "connected"
    telegram.send_due(_sf())
    _published(admin, [], title="Broken announcement")
    from tests.conftest import drain

    drain()

    def broken(_db, _message):
        raise RuntimeError("renderer bug")

    monkeypatch.setattr(group, "current_message", broken)
    with _sf().begin() as db:
        telegram.queue(db, chat_id=7601, kind="REPLY", text="still delivered")
    stats = telegram.send_due(_sf())
    assert stats["sent"] >= 1 and stats["retried"] == 1
    rows = dict(
        _sql(
            "select kind, max(status) from integration.telegram_messages "
            "where text = 'still delivered' or kind = 'GROUP' group by kind"
        )
    )
    assert rows == {"REPLY": "SENT", "GROUP": "PENDING"}
    error = _sql("select last_error from integration.telegram_messages where kind = 'GROUP'")
    assert error == [("RuntimeError",)]


def test_expired_profile_proofs_and_choices_are_cleaned_up(stage):  # noqa: F811
    person, _ = multi.selected_member(stage)
    multi._options(person)
    with _sf()() as db:
        assert db.scalars(select(profiles.Proof)).all()
        assert db.scalars(select(profiles.Selection)).all()
        telegram.cleanup(db, datetime.now(UTC) + timedelta(hours=1))
        db.commit()
        assert not db.scalars(select(profiles.Proof)).all()
        assert not db.scalars(select(profiles.Selection)).all()


def test_a_card_does_not_outlive_the_membership(admin):
    dept = create_department(admin, "Ops")
    user = add_member(admin, department_id=dept)
    link(user, 7701)
    event = _published(admin, [user], title="Left before clicking")
    assert _say(user, 7701, "/events_chat") == "native_events"
    accept = next(b for b in _buttons(7701) if b.startswith("r:"))
    _sql(
        "update core.memberships set status = 'DEACTIVATED' where user_id = :u returning id",
        u=user.user_id,
    )
    assert _click(user, 7701, accept) == "ignored"
    summary = admin.get(f"events/{event['id']}/participants").json()["summary"]
    assert summary.get("ACCEPTED", 0) == 0
    assert get_settings().telegram_mode == "mock"


@pytest.mark.parametrize("header", [None, "", "wrong", "t" * 40])
def test_the_webhook_refuses_a_caller_without_the_secret(admin, header):
    headers = {} if header is None else {"X-Telegram-Bot-Api-Secret-Token": header}
    body = {"update_id": 990001, "message": _private(7801, "/start")}
    r = admin.client.post("/api/v1/telegram/webhook", json=body, headers=headers)
    assert r.status_code == 401
    assert _messages(7801) == []
    assert _sql("select count(*) from integration.telegram_updates") == [(0,)]


@pytest.mark.parametrize(
    ("module", "command"),
    [("events", "/events_chat"), ("booking", "/bookings_chat"), ("finance", "/finance_chat")],
)
def test_a_disabled_module_has_no_private_commands(admin, module, command):
    user = add_member(admin)
    link(user, 7802)
    assert _say(user, 7802, command).startswith("native_")
    for name in ("events", "food", "booking", "finance"):  # dependents first
        if name == module or name in ("events", "food"):
            r = admin.patch(f"modules/{name}", {"enabled": False})
            assert r.status_code == 200, r.text
    before = len(_messages(7802))
    assert _say(user, 7802, command) == "native_org_required"
    assert len(_messages(7802)) == before + 1


def test_multiline_ask_and_overlong_private_questions_are_explained(admin, monkeypatch):
    link(admin, 7803)
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_ENABLED", "true")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_SECRET", "a" * 32)
    monkeypatch.setenv("OFFICEFLOW_ENCRYPTION_KEYS", "k1:" + "b" * 32)
    monkeypatch.setenv("OFFICEFLOW_ENCRYPTION_ACTIVE_KID", "k1")

    # Multi-line /ask is accepted and queued instead of silently ignored.
    assert _say(admin, 7803, "/ask Line one?\nLine two?", language="en") == "private_ai_queued"

    # Overlong /ask and overlong plain private question get a localized explanation.
    assert _say(admin, 7803, "/ask " + "a" * 1605, language="en") == "private_ai_too_long"
    assert "1,600" in _messages(7803)[-1]

    admin.patch("auth/me/preferences", {"locale": "uk"}, org=None)
    assert _say(admin, 7803, "б" * 1605, language="en") == "private_ai_too_long"
    assert "1600" in _messages(7803)[-1]

    # Groups still ignore overlong messages silently.
    msg = _private(7803, "/ask " + "x" * 1605)
    msg["chat"] = {"id": -7803, "type": "supergroup", "title": "Quiet"}
    assert _update(admin, msg).json()["outcome"] == "ignored"
