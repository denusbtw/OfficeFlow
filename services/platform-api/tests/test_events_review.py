"""What people see, get and lose around an event: drafts stay private, everybody
concerned is told, seats are not oversold, and a series edit is an edit, not a loss."""

import threading
import time
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from alembic import command
from sqlalchemy import select, text

from app.core import domain_events
from app.core.config import get_settings
from app.core.db import session_factory
from app.core.outbox import OutboxEvent
from app.core.scheduler import run_due
from app.modules.events import notifications, recurrence
from app.modules.events.service import OUTBOX_ATTENDANCE_MILESTONE
from app.modules.food.service import EV_PARTICIPATION
from tests import test_migration_round_trip
from tests.conftest import TEST_URL, add_member, create_department, drain, future, iso
from tests.test_fix_business_food_finance import order, vendor
from tests.test_fix_business_food_finance import session as food_session

copy = test_migration_round_trip.copy
HOUR = timedelta(hours=1)
ORGANIZER = [{"role": "event_organizer"}]


def ok(r, *codes):
    assert r.status_code in (codes or (200, 201, 204)), (r.status_code, r.text)
    return r.json() if r.content else None


def refused(r, code, status=409):
    assert (r.status_code, r.json()["error"]["code"]) == (status, code), r.text


def event(api, start=None, **kw):
    start = start or future(72)
    body = {
        "title": "Planning",
        "category": "meeting",
        "starts_at": iso(start),
        "ends_at": iso(start + HOUR),
        "capabilities": ["rsvp", "booking", "food", "finance"],
        **kw,
    }
    return ok(api.post("events", body))


def published(api, start=None, **kw):
    ev = event(api, start, **kw)
    return ok(api.post(f"events/{ev['id']}/publish"))


def local_start(days=3, hour=10):
    day = (datetime.now(UTC) + timedelta(days=days)).replace(tzinfo=None)
    return day.replace(hour=hour, minute=0, second=0, microsecond=0)


def series(api, start=None, **kw):
    body = {
        "title": "Weekly",
        "category": "meeting",
        "start_local": (start or local_start()).isoformat(),
        "timezone": "Europe/Kyiv",
        "capabilities": ["rsvp"],
        "recurrence": {"freq": "WEEKLY", "count": 3},
        **kw,
    }
    return ok(api.post("event-series", body))


def change(api, path, body, method="patch"):
    """Edit with the current ETag."""
    headers = {"If-Match": api.get(path.removesuffix("/reschedule")).headers["ETag"]}
    return getattr(api, method)(path, body, headers=headers)


def statuses(s):
    return [o["status"] for o in s["occurrences"]]


def titles(api):
    drain()
    return [n["title"] for n in ok(api.get("notifications"))["items"]]


def answers(api, eid):
    rows = ok(api.get(f"events/{eid}/participants"))["items"]
    return {p["user_id"]: p["rsvp_status"] for p in rows}


def sql(statement, **params):
    with session_factory()() as db:
        db.execute(text(statement), params)
        db.commit()


def open_check_in(eid):
    """The event starts in ten minutes."""
    sql(
        "UPDATE events.events SET starts_at = now() + interval '10 minutes',"
        " ends_at = now() + interval '1 hour' WHERE id = :id",
        id=eid,
    )


# ------------------------------------------------------------------ drafts stay private


def test_cancelled_draft_is_not_shown_or_announced(admin):
    emp = add_member(admin)
    draft, public = event(admin, title="Layoffs"), published(admin, title="Party")
    ok(admin.post(f"events/{draft['id']}/invitations", {"user_ids": [emp.user_id]}))
    for ev in (draft, public):
        ok(admin.post(f"events/{ev['id']}/cancel"))
    assert [e["title"] for e in ok(emp.get("events"))["items"]] == ["Party"]
    assert emp.get(f"events/{draft['id']}").status_code == 404
    assert ok(admin.get(f"events/{draft['id']}"))["status"] == "CANCELLED"
    assert "Event cancelled: Layoffs" not in titles(emp)
    with session_factory()() as db:
        rows = db.scalars(
            select(OutboxEvent.payload).where(OutboxEvent.event_type == "events.event_cancelled")
        ).all()
    assert [p["event_id"] for p in rows] == [public["id"]]


