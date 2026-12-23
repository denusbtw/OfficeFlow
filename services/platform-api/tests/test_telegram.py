"""Telegram linking, Mini App sign-in, bot webhook, DM and group delivery (ADR-0015).
No real Telegram: mock mode, or live mode over httpx.MockTransport."""

import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import httpx
import pytest
from sqlalchemy import text

from app.core import telegram, telegram_bot
from app.core.config import Settings, get_settings
from tests.conftest import add_member, drain, future, iso, signup_login, template_id

TOKEN = "123456:TEST-token-not-real"
SECRET = "s" * 40
BOT = "officeflow_test_bot"


@pytest.fixture
def tg(monkeypatch):
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_MODE", "mock")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_BOT_USERNAME", BOT)
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_MINI_APP_URL", "https://app.example.com/tg")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()
    telegram.TRANSPORT = None


_uid = iter(range(1000, 10**6))


def _update(api, message=None, **extra):
    body = {"update_id": next(_uid), **extra}
    if message is not None:
        body["message"] = message
    return api.client.post(
        "/api/v1/telegram/webhook", json=body, headers={"X-Telegram-Bot-Api-Secret-Token": SECRET}
    )


def _private(tg_id, txt, username="alice_tg"):
    return {
        "message_id": 1,
        "text": txt,
        "chat": {"id": tg_id, "type": "private"},
        "from": {"id": tg_id, "is_bot": False, "first_name": "Al", "username": username},
    }


def _sql(q, **p):
    from app.core import db as dbmod

    dbmod.get_engine()
    with dbmod._SessionLocal() as db:
        rows = db.execute(text(q), p).all()
        db.commit()
        return rows


def _messages(chat_id):
    return [
        r[0]
        for r in _sql(
            "select text from integration.telegram_messages where chat_id = :c order by created_at",
            c=chat_id,
        )
    ]


def link(api, tg_id, username="alice_tg"):
    code = api.post("me/telegram/link-code", org=None).json()["deep_link"].split("start=")[1]
    assert _update(api, _private(tg_id, f"/start {code}", username)).json()["outcome"] == "claimed"
    r = api.post("me/telegram/confirm", org=None)
    assert r.status_code == 200, r.text
    return r.json()


def init_data(tg_id, *, age=0, token=TOKEN, **override):
    fields = {
        "auth_date": str(int(time.time()) - age),
        "query_id": "AAE",
        "user": json.dumps({"id": tg_id, "first_name": "Al", "username": "alice_tg"}),
    }
    fields.update(override)
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


# ------------------------------------------------------------------ config


def test_disabled_by_default_and_settings_validated(admin):
    r = admin.post("me/telegram/link-code", org=None)
    assert r.status_code == 404 and r.json()["error"]["code"] == "telegram_disabled"
    assert admin.get("me/telegram", org=None).json()["enabled"] is False
    with pytest.raises(ValueError):
        Settings(telegram_mode="mock")
    with pytest.raises(ValueError):
        Settings(
            telegram_mode="live",
            telegram_bot_token=TOKEN,
            telegram_bot_username=BOT,
            telegram_webhook_secret="short",
        )
    with pytest.raises(ValueError):
        Settings(telegram_mini_app_url="http://insecure.example.com")


# ------------------------------------------------------------------ linking


