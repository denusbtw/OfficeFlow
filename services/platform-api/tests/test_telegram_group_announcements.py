"""Group announcement and private-entry contract; no external Telegram calls."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core import telegram
from app.core import telegram_group_announcements as group
from app.core.outbox import OutboxEvent
from app.modules.events.service import OUTBOX_CANCELLED, OUTBOX_PUBLISHED
from app.modules.food.service import EV_LOCKED, EV_OPENED
from tests.conftest import add_member, create_department, drain, iso
from tests.test_telegram import BOT, _published, _sf, _update, link, tg  # noqa: F401

pytestmark = pytest.mark.usefixtures("tg")

CHAT_ID = -1008240
TG_ID = 82401


def _connect(admin):
    link(admin, TG_ID)
    code = admin.post("telegram/destinations/link-code")
    assert code.status_code == 201
    update = _update(
        admin,
        {
            "message_id": 1,
            "text": code.json()["command"],
            "chat": {"id": CHAT_ID, "type": "supergroup", "title": "Synthetic office"},
            "from": {"id": TG_ID, "first_name": "Synthetic manager", "is_bot": False},
        },
    )
    assert update.json()["outcome"] == "connected", update.text
    (destination,) = admin.get("telegram/destinations").json()
    return destination["id"]


def _opt_in(admin, destination, event_types):
    response = admin.patch(
        f"telegram/destinations/{destination}", {"event_types": list(event_types)}
    )
    assert response.status_code == 200, response.text


def _messages(db):
    return db.scalars(
        select(telegram.TelegramMessage)
        .where(
            telegram.TelegramMessage.kind == "GROUP", telegram.TelegramMessage.chat_id == CHAT_ID
        )
        .order_by(telegram.TelegramMessage.created_at)
    ).all()


def _buttons(announcement, entity, actions):
    assert announcement is not None
    assert announcement.reply_markup is not None
    buttons = [b for row in announcement.reply_markup["inline_keyboard"] for b in row]
    assert len(buttons) == len(actions)
    for button, action in zip(buttons, actions, strict=True):
        assert set(button) == {"text", "url"}
        prefix = f"https://t.me/{BOT}?start="
        assert button["url"].startswith(prefix)
        payload = button["url"].removeprefix(prefix)
        assert len(payload) <= 64
        assert group.decode_entry(payload) == (action, uuid.UUID(str(entity)))


def _vendor(admin):
    vendor = admin.post(
        "food/vendors",
        {"name": "Demo kitchen", "kind": "RESTAURANT", "currency": "UAH"},
    )
    assert vendor.status_code == 201, vendor.text
    item = admin.post(
        f"food/vendors/{vendor.json()['id']}/menu",
        {"name": "Synthetic sensitive order item", "price_minor": 37500},
    )
    assert item.status_code == 201, item.text
    return vendor.json()["id"], item.json()["id"]


def _food(admin, vendor_id, title, **extra):
    r = admin.post(
        "food/sessions",
        {
            "title": title,
            "vendor_ids": [vendor_id],
            "vendor_policy": "SINGLE",
            "funding": "COMPANY",
            "deadline_at": iso(datetime.now(UTC) + timedelta(hours=3)),
            **extra,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_event_announcement_public_only_and_navigation_url(admin):
    dest = _connect(admin)
    emp = add_member(admin, name="Synthetic attendee")
    event = _published(admin, [emp], title="Open office session")
    _published(admin, [emp], visibility="INVITE_ONLY", title="Invite-only material")
    drain()
    with _sf()() as db:
        (message,) = _messages(db)
        announcement = group.current_message(db, message)
        _buttons(announcement, event["id"], ("y", "n", "e"))
        assert announcement.text.startswith("New event: Open office session")
        assert "Secret agenda" not in announcement.text
        assert "Synthetic attendee" not in announcement.text
        assert "Invite-only" not in announcement.text
    # Existing default event selection remains unchanged.
    (destination,) = admin.get("telegram/destinations").json()
    assert destination["id"] == dest
    assert set(destination["event_types"]) == {OUTBOX_PUBLISHED, OUTBOX_CANCELLED}


def test_food_announcement_explicit_opt_in_and_private_audience_suppressed(admin):
    dest = _connect(admin)
    vendor, item = _vendor(admin)
    dept = create_department(admin, "Synthetic research")
    choices = admin.get("telegram/group-event-types").json()
    assert {EV_OPENED, EV_LOCKED} <= set(choices)
    _food(admin, vendor, "Not opted in")
    drain()
    with _sf()() as db:
        assert _messages(db) == []

    _opt_in(admin, dest, (EV_OPENED, EV_LOCKED))
    sid = _food(admin, vendor, "Organization lunch")
    _food(admin, vendor, "Department lunch", audience="DEPARTMENT", department_id=dept)
    drain()
    with _sf()() as db:
        (message,) = _messages(db)
        announcement = group.current_message(db, message)
        _buttons(announcement, sid, ("f",))
        assert "Food ordering is open: Organization lunch" in announcement.text
        assert "Order by " in announcement.text
        assert "Department lunch" not in announcement.text
        assert "Synthetic sensitive order item" not in announcement.text
        assert "37500" not in announcement.text
        events = db.scalars(select(OutboxEvent).where(OutboxEvent.event_type == EV_OPENED)).all()
        assert len(events) == 2  # no private department source event

    emp = add_member(admin)
    order = emp.put(
        f"food/sessions/{sid}/my-order", {"lines": [{"menu_item_id": item, "quantity": 1}]}
    )
    assert order.status_code == 200, order.text
    closed = admin.post(f"food/sessions/{sid}/close")
    assert closed.status_code == 200, closed.text
    drain()
    with _sf()() as db:
        opened, locked = _messages(db)
        assert group.current_message(db, opened) is None  # no stale invitation after closing
        announcement = group.current_message(db, locked)
        assert announcement.reply_markup is None
        assert announcement.text == "Food ordering closed: Organization lunch"
        assert "37500" not in announcement.text


def test_queued_group_announcement_rechecks_opt_in_and_revocation(admin):
    dest = _connect(admin)
    _published(admin, [], title="Public demo planning")
    drain()
    with _sf()() as db:
        (message,) = _messages(db)
        assert group.current_message(db, message) is not None

    _opt_in(admin, dest, ())
    with _sf()() as db:
        (message,) = _messages(db)
        assert group.current_message(db, message) is None

    _opt_in(admin, dest, (OUTBOX_PUBLISHED,))
    revoke = admin.post(f"telegram/destinations/{dest}/revoke")
    assert revoke.status_code == 200, revoke.text
    with _sf()() as db:
        (message,) = _messages(db)
        assert group.current_message(db, message) is None


def test_group_announcement_public_event_cancel_is_read_only(admin):
    _connect(admin)
    event = _published(admin, [], title="Cancelled public briefing")
    drain()
    result = admin.post(f"events/{event['id']}/cancel")
    assert result.status_code == 200, result.text
    drain()
    with _sf()() as db:
        published, cancelled = _messages(db)
        assert group.current_message(db, published) is None
        notice = group.current_message(db, cancelled)
        assert notice is not None
        assert notice.text.startswith("Event cancelled: Cancelled public briefing")
        assert notice.reply_markup is None


def test_missing_entity_in_announcement_is_suppressed(admin):
    _connect(admin)
    with _sf()() as db:
        ev = OutboxEvent(
            organization_id=uuid.UUID(admin.org),
            event_type=EV_OPENED,
            payload={"session_id": str(uuid.uuid4())},
        )
        assert group.render(db, ev) is None