def test_upgrade_tells_published_events_from_cancelled_drafts(admin, copy, monkeypatch):
    draft, public, live = event(admin), published(admin), published(admin)
    for ev in (draft, public):
        ok(admin.post(f"events/{ev['id']}/cancel"))
    url, cfg = copy()
    monkeypatch.setenv("OFFICEFLOW_DATABASE_URL", cfg.attributes["database_url"])
    command.downgrade(cfg, "0018")
    command.upgrade(cfg, "head")
    with psycopg.connect(url) as conn:
        rows = conn.execute(
            "SELECT id::text FROM events.events WHERE published_at IS NOT NULL"
        ).fetchall()
    assert {r[0] for r in rows} == {public["id"], live["id"]}


def test_draft_edits_are_not_announced(admin):
    emp = add_member(admin)
    ev = event(admin)
    ok(admin.post(f"events/{ev['id']}/invitations", {"user_ids": [emp.user_id]}))
    ok(change(admin, f"events/{ev['id']}", {"title": "Secret plan"}))
    assert titles(emp) == []
    with session_factory()() as db:
        row = db.scalar(select(OutboxEvent).where(OutboxEvent.event_type == "events.event_updated"))
        assert notifications._group(notifications.CHANGED)(db, row) is None
        assert notifications._group(notifications.NEW)(db, row) is None


def test_cancelling_while_a_moved_event_waits_for_approval_is_announced(admin):
    organizer, emp = add_member(admin, roles=ORGANIZER), add_member(admin)
    ev = event(organizer, requires_approval=True)
    path = f"events/{ev['id']}"
    ok(organizer.post(f"{path}/invitations", {"user_ids": [emp.user_id]}))
    ok(organizer.post(f"{path}/submit"))
    ok(admin.post(f"{path}/approve"))
    ok(organizer.post(f"{path}/publish"))
    new = {"starts_at": iso(future(96)), "ends_at": iso(future(97))}
    assert ok(change(organizer, f"{path}/reschedule", new, "post"))["status"] == "PENDING_APPROVAL"
    ok(organizer.post(f"{path}/cancel"))
    assert "Event cancelled: Planning" in titles(emp)
    assert ok(emp.get(path))["status"] == "CANCELLED"


def test_person_removed_from_an_invite_only_event_no_longer_sees_it(admin):
    emp = add_member(admin)
    ev = event(admin, visibility="INVITE_ONLY")
    path = f"events/{ev['id']}"
    ok(admin.post(f"{path}/invitations", {"user_ids": [emp.user_id]}))
    ok(admin.post(f"{path}/publish"))
    ok(emp.get(path))
    ok(admin.request("DELETE", f"{path}/participants/{emp.user_id}"))
    assert emp.get(path).status_code == 404
    assert ok(emp.get("events"))["total"] == 0


# ------------------------------------------------------------------ everybody concerned is told


def test_people_invited_after_publication_are_told(admin):
    early, late = add_member(admin), add_member(admin)
    ev = event(admin)
    path = f"events/{ev['id']}/invitations"
    ok(admin.post(path, {"user_ids": [early.user_id]}))
    ok(admin.post(f"events/{ev['id']}/publish"))
    drain()
    ok(admin.post(path, {"user_ids": [early.user_id, late.user_id]}))
    assert titles(late) == ["You are invited: Planning"]
    assert titles(early) == ["Event published: Planning"]


def test_series_invitation_is_one_message_not_one_per_occurrence(admin):
    emp = add_member(admin)
    s = series(admin)
    ok(admin.post(f"event-series/{s['id']}/publish"))
    drain()
    path = f"event-series/{s['id']}/invitations"
    first = ok(admin.post(path, {"user_ids": [emp.user_id]}))
    assert first == {"invited": 3, "already_participating": 0}
    assert ok(admin.post(path, {"user_ids": [emp.user_id]})) == {
        "invited": 0,
        "already_participating": 3,
    }
    assert titles(emp) == ["You are invited: Weekly"]