def test_link_requires_web_confirmation(admin, tg):
    assert _update(admin, _private(77, "/start x")).status_code == 200
    r = admin.client.post("/api/v1/telegram/webhook", json={"update_id": 1})
    assert r.status_code == 401
    link_r = admin.post("me/telegram/link-code", org=None)
    assert link_r.status_code == 201
    code = link_r.json()["deep_link"].split("start=")[1]
    assert link_r.json()["deep_link"].startswith(f"https://t.me/{BOT}?start=")
    upd = _private(555, f"/start {code}", username="mallory")
    body = {"update_id": 424242, "message": upd}
    hdr = {"X-Telegram-Bot-Api-Secret-Token": SECRET}
    assert (
        admin.client.post("/api/v1/telegram/webhook", json=body, headers=hdr).json()["outcome"]
        == "claimed"
    )
    # Telegram redelivers the same update: processed once.
    assert (
        admin.client.post("/api/v1/telegram/webhook", json=body, headers=hdr).json()["outcome"]
        == "duplicate"
    )
    # A second Telegram user with the same link cannot take over the claim.
    assert _update(admin, _private(556, f"/start {code}")).json()["outcome"] == "code_taken"
    st = admin.get("me/telegram", org=None).json()
    assert st["linked"] is None and st["pending"]["username"] == "mallory"
    # Not the user's Telegram: a new code discards the claim.
    admin.post("me/telegram/link-code", org=None)
    assert admin.get("me/telegram", org=None).json()["pending"] is None
    assert admin.post("me/telegram/confirm", org=None).status_code == 409
    st = link(admin, 555)
    assert st["linked"]["telegram_user_id"] == 555 and st["pending"] is None
    assert "Linked to OfficeFlow account" in _messages(555)[-1]
    assert admin.post("me/telegram/link-code", org=None).status_code == 409
    # The same Telegram account cannot be linked to a second OfficeFlow user.
    other = signup_login(admin.app)
    code = other.post("me/telegram/link-code", org=None).json()["deep_link"].split("=")[1]
    assert _update(other, _private(555, f"/start {code}")).json()["outcome"] == "already_linked"
    assert (
        _sql("select count(*) from audit.audit_events where action = 'telegram.linked'")[0][0] == 1
    )


def test_unlink_from_bot_and_web(admin, tg):
    link(admin, 600)
    assert _update(admin, _private(600, "/unlink")).json()["outcome"] == "unlinked"
    assert admin.get("me/telegram", org=None).json()["linked"] is None
    link(admin, 600)
    assert admin.request("DELETE", "me/telegram", org=None).status_code == 204
    assert admin.request("DELETE", "me/telegram", org=None).status_code == 404


# ------------------------------------------------------------------ Mini App


def test_mini_app_sign_in(admin, tg):
    link(admin, 700)
    fresh = signup_login(admin.app)  # a browser without a session
    fresh.client.cookies.clear()
    data = init_data(700)
    r = fresh.post("auth/telegram/mini-app", {"init_data": data}, org=None)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["id"] == admin.user_id
    fresh.csrf = r.json()["csrf_token"]
    me = fresh.get("auth/me", org=None)
    assert me.status_code == 200 and me.json()["user"]["id"] == admin.user_id
    assert fresh.get("events", org=admin.org).status_code == 200  # membership checked
    r = fresh.post("auth/telegram/mini-app", {"init_data": data}, org=None)
    assert r.status_code == 401 and r.json()["error"]["code"] == "init_data_replayed"


@pytest.mark.parametrize(
    "bad", ["tampered", "expired", "future", "wrong_token", "no_hash", "unlinked"]
)
def test_mini_app_rejects(admin, tg, bad):
    link(admin, 701)
    data = {
        "tampered": init_data(701).replace("701", "702"),
        "expired": init_data(701, age=3600),
        "future": init_data(701, age=-600),
        "wrong_token": init_data(701, token="999:other"),
        "no_hash": urlencode({"auth_date": int(time.time()), "user": json.dumps({"id": 701})}),
        "unlinked": init_data(9999),
    }[bad]
    r = admin.post("auth/telegram/mini-app", {"init_data": data}, org=None)
    assert r.status_code == 401
    expected = "telegram_not_linked" if bad == "unlinked" else "invalid_init_data"
    assert r.json()["error"]["code"] == expected


# ------------------------------------------------------------------ delivery


def _published(admin, invitees, visibility="ORGANIZATION", title="Town hall"):
    ev = admin.post(
        "events",
        {
            "title": title,
            "template_id": template_id(admin, "training"),
            "starts_at": iso(future(48)),
            "visibility": visibility,
            "description": "Secret agenda",
        },
    ).json()
    admin.post(f"events/{ev['id']}/invitations", {"user_ids": [u.user_id for u in invitees]})
    assert admin.post(f"events/{ev['id']}/publish").status_code == 200
    return ev


def test_direct_messages_follow_notification_recipients(admin, tg):
    u = add_member(admin)
    quiet = add_member(admin)
    outsider = signup_login(admin.app)
    link(u, 801)
    link(quiet, 802)
    link(outsider, 803)
    quiet.patch("me/telegram", {"notifications_enabled": False}, org=None)
    _published(admin, [u, quiet])
    drain()
    assert any(m.startswith("Event published: Town hall") for m in _messages(801))
    assert not any("Town hall" in m for m in _messages(802))
    assert not any("Town hall" in m for m in _messages(803))
    stats = telegram.send_due(_sf())
    assert stats["sent"] >= 1 and stats["dead"] == 0
    assert (
        _sql("select count(*) from integration.telegram_messages where status='PENDING'")[0][0] == 0
    )


