"""Actual Food operations -> transactional outbox -> private-safe group rows. No external sends."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core import telegram_group_announcements as group
from app.core.outbox import OutboxEvent
from app.core.scheduler import run_due
from app.modules.food.service import EV_DEADLINE, EV_PARTICIPATION
from tests.conftest import add_member, create_department, drain, iso
from tests.test_telegram import _sf
from tests.test_telegram import tg as tg
from tests.test_telegram_group_announcements import (
    _buttons,
    _connect,
    _food,
    _messages,
    _opt_in,
    _vendor,
)

pytestmark = pytest.mark.usefixtures("tg")


def public_events(typ):
    with _sf()() as db:
        return [
            e.payload for e in db.scalars(select(OutboxEvent).where(OutboxEvent.event_type == typ))
        ]


def order(who, sid, item, n):
    r = who.put(
        f"food/sessions/{sid}/my-order",
        {"lines": [{"menu_item_id": item, "quantity": n}] if n else []},
    )
    assert r.status_code == 200, r.text


def test_anonymous_food_milestone_real_shared_personal_and_retry(admin):
    dest = _connect(admin)
    _opt_in(admin, dest, (EV_PARTICIPATION,))
    vendor, item = _vendor(admin)
    sid = _food(admin, vendor, "Private details deliberately in a public session title")
    participants = [admin, *[add_member(admin, name=f"Demo participant {n}") for n in range(9)]]

    def share(sid, people):
        r = admin.post(
            f"food/sessions/{sid}/shared-items",
            {
                "menu_item_id": item,
                "quantity": 1,
                "shares": [{"user_id": p.user_id, "weight": 1} for p in people],
            },
        )
        assert r.status_code == 201, r.text

    share(sid, participants[:9])
    order(admin, sid, item, 1)  # already shared: not a 10th distinct person
    assert public_events(EV_PARTICIPATION) == []
    order(participants[9], sid, item, 1)
    order(participants[9], sid, item, 2)  # quantity change cannot create another event
    assert public_events(EV_PARTICIPATION) == [{"session_id": sid, "bucket": 10}]
    drain()
    drain()
    with _sf()() as db:
        (m,) = _messages(db)
        announcement = group.current_message(db, m)
        assert announcement.text == "Food order: 10+ participating."
        _buttons(announcement, sid, ("f",))
    order(participants[9], sid, item, 0)
    with _sf()() as db:
        (m,) = _messages(db)
        assert group.current_message(db, m) is None
    assert len(public_events(EV_PARTICIPATION)) == 1


def test_food_deadline_scheduler_once_per_exact_deadline_and_public_visibility(admin, monkeypatch):
    dest = _connect(admin)
    assert {EV_PARTICIPATION, EV_DEADLINE} <= set(admin.get("telegram/group-event-types").json())
    vendor, item = _vendor(admin)
    now = datetime.now(UTC)
    near = iso(now + timedelta(minutes=18))
    later = iso(now + timedelta(hours=2))
    sid = _food(admin, vendor, "Synthetic attendee and menu in title", deadline_at=near)
    _food(admin, vendor, "Later session", deadline_at=later)
    _food(
        admin,
        vendor,
        "Department event",
        deadline_at=near,
        audience="DEPARTMENT",
        department_id=create_department(admin, "Demo tests"),
    )
    job = "food.deadline_reminders"

    def tick(at):
        return run_due(_sf(), now=at, only={job})[job]["emitted"]

    # Destinations do not subscribe to new group messages by default.
    assert tick(now) == 1
    drain()
    with _sf()() as db:
        assert not _messages(db)
    _opt_in(admin, dest, (EV_DEADLINE,))
    sid2 = _food(admin, vendor, "Private-looking session title", deadline_at=near)
    assert tick(now + timedelta(minutes=2)) == 1
    assert tick(now + timedelta(minutes=4)) == 0
    data = public_events(EV_DEADLINE)
    assert len(data) == 2 and {x["session_id"] for x in data} == {sid, sid2}
    assert all(set(x) == {"session_id", "deadline"} for x in data)
    drain()
    drain()
    with _sf()() as db:
        (m,) = _messages(db)
        message = group.current_message(db, m)
        assert message.text.startswith("Food ordering closes at ")
        assert "session title" not in message.text and "Synthetic" not in message.text
        _buttons(message, sid2, ("f",))
    order(admin, sid2, item, 1)
    assert admin.post(f"food/sessions/{sid2}/close").status_code == 200
    with _sf()() as db:
        assert group.current_message(db, _messages(db)[0]) is None