def test_waiting_list_hears_about_a_cancellation(admin):
    going, waiting = add_member(admin), add_member(admin)
    ev = published(admin, capacity=1)
    ok(going.post(f"events/{ev['id']}/rsvp", {"status": "ACCEPTED"}))
    ok(waiting.post(f"events/{ev['id']}/waitlist"))
    ok(admin.post(f"events/{ev['id']}/cancel"))
    assert "Event cancelled: Planning" in titles(waiting)


def test_approvers_and_organizer_hear_about_the_approval(admin):
    dept, other = create_department(admin, "Office"), create_department(admin, "Sales")
    lead = add_member(admin, roles=[{"role": "department_manager", "department_id": dept}])
    stranger = add_member(admin, roles=[{"role": "department_manager", "department_id": other}])
    organizer = add_member(admin, roles=ORGANIZER, department_id=dept)
    ev = event(organizer, requires_approval=True, department_id=dept)
    path = f"events/{ev['id']}"
    ok(organizer.post(f"{path}/submit"))
    for approver in (admin, lead):
        assert "Approval needed: Planning" in titles(approver)
    assert titles(stranger) == [] and titles(organizer) == []
    ok(lead.post(f"{path}/reject", {"reason": "Too expensive"}))
    assert "Event rejected: Planning" in titles(organizer)
    ok(organizer.post(f"{path}/revise"))
    ok(organizer.post(f"{path}/submit"))
    ok(lead.post(f"{path}/approve"))
    assert "Event approved: Planning" in titles(organizer)


def test_new_meeting_link_of_a_series_is_announced(admin):
    emp = add_member(admin)
    s = series(admin, location_mode="ONLINE", online_url="https://meet.example.com/old")
    ok(admin.post(f"event-series/{s['id']}/invitations", {"user_ids": [emp.user_id]}))
    ok(admin.post(f"event-series/{s['id']}/publish"))
    path = f"event-series/{s['id']}"
    ok(change(admin, path, {"online_url": "https://meet.example.com/new"}))
    assert titles(emp).count("Event changed: Weekly") == 3


# ------------------------------------------------------------------ seats


def test_waiting_list_keeps_its_order_when_someone_asks_again(admin):
    going, first, second = (add_member(admin) for _ in range(3))
    ev = published(admin, capacity=1)
    path = f"events/{ev['id']}"
    ok(going.post(f"{path}/rsvp", {"status": "ACCEPTED"}))
    for person in (first, second, first):
        ok(person.post(f"{path}/waitlist"))
    ok(going.post(f"{path}/rsvp", {"status": "DECLINED"}))
    got = answers(admin, ev["id"])
    assert (got[first.user_id], got[second.user_id]) == ("ACCEPTED", "WAITLISTED")


def test_more_seats_let_the_waiting_list_in(admin):
    people = [add_member(admin) for _ in range(4)]
    s = series(admin, capacity=1)
    path = f"event-series/{s['id']}"
    ok(admin.post(f"{path}/publish"))
    eid = s["occurrences"][0]["id"]
    for person in people:
        ok(person.post(f"events/{eid}/waitlist"))
    ok(change(admin, path, {"capacity": 3}))
    got = answers(admin, eid)
    want = ["ACCEPTED", "ACCEPTED", "ACCEPTED", "WAITLISTED"]
    assert [got[p.user_id] for p in people] == want
    assert "Spot available: Weekly" in titles(people[2])


def test_nobody_is_promoted_into_a_cancelled_event(admin):
    going, waiting = add_member(admin), add_member(admin)
    ev = published(admin, capacity=1)
    path = f"events/{ev['id']}"
    ok(going.post(f"{path}/rsvp", {"status": "ACCEPTED"}))
    ok(waiting.post(f"{path}/waitlist"))
    ok(admin.post(f"{path}/cancel"))
    ok(admin.request("DELETE", f"{path}/participants/{going.user_id}"))
    assert answers(admin, ev["id"])[waiting.user_id] == "WAITLISTED"
    assert not any("Spot available" in t for t in titles(waiting))