def _sf():
    from app.core import db as dbmod

    dbmod.get_engine()
    return dbmod._SessionLocal


def test_group_destination_gets_only_public_announcements(admin, tg):
    emp = add_member(admin)
    assert emp.post("telegram/destinations/link-code").status_code == 403
    cmd = admin.post("telegram/destinations/link-code").json()["command"]
    assert cmd.startswith(f"/connect@{BOT} ")
    group = {"id": -100500, "type": "supergroup", "title": "Office chat"}
    sender = {"id": 42, "is_bot": False, "first_name": "Bob"}
    # Other commands in a group are never answered (no data leaks to groups).
    r = _update(admin, {"message_id": 1, "chat": group, "from": sender, "text": "/start"})
    assert r.json()["outcome"] == "ignored"
    r = _update(
        admin,
        {
            "message_id": 2,
            "chat": group,
            "from": sender,
            "text": cmd.replace(BOT, "some_other_bot"),
        },
    )
    assert r.json()["outcome"] == "ignored"
    r = _update(admin, {"message_id": 3, "chat": group, "from": sender, "text": cmd})
    assert r.json()["outcome"] == "connected"
    (dest,) = admin.get("telegram/destinations").json()
    assert dest["chat_id"] == -100500 and dest["status"] == "ACTIVE"
    assert set(dest["event_types"]) == {"events.event_published", "events.event_cancelled"}
    _published(admin, [emp], title="Summer party")
    _published(admin, [emp], visibility="INVITE_ONLY", title="Layoffs planning")
    drain()
    texts = _messages(-100500)
    assert any(t.startswith("New event: Summer party") for t in texts)
    assert not any("Layoffs" in t or "Secret agenda" in t for t in texts)
    log = admin.get("telegram/group-messages").json()
    assert log["total"] == 1 and log["items"][0]["text"].startswith("New event: Summer party")
    r = admin.patch(
        f"telegram/destinations/{dest['id']}", {"event_types": ["finance.request_submitted"]}
    )
    assert r.status_code == 422
    # The bot is removed from the group: destination revoked.
    r = _update(
        admin,
        my_chat_member={"chat": group, "from": sender, "new_chat_member": {"status": "kicked"}},
    )
    assert r.json()["outcome"] == "removed"
    assert admin.get("telegram/destinations").json()[0]["status"] == "REVOKED"


def test_group_reminders_are_opt_in_and_omit_small_participation_counts(admin, tg):
    import uuid

    from app.core import outbox
    from app.modules.events.jobs import OUTBOX_REMINDER

    employee = add_member(admin)
    command = admin.post("telegram/destinations/link-code").json()["command"]
    group = {"id": -100501, "type": "supergroup", "title": "Reminder test"}
    sender = {"id": 43, "is_bot": False, "first_name": "Member"}
    assert (
        _update(admin, {"message_id": 1, "chat": group, "from": sender, "text": command}).json()[
            "outcome"
        ]
        == "connected"
    )
    (dest,) = admin.get("telegram/destinations").json()
    assert OUTBOX_REMINDER not in dest["event_types"]
    assert (
        admin.patch(
            f"telegram/destinations/{dest['id']}", {"event_types": [OUTBOX_REMINDER]}
        ).status_code
        == 200
    )
    public = _published(admin, [employee], title="Public reminder")
    private = _published(admin, [employee], visibility="INVITE_ONLY", title="Private reminder")
    drain()
    with _sf()() as db:
        for event in (public, private):
            outbox.emit(
                db,
                organization_id=uuid.UUID(str(admin.org)),
                event_type=OUTBOX_REMINDER,
                payload={"event_id": event["id"], "kind": "before_start"},
            )
        db.commit()
    drain()
    messages = _messages(group["id"])
    reminders = [msg for msg in messages if msg.startswith("Reminder:")]
    assert len(reminders) == 1
    assert "Public reminder" in reminders[0]
    assert "confirmed" not in reminders[0]
    assert "Secret agenda" not in reminders[0]
    assert not any("Private reminder" in msg for msg in messages)


