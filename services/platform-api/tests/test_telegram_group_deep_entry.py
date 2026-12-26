"""Isolated business API/Telegram adapter tests. No network or user impersonation."""

import uuid
from urllib.parse import urlsplit

import pytest
from sqlalchemy import select

from app.channels.telegram_group_entry import open_entry
from app.core import telegram
from app.core import telegram_group_announcements as group
from app.core.models import User
from app.core.outbox import OutboxEvent
from app.modules.events.service import OUTBOX_ATTENDANCE_MILESTONE
from tests.conftest import add_member, drain, signup_login
from tests.test_telegram import _private, _published, _sf, _update, link, tg  # noqa: F401
from tests.test_telegram_group_announcements import (
    _connect,
    _food,
    _messages,
    _opt_in,
    _vendor,
)

pytestmark = pytest.mark.usefixtures("tg")


def _payload(obj, action):
    button = group.object_markup(uuid.UUID(obj), (action,), "uk")["inline_keyboard"][0][0]
    return urlsplit(button["url"]).query.removeprefix("start=")


def _open(tg_id, arg):
    with _sf()() as db:
        acc = db.scalar(
            select(telegram.TelegramAccount).where(
                telegram.TelegramAccount.telegram_user_id == tg_id
            )
        )
        result = open_entry(db, acc, db.get(User, acc.user_id), "uk", "group_entry", arg)
        db.commit()
        msg = db.scalar(
            select(telegram.TelegramMessage)
            .where(telegram.TelegramMessage.chat_id == tg_id)
            .order_by(telegram.TelegramMessage.created_at.desc())
        )
        return result, msg.text, msg.reply_markup


def _callback(api, sender, data):
    query = {
        "id": f"query-{uuid.uuid4()}",
        "from": {"id": sender, "is_bot": False},
        "message": {"message_id": 2, "chat": {"id": sender, "type": "private"}},
        "data": data,
    }
    result = _update(api, callback_query=query)
    assert result.status_code == 200, result.text
    return result.json()["outcome"]


def test_event_specific_preview_then_confirm_and_portal_visibility(admin):
    a = add_member(admin)
    b = add_member(admin)
    link(a, 91001)
    link(b, 91002)
    event = _published(admin, [], title="Зимова зустріч")
    eid = event["id"]
    detail, text, markup = _open(91001, _payload(eid, "e"))
    assert detail == "group_event_detail" and "Зимова зустріч" in text and not markup
    for choice, expected in (("y", "ACCEPTED"), ("n", "DECLINED")):
        preview, text, markup = _open(91001, _payload(eid, choice))
        assert preview == "group_rsvp_preview" and event["title"] in text
        assert len(markup["inline_keyboard"]) == len(markup["inline_keyboard"][0]) == 1
        data = markup["inline_keyboard"][0][0]["callback_data"]
        assert len(data.encode()) <= 64
        before = admin.get(f"events/{eid}/participants").json()["summary"]
        assert before.get(expected, 0) == 0
        assert _callback(b, 91002, data) == "ignored"
        assert _callback(a, 91001, data) == "rsvp_updated"
        assert _callback(a, 91001, data) == "callback_replayed"
        after = admin.get(f"events/{eid}/participants").json()["summary"]
        assert after[expected] == 1
    assert admin.post(f"events/{eid}/cancel").status_code == 200
    result, _, markup = _open(91001, _payload(eid, "y"))
    assert result == "group_unavailable" and not markup


def test_private_or_foreign_event_not_exposed_by_forwarded_links(admin):
    local = add_member(admin)
    link(local, 91003)
    outsider = signup_login(admin.app)
    link(outsider, 91004)
    private = _published(admin, [local], visibility="INVITE_ONLY", title="Private title")
    public = _published(admin, [], title="Atlas only public title")
    for user, event in ((91003, private), (91004, public)):
        result, text, markup = _open(user, _payload(event["id"], "e"))
        assert result in ("group_unavailable", "native_org_required")
        assert event["title"] not in text and not markup


def test_food_private_menu_is_specific_and_no_order_is_submitted(admin):
    local = add_member(admin)
    link(local, 91005)
    vendor, _ = _vendor(admin)
    first, second = _food(admin, vendor, "Day one"), _food(admin, vendor, "Day two")
    result, text, _ = _open(91005, _payload(second, "f"))
    assert result == "native_food_menu" and "Day two" in text and "Day one" not in text
    assert "Synthetic sensitive order item" in text and "/food_set" in text
    assert first != second
    assert local.get(f"food/sessions/{second}/my-order").json()["lines"] == []


def test_milestone_only_at_threshold_and_stale_update_is_suppressed(admin):
    dest = _connect(admin)
    _opt_in(admin, dest, (OUTBOX_ATTENDANCE_MILESTONE,))
    eid = _published(admin, [], title="Організаційна зустріч")["id"]
    employees = [add_member(admin, name=f"Private employee {i}") for i in range(10)]

    def rsvp(user, status):
        result = user.post(f"events/{eid}/rsvp", {"status": status})
        assert result.status_code == 200, result.text

    for user in employees[:-1]:
        rsvp(user, "ACCEPTED")
    drain()
    with _sf()() as db:
        assert not _messages(db)
    rsvp(employees[-1], "ACCEPTED")
    rsvp(employees[-1], "ACCEPTED")
    drain()
    with _sf()() as db:
        (event,) = db.scalars(
            select(OutboxEvent).where(OutboxEvent.event_type == OUTBOX_ATTENDANCE_MILESTONE)
        ).all()
        assert event.payload == {"event_id": eid, "bucket": 10}
        (row,) = _messages(db)
        rendered = group.current_message(db, row)
        assert "10+" in rendered.text and "Private employee" not in rendered.text
    rsvp(employees[-1], "DECLINED")
    with _sf()() as db:
        (row,) = _messages(db)
        assert group.current_message(db, row) is None


def test_event_specific_group_start_routes_through_real_webhook(admin):
    user = add_member(admin)
    link(user, 91009)
    event = _published(admin, [], title="Synthetic group RSVP route")
    payload = _payload(event["id"], "y")
    assert (
        _update(user, _private(91009, "/start " + payload)).json()["outcome"]
        == "group_rsvp_preview"
    )
    with _sf()() as db:
        messages = db.scalars(
            select(telegram.TelegramMessage)
            .where(
                telegram.TelegramMessage.chat_id == 91009,
                telegram.TelegramMessage.reply_markup.is_not(None),
            )
            .order_by(telegram.TelegramMessage.next_attempt_at.desc())
        ).all()
        data = messages[0].reply_markup["inline_keyboard"][0][0]["callback_data"]
    assert _callback(user, 91009, data) == "rsvp_updated"
    assert admin.get(f"events/{event['id']}/participants").json()["summary"]["ACCEPTED"] == 1