def test_walk_ins_take_seats(admin):
    walk_in, late, invited = (add_member(admin) for _ in range(3))
    ev = published(admin, capacity=1)
    path = f"events/{ev['id']}"
    ok(admin.post(f"{path}/invitations", {"user_ids": [invited.user_id]}))
    open_check_in(ev["id"])
    ok(walk_in.post(f"{path}/check-in"))
    refused(late.post(f"{path}/check-in"), "capacity_reached")
    refused(invited.post(f"{path}/rsvp", {"status": "ACCEPTED"}), "capacity_reached")
    token = ok(admin.post(f"{path}/check-in-code"))["token"]
    refused(late.post(f"{path}/check-in/qr", {"token": token}), "capacity_reached")
    # The person already inside keeps the seat they sit on.
    ok(walk_in.post(f"{path}/rsvp", {"status": "ACCEPTED"}))
    ok(walk_in.post(f"{path}/check-in"))


def test_last_seat_goes_to_one_of_many_concurrent_check_ins(admin):
    people = [add_member(admin) for _ in range(5)]
    ev = published(admin, capacity=2)
    open_check_in(ev["id"])
    codes = []

    def go(api):
        codes.append(api.post(f"events/{ev['id']}/check-in").status_code)

    threads = [threading.Thread(target=go, args=(p,)) for p in people]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(codes) == [200, 200, 409, 409, 409]


def test_removed_person_can_be_invited_again_by_name(admin):
    dept = create_department(admin, "Office")
    emp = add_member(admin, department_id=dept)
    ev = published(admin)
    path = f"events/{ev['id']}"
    ok(emp.post(f"{path}/rsvp", {"status": "ACCEPTED"}))
    ok(admin.request("DELETE", f"{path}/participants/{emp.user_id}"))
    # A department invitation is not a change of mind about one person.
    by_dept = ok(admin.post(f"{path}/invitations", {"department_ids": [dept]}))
    assert by_dept["invited"] == 0
    refused(emp.post(f"{path}/rsvp", {"status": "ACCEPTED"}), "participation_cancelled", 403)
    by_name = ok(admin.post(f"{path}/invitations", {"user_ids": [emp.user_id]}))
    assert by_name == {"invited": 1, "already_participating": 0}
    ok(emp.post(f"{path}/rsvp", {"status": "ACCEPTED"}))


# ------------------------------------------------------------------ series


def test_editing_a_series_never_cancels_its_last_or_far_occurrences(admin):
    far = series(admin, local_start(days=300))
    out = ok(change(admin, f"event-series/{far['id']}", {"title": "Renamed"}))
    assert statuses(out) == ["DRAFT"]
    # A later hour pushes the last occurrence past the horizon it was created under.
    daily = series(admin, local_start(hour=1), recurrence={"freq": "DAILY"})
    out = ok(change(admin, f"event-series/{daily['id']}", {"start_time": "23:30"}))
    assert set(statuses(out)) == {"DRAFT"}
    assert len(out["occurrences"]) >= len(daily["occurrences"])


def test_long_daily_series_does_not_dry_up():
    start = datetime(2027, 1, 4, 9)
    now = datetime(2029, 6, 1, tzinfo=UTC)
    found = recurrence.expand(
        recurrence.Rule("DAILY"),
        start,
        "Europe/Kyiv",
        since=now,
        until=now + timedelta(days=180),
        limit=500,
    )
    assert found[0].key == "2029-06-01" and len(found) == 180
    counted = recurrence.expand(recurrence.Rule("DAILY", count=5), start, "UTC", since=now)
    assert counted == []


def test_series_job_goes_on_after_five_hundred_occurrences(admin):
    s = series(admin, recurrence={"freq": "DAILY"})
    old = datetime.now(UTC).replace(tzinfo=None, microsecond=0) - timedelta(days=600)
    sql("UPDATE events.event_series SET dtstart_local = :d WHERE id = :id", d=old, id=s["id"])
    later = datetime.now(UTC) + timedelta(days=60)
    r = run_due(session_factory(), now=later, only={"events.series_horizon"})
    assert r["events.series_horizon"]["occurrences_created"] >= 59