def test_live_sender_handles_rate_limit_block_and_never_logs_token(admin, tg, monkeypatch):
    link(admin, 900)
    telegram.send_due(_sf())  # flush the linking replies in mock mode
    with _sf()() as db:
        telegram.queue(db, chat_id=900, kind="REPLY", text="ping")
        db.commit()
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_MODE", "live")
    get_settings.cache_clear()
    calls = []
    script = iter(
        [
            httpx.Response(
                429,
                json={
                    "ok": False,
                    "description": "Too Many Requests",
                    "parameters": {"retry_after": 30},
                },
            ),
            httpx.Response(200, json={"ok": True, "result": {}}),
        ]
    )

    def handler(req):
        calls.append(json.loads(req.content))
        assert req.url.path == f"/bot{TOKEN}/sendMessage"
        return next(script)

    telegram.TRANSPORT = httpx.MockTransport(handler)
    s = telegram.send_due(_sf())
    assert s == {"sent": 0, "retried": 1, "dead": 0}
    from datetime import UTC, datetime, timedelta

    s = telegram.send_due(_sf(), now=datetime.now(UTC) + timedelta(seconds=10))
    assert s["sent"] == 0  # retry_after respected
    s = telegram.send_due(_sf(), now=datetime.now(UTC) + timedelta(minutes=5))
    assert s["sent"] == 1 and calls[-1]["chat_id"] == 900
    # User blocked the bot.
    telegram.TRANSPORT = httpx.MockTransport(
        lambda req: httpx.Response(
            403, json={"ok": False, "description": "Forbidden: bot was blocked by the user"}
        )
    )
    with _sf()() as db:
        telegram.queue(db, chat_id=900, kind="REPLY", text="hi")
        db.commit()
    assert telegram.send_due(_sf())["dead"] == 1
    assert admin.get("me/telegram", org=None).json()["linked"]["blocked"] is True
    errors = [
        r[0] for r in _sql("select coalesce(last_error,'') from integration.telegram_messages")
    ]
    assert errors and not any(TOKEN in e for e in errors)


# ------------------------------------------------------------------ bot commands


def test_private_navigation_keeps_existing_auth_boundary(admin, tg):
    assert _outcome(admin, 31, "/events") == "help_unlinked"
    link(admin, 31)
    for section in ("events", "bookings", "food", "finance", "approvals", "activity", "ai"):
        assert _outcome(admin, 31, f"/{section}") == "navigation"
        markup = _sql(
            "select reply_markup from integration.telegram_messages "
            "where chat_id = :c order by created_at desc limit 1",
            c=31,
        )[0][0]
        assert markup["inline_keyboard"][0][0]["web_app"]["url"] == (
            f"https://app.example.com/tg?startapp={section}"
        )
    assert _outcome(admin, 31, "/organization") == "organization"