def test_disabled_organization_does_not_block_the_series_job(app, admin, monkeypatch):
    from tests.conftest import create_org, signup_login

    other = signup_login(app)
    create_org(other)
    series(other, recurrence={"freq": "WEEKLY"})
    ok(other.patch("modules/events", {"enabled": False}))
    series(admin, recurrence={"freq": "WEEKLY"})
    monkeypatch.setattr(get_settings(), "job_batch_size", 1)
    later = datetime.now(UTC) + timedelta(days=60)
    r = run_due(session_factory(), now=later, only={"events.series_horizon"})
    assert r["events.series_horizon"]["occurrences_created"] > 0


def test_individually_edited_draft_is_published_with_its_series(admin):
    s = series(admin)
    ok(change(admin, f"events/{s['occurrences'][1]['id']}", {"title": "Special"}))
    out = ok(admin.post(f"event-series/{s['id']}/publish"))
    assert set(statuses(out)) == {"SCHEDULED"}


def test_series_is_published_after_its_occurrences_are_approved(admin):
    organizer = add_member(admin, roles=ORGANIZER)
    s = series(organizer, requires_approval=True)
    path = f"event-series/{s['id']}"
    ok(organizer.post(f"{path}/submit"))
    refused(organizer.post(f"{path}/publish"), "approval_required")
    for o in s["occurrences"]:
        ok(admin.post(f"events/{o['id']}/approve"))
    assert set(statuses(ok(organizer.post(f"{path}/publish")))) == {"SCHEDULED"}


def test_series_edit_does_not_bypass_approval(admin):
    """A single event goes back for approval when it moves; a series must too."""
    organizer = add_member(admin, roles=ORGANIZER)
    s = series(organizer, requires_approval=True)
    path = f"event-series/{s['id']}"
    ok(organizer.post(f"{path}/submit"))
    approved, live, waiting = (o["id"] for o in s["occurrences"])
    for eid in (approved, live):
        ok(admin.post(f"events/{eid}/approve"))
    ok(organizer.post(f"events/{live}/publish"))
    out = ok(change(organizer, path, {"title": "Weekly in Bali", "start_time": "15:00"}))
    assert set(statuses(out)) == {"PENDING_APPROVAL"}
    for eid in (approved, live, waiting):
        ev = ok(organizer.get(f"events/{eid}"))
        assert ev["title"] == "Weekly in Bali"
        refused(organizer.post(f"events/{eid}/publish"), "invalid_state_transition")
    # An edit that changes nothing sends nothing back.
    ok(admin.post(f"events/{live}/approve"))
    out = ok(change(organizer, path, {"title": "Weekly in Bali"}))
    assert statuses(out)[1] == "APPROVED"


def test_agenda_follows_a_series_move_and_stays_inside(admin):
    s = series(admin)
    o = s["occurrences"][0]
    start = datetime.fromisoformat(o["starts_at"])
    half = {
        "title": "Talk",
        "starts_at": iso(start + HOUR / 2),
        "ends_at": iso(start + HOUR),
    }
    ok(admin.post(f"events/{o['id']}/sessions", half))
    path = f"event-series/{s['id']}"
    out = ok(change(admin, path, {"start_time": "15:00"}))
    moved = datetime.fromisoformat(out["occurrences"][0]["starts_at"])
    talk = ok(admin.get(f"events/{o['id']}/sessions"))[0]
    assert datetime.fromisoformat(talk["starts_at"]) == moved + HOUR / 2
    refused(change(admin, path, {"duration_minutes": 30}), "session_outside_event", 422)


def test_series_time_of_day_takes_no_offset(admin):
    s = series(admin)
    r = change(admin, f"event-series/{s['id']}", {"start_time": "15:00:00+05:00"})
    assert r.status_code == 422