def test_private_callback_menu_persistent_and_legacy_refresh(admin, tg):
    link(admin, 31)
    assert _outcome(admin, 31, "/help") == "help"
    markup = _sql(
        "select reply_markup from integration.telegram_messages "
        "where chat_id = :c order by created_at desc limit 1",
        c=31,
    )[0][0]
    data = next(
        row[0]["callback_data"]
        for row in markup["inline_keyboard"]
        if row[0]["callback_data"].split(":")[1] == "events"
    )
    assert len(data.encode()) <= 64
    acks = []

    def handler(request):
        assert request.url.path.endswith("/answerCallbackQuery")
        acks.append(json.loads(request.content)["callback_query_id"])
        return httpx.Response(200, json={"ok": True, "result": True})

    telegram.TRANSPORT = httpx.MockTransport(handler)
    callback = {
        "id": "test-callback-31",
        "from": {"id": 31},
        "message": {"chat": {"id": 31, "type": "private"}},
        "data": data,
    }
    assert data.startswith("p:events:")
    assert _update(admin, callback_query=callback).json()["outcome"] == "callback_navigation"
    assert _update(admin, callback_query=callback).json()["outcome"] == "callback_navigation"
    assert acks == ["test-callback-31", "test-callback-31"]
    # Other linked accounts and group chats receive no private navigation reply.
    employee = add_member(admin)
    link(employee, 32)
    foreign = dict(callback, id="foreign-menu", **{"from": {"id": 32}})
    foreign["message"] = {"chat": {"id": 32, "type": "private"}}
    before = len(_messages(32))
    assert _update(admin, callback_query=foreign).json()["outcome"] == "ignored"
    assert len(_messages(32)) == before
    group_callback = dict(callback, id="group-menu", message={"chat": {"id": -99, "type": "group"}})
    assert _update(admin, callback_query=group_callback).json()["outcome"] == "ignored"
    assert not _messages(-99)
    now = int(time.time())
    aid = _sql("select id from identity.telegram_accounts where telegram_user_id=:t", t=31)[0][0]
    with _sf()() as db:
        account = db.get(telegram.TelegramAccount, aid)
        expires = now - 1
        nonce = "0123456789ab"
        sig = telegram_bot._legacy_menu_signature(account, "events", expires, nonce)
        legacy = f"m:events:{expires}:{nonce}:{sig}"
    # Even a long-lived read-only button reauthorizes; legacy expiring buttons refresh.
    assert _update(admin, callback_query=callback).json()["outcome"] == "callback_navigation"
    assert (
        _update(admin, callback_query=dict(callback, id="legacy-expired", data=legacy)).json()[
            "outcome"
        ]
        == "callback_expired"
    )
    assert acks[-4:] == ["foreign-menu", "group-menu", "test-callback-31", "legacy-expired"]
    reply = _sql(
        "select reply_markup from integration.telegram_messages "
        "where chat_id = :c order by created_at desc limit 1",
        c=31,
    )[0][0]
    fresh = next(
        row[0]["callback_data"]
        for row in reply["inline_keyboard"]
        if row[0]["callback_data"].split(":")[1] == "events"
    )
    assert fresh.startswith("p:events:") and fresh != legacy
    assert any("expired" in message.lower() for message in _messages(31))
    forged = dict(callback, id="legacy-forged", data=legacy[:-1] + ("1" if sig[-1] == "0" else "0"))
    assert _update(admin, callback_query=forged).json()["outcome"] == "ignored"


def _outcome(api, tg_id, txt):
    return _update(api, _private(tg_id, txt)).json()["outcome"]


def test_bot_commands_of_a_linked_and_an_unlinked_person(admin, tg):
    assert _outcome(admin, 31, "/unlink") == "not_linked"
    assert _outcome(admin, 31, "/notifications_off") == "help_unlinked"
    assert _outcome(admin, 31, "/help") == "help_unlinked"
    link(admin, 31)
    assert _outcome(admin, 31, "/help") == "help"
    for command, enabled in (("notifications_off", False), ("notifications_on", True)):
        assert _outcome(admin, 31, f"/{command}") == command
        shown = admin.get("me/telegram", org=None).json()
        assert shown["linked"]["notifications_enabled"] is enabled
    assert _messages(31)[-1] == "Notifications on."


def _membership(api, chat, status):
    return _update(
        api,
        my_chat_member={
            "chat": chat,
            "from": {"id": 1, "is_bot": False},
            "new_chat_member": {"status": status},
        },
    ).json()["outcome"]


def test_blocking_the_bot_stops_messages_until_it_is_unblocked(admin, tg):
    link(admin, 51)
    chat = {"id": 51, "type": "private"}
    blocked = (
        "select blocked_at is not null from identity.telegram_accounts where telegram_user_id=51"
    )
    assert _membership(admin, chat, "kicked") == "blocked"
    assert _sql(blocked) == [(True,)]
    assert _membership(admin, chat, "member") == "unblocked"
    assert _sql(blocked) == [(False,)]
    assert _membership(admin, {"id": -7, "type": "group"}, "member") == "ignored"
    assert _membership(admin, {"id": 99, "type": "private"}, "kicked") == "blocked"


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, {"ok": True}, "sent"),
        (200, {"ok": False}, "retry"),
        (400, {"description": "chat not found"}, "dead"),
        (403, {"description": "bot was blocked"}, "blocked"),
        (429, {"parameters": {"retry_after": 33}}, "retry"),
        (502, "<html>", "retry"),
    ],
)
def test_answers_of_the_bot_api(tg, monkeypatch, status, body, expected):
    monkeypatch.setattr(get_settings(), "telegram_mode", "live")

    def reply(_request):
        content = body if isinstance(body, str) else json.dumps(body)
        return httpx.Response(status, text=content)

    message = telegram.TelegramMessage(chat_id=1, kind="DM", text="Hi", reply_markup={"a": 1})
    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        outcome, error, after = telegram._send(client, message)
    assert outcome == expected and (error is None) == (expected == "sent")
    assert after == (33 if status == 429 else 0)
    assert telegram._send(None, message)[0] == "retry"