def test_series_edit_from_a_date_keeps_the_hour_across_dst(admin):
    """The clocks change in Kyiv between the occurrences; 15:00 stays 15:00."""
    from zoneinfo import ZoneInfo

    kyiv = ZoneInfo("Europe/Kyiv")
    s = series(admin, recurrence={"freq": "WEEKLY"})
    third = s["occurrences"][2]["occurrence_key"]
    out = ok(
        change(admin, f"event-series/{s['id']}", {"start_time": "15:00:00", "from_date": third})
    )
    local = [datetime.fromisoformat(o["starts_at"]).astimezone(kyiv) for o in out["occurrences"]]
    assert [d.hour for d in local[:3]] == [10, 10, 15]
    assert {d.hour for d in local[2:]} == {15}
    assert len({d.utcoffset() for d in local}) == 2


def test_series_operation_waits_for_a_concurrent_change(admin):
    """Someone cancels an occurrence while the series is being published."""
    s = series(admin)
    eid = s["occurrences"][0]["id"]
    result = []
    with psycopg.connect(TEST_URL.replace("+psycopg", "")) as conn:
        conn.execute(
            "UPDATE events.events SET status = 'CANCELLED', version = version + 1 WHERE id = %s",
            (eid,),
        )

        def publish():
            result.append(admin.clone().post(f"event-series/{s['id']}/publish"))

        t = threading.Thread(target=publish)
        t.start()
        time.sleep(1)
        conn.commit()
        t.join()
    assert statuses(ok(result[0])) == ["CANCELLED", "SCHEDULED", "SCHEDULED"]


# ------------------------------------------------------------------ input, reports, export


def test_empty_description_is_refused_not_a_crash(admin):
    ev = event(admin)
    assert change(admin, f"events/{ev['id']}", {"description": None}).status_code == 422


def test_both_reports_count_the_same_no_shows(admin):
    came, absent, silent = (add_member(admin) for _ in range(3))
    ev = published(admin)
    path = f"events/{ev['id']}"
    for person in (came, absent, silent):
        ok(person.post(f"{path}/rsvp", {"status": "ACCEPTED"}))
    ok(admin.post(f"{path}/start"))
    marks = [
        {"user_id": came.user_id, "status": "PRESENT"},
        {"user_id": absent.user_id, "status": "ABSENT"},
    ]
    ok(admin.put(f"{path}/attendance", {"entries": marks}))
    ok(admin.post(f"{path}/complete"))
    assert ok(admin.get(f"{path}/report"))["no_show"] == 2
    assert ok(admin.get(f"{path}/attendance"))["summary"]["no_show"] == 2


def test_calendar_file_says_a_draft_is_tentative_and_folds_long_lines(admin):
    text_ = "Опис " * 60 + "a,b;c\rATTENDEE:x"
    ev = event(admin, description=text_)
    path = f"events/{ev['id']}"
    draft = admin.get(f"{path}/export.ics").content.decode()
    assert "STATUS:TENTATIVE" in draft
    lines = draft.split("\r\n")
    assert max(len(line.encode()) for line in lines) <= 75
    assert "\r" not in "".join(lines)
    unfolded = draft.replace("\r\n ", "")
    assert "a\\,b\\;c\\nATTENDEE:x" in unfolded
    ok(admin.post(f"{path}/publish"))
    assert "STATUS:CONFIRMED" in admin.get(f"{path}/export.ics").text
    ok(admin.post(f"{path}/cancel"))
    assert "STATUS:CANCELLED" in admin.get(f"{path}/export.ics").text


# ------------------------------------------------------------------ cascades and offboarding


def linked(admin):
    """A published event with a room, a food order and an expense request."""
    start = future(72)
    ev = published(admin, start)
    room = ok(admin.post("resources", {"resource_type": "ROOM", "name": "R", "capacity": 4}))
    slot = {"starts_at": iso(start), "ends_at": iso(start + HOUR)}
    booking = ok(admin.post("bookings", {"resource_id": room["id"], "event_id": ev["id"], **slot}))
    vendor = ok(admin.post("food/vendors", {"name": "V", "kind": "RESTAURANT", "currency": "UAH"}))
    food = ok(
        admin.post(
            "food/sessions",
            {
                "title": "Lunch",
                "event_id": ev["id"],
                "vendor_ids": [vendor["id"]],
                "vendor_policy": "SINGLE",
                "funding": "EMPLOYEE",
                "deadline_at": iso(start - HOUR),
            },
        )
    )
    category = ok(admin.post("finance/categories", {"name": "Fun"}))
    money = ok(
        admin.post(
            "finance/requests",
            {
                "title": "Cake",
                "category_id": category["id"],
                "event_id": ev["id"],
                "estimated_amount_minor": 100_00,
                "expected_on": start.date().isoformat(),
            },
        )
    )
    paths = (
        f"bookings/{booking['id']}",
        f"food/sessions/{food['id']}",
        f"finance/requests/{money['id']}",
    )
    return ev, paths


@pytest.mark.parametrize("off", [(), ("booking", "food", "finance")])
def test_cancellation_reaches_every_module_even_a_disabled_one(admin, off):
    ev, paths = linked(admin)
    for module in off:
        ok(admin.patch(f"modules/{module}", {"enabled": False}))
    ok(admin.post(f"events/{ev['id']}/cancel"))
    for module in off:
        ok(admin.patch(f"modules/{module}", {"enabled": True}))
    assert [ok(admin.get(p))["status"] for p in paths] == ["CANCELLED"] * 3


def test_failed_cascade_changes_nothing_and_can_be_repeated(admin):
    ev, paths = linked(admin)
    before = [ok(admin.get(p))["status"] for p in paths]

    def broken(db, payload):
        raise RuntimeError("module failed")

    domain_events.subscribe("events.event_cancelled", broken)
    try:
        with pytest.raises(RuntimeError):
            admin.post(f"events/{ev['id']}/cancel")
    finally:
        domain_events.unsubscribe("events.event_cancelled", broken)
    assert ok(admin.get(f"events/{ev['id']}"))["status"] == "SCHEDULED"
    assert [ok(admin.get(p))["status"] for p in paths] == before
    ok(admin.post(f"events/{ev['id']}/cancel"))
    assert [ok(admin.get(p))["status"] for p in paths] == ["CANCELLED"] * 3


def test_reminder_is_sent_again_after_a_move(admin):
    emp = add_member(admin)
    ev = published(admin, future(48))
    path = f"events/{ev['id']}"
    ok(emp.post(f"{path}/rsvp", {"status": "ACCEPTED"}))
    remind = {"only": {"events.reminders"}}
    run_due(session_factory(), now=future(48) - 2 * HOUR, **remind)
    ok(
        change(
            admin,
            f"{path}/reschedule",
            {"starts_at": iso(future(96)), "ends_at": iso(future(97))},
            "post",
        )
    )
    run_due(session_factory(), now=future(96) - 2 * HOUR, **remind)
    assert titles(emp).count("Reminder: Planning") == 2


def test_a_person_who_leaves_is_not_announced_as_a_milestone(admin):
    def buckets(kind):
        with session_factory()() as db:
            rows = db.scalars(
                select(OutboxEvent).where(OutboxEvent.event_type == kind).order_by(OutboxEvent.id)
            )
            return sorted(e.payload["bucket"] for e in rows)

    people = [admin, *(add_member(admin) for _ in range(19))]
    ev = published(admin)
    v, item = vendor(admin)
    sid = food_session(admin, [v])["id"]
    for person in people:
        ok(person.post(f"events/{ev['id']}/rsvp", {"status": "ACCEPTED"}))
        ok(order(person, sid, item))
    ok(people[-1].post(f"events/{ev['id']}/rsvp", {"status": "DECLINED"}))
    ok(people[-1].put(f"food/sessions/{sid}/my-order", {"lines": []}))
    assert buckets(OUTBOX_ATTENDANCE_MILESTONE) == [10, 20]
    assert buckets(EV_PARTICIPATION) == [10, 20]