def test_a_network_error_is_retried_without_showing_the_token(tg, monkeypatch):
    monkeypatch.setattr(get_settings(), "telegram_mode", "live")

    def broken(request):
        raise httpx.ConnectError(f"cannot reach {request.url}")

    message = telegram.TelegramMessage(chat_id=1, kind="DM", text="Hi")
    with httpx.Client(transport=httpx.MockTransport(broken)) as client:
        outcome, error, _ = telegram._send(client, message)
    assert outcome == "retry" and TOKEN not in error


def test_the_webhook_is_registered_with_its_secret(tg):
    seen = []

    def reply(request):
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"ok": True})

    telegram.TRANSPORT = httpx.MockTransport(reply)
    assert telegram.set_webhook("https://example.com/hook") == {"ok": True}
    path, body = seen[0]
    assert path.endswith("/setWebhook") and body["secret_token"] == SECRET
    assert body["allowed_updates"] == ["message", "my_chat_member", "callback_query"]


def test_native_private_rsvp_uses_event_service(admin, tg):
    u = add_member(admin)
    link(u, 1901)
    ev = _published(admin, [u], title="Native RSVP")
    assert _update(u, _private(1901, "/events_chat")).json()["outcome"] == "native_events"
    rows = _sql(
        "select reply_markup from integration.telegram_messages "
        "where chat_id=:c and reply_markup is not null order by created_at desc",
        c=1901,
    )
    buttons = rows[0][0]["inline_keyboard"][0]
    action = buttons[0]["callback_data"]
    assert len(action) <= 64 and action.startswith("r:")
    update = {
        "id": "native-rsvp",
        "from": {"id": 1901},
        "message": {"chat": {"id": 1901, "type": "private"}},
        "data": action,
    }
    other = add_member(admin)
    link(other, 1902)
    other_update = {
        **update,
        "from": {"id": 1902},
        "message": {"chat": {"id": 1902, "type": "private"}},
    }
    assert _update(other, callback_query=other_update).json()["outcome"] == "ignored"
    group_update = {**update, "message": {"chat": {"id": -1901, "type": "supergroup"}}}
    assert _update(u, callback_query=group_update).json()["outcome"] == "ignored"
    assert _update(u, callback_query=update).json()["outcome"] == "rsvp_updated"
    assert _update(u, callback_query=update).json()["outcome"] == "callback_replayed"
    assert (
        _sql(
            "select rsvp_status from events.event_participants where event_id=:e and user_id=:u",
            e=ev["id"],
            u=u.user_id,
        )[0][0]
        == "ACCEPTED"
    )


def test_native_private_room_booking_and_cancel(admin, tg):
    u = add_member(admin)
    link(u, 1905)
    room = admin.post("resources", {"resource_type": "ROOM", "name": "Native room", "capacity": 4})
    assert room.status_code == 201
    start = future(10).replace(second=0, microsecond=0)
    assert (
        _update(u, _private(1905, f"/book_room {iso(start)},60")).json()["outcome"]
        == "native_room_options"
    )

    def latest():
        return _sql(
            "select reply_markup from integration.telegram_messages "
            "where chat_id=:c and reply_markup is not null order by created_at desc",
            c=1905,
        )[0][0]["inline_keyboard"][0][0]["callback_data"]

    def click(action):
        return _update(
            u,
            callback_query={
                "id": "booking-test",
                "from": {"id": 1905},
                "message": {"chat": {"id": 1905, "type": "private"}},
                "data": action,
            },
        ).json()["outcome"]

    create = latest()
    assert create.startswith("b:") and len(create) <= 64
    assert click(create) == "booking_created"
    assert click(create) == "callback_replayed"
    assert _update(u, _private(1905, "/bookings_chat")).json()["outcome"] == "native_bookings"
    cancel = latest()
    assert cancel.startswith("c:") and len(cancel) <= 64
    assert click(cancel) == "booking_cancelled"
    assert u.get("bookings?mine=true").json()["items"][0]["status"] == "CANCELLED"


def test_native_private_food_menu(admin, tg):
    u = add_member(admin)
    link(u, 1906)
    vendor = admin.post(
        "food/vendors",
        {
            "name": "Native vendor",
            "kind": "RESTAURANT",
            "currency": "UAH",
            "integration": "MANUAL",
        },
    )
    assert vendor.status_code == 201, vendor.text
    vid = vendor.json()["id"]
    assert (
        admin.post(
            f"food/vendors/{vid}/menu",
            {
                "name": "Native soup",
                "price_minor": 12000,
            },
        ).status_code
        == 201
    )
    assert (
        admin.post(
            "food/sessions",
            {
                "title": "Native lunch",
                "vendor_ids": [vid],
                "vendor_policy": "SINGLE",
                "funding": "EMPLOYEE",
                "deadline_at": iso(future(3)),
            },
        ).status_code
        == 201
    )
    assert _update(u, _private(1906, "/food_chat")).json()["outcome"] == "native_food"
    assert any(
        "Native lunch" in m and "Native soup" in m and "120.00 UAH" in m for m in _messages(1906)
    )


def test_native_private_finance_menus(admin, tg):
    u = add_member(admin)
    link(u, 1907)
    link(admin, 1908)
    cat = admin.post("finance/categories", {"name": "Native expense"}).json()["id"]
    req = u.post(
        "finance/requests",
        {
            "title": "Native personal request",
            "category_id": cat,
            "estimated_amount_minor": 15000,
            "expected_on": future(10).date().isoformat(),
        },
    )
    assert req.status_code == 201, req.text
    assert u.post(f"finance/requests/{req.json()['id']}/submit").status_code == 200
    assert _update(u, _private(1907, "/finance_chat")).json()["outcome"] == "native_finance"
    assert any("Native personal request" in m and "150.00 UAH" in m for m in _messages(1907))
    assert _update(admin, _private(1908, "/approvals_chat")).json()["outcome"] == "native_approvals"
    assert any("Native personal request" in m for m in _messages(1908))
    before = len(_messages(1908))
    assert _update(admin, _private(1908, "/finance_chat")).json()["outcome"] == "native_finance"
    answer = _messages(1908)[before:]
    assert answer and all("Native personal request" not in m for m in answer)
    before = len(_messages(1907))
    assert _update(u, _private(1907, "/approvals_chat")).json()["outcome"] == "native_approvals"
    answer = _messages(1907)[before:]
    assert answer and all("Native personal request" not in m for m in answer)


def test_all_private_menu_buttons_dispatch_and_offer_back_and_main(admin, tg):
    link(admin, 2260)
    assert _outcome(admin, 2260, "/start") == "help"
    query = (
        "select reply_markup from integration.telegram_messages "
        "where chat_id = :c and reply_markup is not null order by next_attempt_at desc limit 1"
    )
    menu = _sql(query, c=2260)[0][0]
    buttons = [row[0]["callback_data"] for row in menu["inline_keyboard"]]
    assert {button.split(":")[1] for button in buttons} == {
        "profile",
        "events",
        "bookings",
        "food",
        "finance",
        "approvals",
        "activity",
        "ai",
    }

    def click(data, ident):
        return _update(
            admin,
            callback_query={
                "id": ident,
                "from": {"id": 2260, "language_code": "en"},
                "message": {"chat": {"id": 2260, "type": "private"}},
                "data": data,
            },
        ).json()["outcome"]

    for index, data in enumerate(buttons):
        before = len(_messages(2260))
        assert click(data, f"all-sections-{index}") == "callback_navigation"
        assert len(_messages(2260)) > before
        nav = _sql(query, c=2260)[0][0]["inline_keyboard"][0]
        assert [x["callback_data"].split(":")[1] for x in nav] == ["back", "main"]
    assert click(nav[0]["callback_data"], "nav-back") == "callback_navigation"
    menu = _sql(query, c=2260)[0][0]
    assert len(menu["inline_keyboard"]) == 8
    assert click(nav[1]["callback_data"], "nav-main") == "callback_navigation"
