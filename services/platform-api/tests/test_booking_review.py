"""A reservation must hold the same rules on every path that creates, moves or frees it:
single, recurring, waiting list, approval, event, calendar and offboarding."""

import threading
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import text

from tests.conftest import add_member, create_department, drain, future, iso, template_id
from tests.test_calendar_sync import (
    CAL,
    FakeGoogle,
    _dispatch_until_settled,
    _issues,
    _mock_events,
    _pull,
    _put_external,
    _setup,
    _sf,
    sa_key,  # noqa: F401 - fixture
)

KYIV = ZoneInfo("Europe/Kyiv")
HOUR = timedelta(hours=1)


def ok(r, *codes):
    assert r.status_code in (codes or (200, 201, 204)), (r.status_code, r.text)
    return r.json() if r.content else None


def refused(r, code, status=409):
    assert (r.status_code, r.json()["error"]["code"]) == (status, code), r.text


def room(api, name="R1", **kw):
    body = {"resource_type": "ROOM", "name": name, "capacity": 4, "max_booking_minutes": 600, **kw}
    return ok(api.post("resources", body))["id"]


def slot(start, hours=1):
    return {"starts_at": iso(start), "ends_at": iso(start + hours * HOUR)}


def book(api, rid, start, hours=1, **kw):
    return api.post("bookings", {"resource_id": rid, **slot(start, hours), **kw})


def repeat(api, rid, start, count=2, **kw):
    body = {"resource_id": rid, **slot(start), "freq": "WEEKLY", "count": count, **kw}
    return api.post("bookings/recurring", body)


def wait(api, rid, start, **kw):
    return api.post(f"resources/{rid}/waitlist", {**slot(start), **kw})


def move(api, bid, start, hours=1):
    return api.post(f"bookings/{bid}/reschedule", slot(start, hours))


def status(api, bid):
    return ok(api.get(f"bookings/{bid}"))["status"]


def mine(api):
    return [b["status"] for b in ok(api.get("bookings", params={"mine": True}))["items"]]


def titles(api):
    drain()
    return [n["title"] for n in ok(api.get("notifications"))["items"]]


def sql(statement, **params):
    with _sf()() as db:
        db.execute(text(statement), params)
        db.commit()


def noshow(now, **settings):
    from app.core.scheduler import run_due

    return run_due(_sf(), now=now, only={"booking.noshow"})["booking.noshow"]


def settings(admin, **values):
    ok(admin.patch("modules/booking", {"settings": values}))


def event(api, start, **kw):
    body = {
        "title": "Planning",
        "category": "meeting",
        **slot(start),
        "capabilities": ["rsvp", "booking"],
        **kw,
    }
    return ok(api.post("events", body))


def move_event(api, ev, start, hours=1):
    version = ok(api.get(f"events/{ev['id']}"))["version"]
    headers = {"If-Match": str(version)}
    return ok(api.post(f"events/{ev['id']}/reschedule", slot(start, hours), headers=headers))


def offboard(admin, who):
    members = ok(admin.get("organizations/current/members"))["items"]
    mid = next(m["membership_id"] for m in members if m["user_id"] == who.user_id)
    ok(admin.post(f"organizations/current/members/{mid}/offboard"))


def next_monday():
    today = datetime.now(KYIV).replace(hour=0, minute=0, second=0, microsecond=0)
    return today + timedelta(days=14 - today.weekday())


@pytest.mark.parametrize("kind", ["ROOM", "WORKSTATION", "PARKING", "EQUIPMENT", "CUSTOM"])
def test_every_type_is_listed_booked_and_protected(admin, kind):
    refused(
        admin.post("resources", {"resource_type": "CUSTOM", "name": "No type"}),
        "validation_error",
        422,
    )
    custom = {"custom_type": "Phone booth"} if kind == "CUSTOM" else {}
    rid = room(admin, "Thing", resource_type=kind, **custom)
    period = {"from": iso(future(50)), "to": iso(future(51)), "resource_type": kind}
    (row,) = ok(admin.get("resources/availability", params=period))
    assert row["available"] and row["resource"]["custom_type"] == custom.get("custom_type")
    ok(book(admin, rid, future(50)))
    refused(book(admin, rid, future(50)), "booking_conflict")


# ------------------------------------------------------------------ approval


def test_a_recurring_booking_waits_for_approval_like_a_single_one(admin):
    emp = add_member(admin)
    rid = room(admin, requires_approval=True)
    rows = ok(repeat(emp, rid, future(50)))
    assert [b["status"] for b in rows] == ["PENDING_APPROVAL"] * 2
    ok(admin.post(f"bookings/{rows[0]['id']}/approve"))
    assert status(emp, rows[0]["id"]) == "CONFIRMED"


def test_a_recurring_booking_obeys_priority_and_department_quota(admin):
    dept = create_department(admin, "Sales")
    emp = add_member(admin, department_id=dept)
    vip = room(admin, "VIP", min_priority=5)
    refused(repeat(emp, vip, future(50), priority=1), "booking_priority_required", 403)
    assert ok(repeat(emp, vip, future(50), priority=7))[0]["priority"] == 7
    ok(admin.put("booking/quotas", {"department_id": dept, "max_active_bookings": 3}))
    refused(repeat(emp, room(admin), future(60)), "department_quota_exceeded")


def test_the_requester_hears_about_the_decision(admin):
    emp = add_member(admin)
    rid = room(admin, requires_approval=True)
    first = ok(book(emp, rid, future(50)))
    second = ok(book(emp, rid, future(52)))
    ok(admin.post(f"bookings/{first['id']}/approve"))
    ok(admin.post(f"bookings/{second['id']}/reject", {"comment": "Closed that day"}))
    seen = titles(emp)
    assert "Your booking was approved" in seen and "Your booking was declined" in seen
    bodies = [n["body"] for n in ok(emp.get("notifications"))["items"]]
    assert any("Closed that day" in b for b in bodies)


def test_moving_an_approved_booking_needs_a_new_approval(admin):
    emp = add_member(admin)
    rid = room(admin, requires_approval=True)
    bid = ok(book(emp, rid, future(50), 2))["id"]
    ok(admin.post(f"bookings/{bid}/approve"))
    assert ok(move(emp, bid, future(50), 1))["status"] == "CONFIRMED"  # shorter: still agreed
    moved = ok(move(emp, bid, future(80), 5))
    assert moved["status"] == "PENDING_APPROVAL" and moved["approved_at"] is None
    ok(admin.post(f"bookings/{bid}/approve"))
    assert ok(move(admin, bid, future(90)))["status"] == "CONFIRMED"


def test_a_moved_external_booking_leaves_the_calendar_until_approved(admin):
    cid, rid = _setup(admin)
    ok(admin.patch(f"resources/{rid}", {"requires_approval": True}))
    emp = add_member(admin)
    bid = ok(book(emp, rid, future(50)))["id"]
    ok(admin.post(f"bookings/{bid}/approve"))
    drain()
    assert status(emp, bid) == "CONFIRMED"
    assert ok(move(emp, bid, future(60)))["status"] == "PENDING_APPROVAL"
    drain()
    (ev,) = _mock_events(admin, cid).values()
    assert ev["status"] == "cancelled"
    _pull(admin, rid)
    ok(admin.post(f"bookings/{bid}/approve"))
    drain()
    (ev,) = _mock_events(admin, cid).values()
    assert ev["status"] == "confirmed" and status(emp, bid) == "CONFIRMED"


def test_approval_after_a_room_became_exclusive_cannot_double_book(admin):
    a, b = add_member(admin), add_member(admin)
    rid = room(admin, requires_approval=True, is_shared_capacity=True)
    ids = [ok(book(x, rid, future(50)))["id"] for x in (a, b)]
    ok(admin.patch(f"resources/{rid}", {"is_shared_capacity": False}))
    ok(admin.post(f"bookings/{ids[0]}/approve"))
    refused(admin.post(f"bookings/{ids[1]}/approve"), "booking_conflict")


def test_approval_checks_the_present_capacity_and_time(admin):
    emp = add_member(admin)
    rid = room(admin, requires_approval=True)
    big = ok(book(emp, rid, future(50), attendee_count=4))["id"]
    late = ok(book(emp, rid, future(60)))["id"]
    ok(admin.patch(f"resources/{rid}", {"capacity": 2}))
    refused(admin.post(f"bookings/{big}/approve"), "capacity_exceeded", 422)
    sql(
        "UPDATE booking.bookings SET starts_at = now() - interval '3 hours',"
        " ends_at = now() - interval '1 hour' WHERE id = :id",
        id=late,
    )
    refused(admin.post(f"bookings/{late}/approve"), "booking_in_past", 422)


# ------------------------------------------------------------------ quotas and capacity


def test_moving_a_booking_respects_the_department_week(admin):
    dept = create_department(admin, "Sales")
    emp = add_member(admin, department_id=dept)
    rid = room(admin)
    ok(admin.put("booking/quotas", {"department_id": dept, "max_hours_per_week": 2}))
    monday = next_monday() + 10 * HOUR
    ok(book(emp, rid, monday, 2))
    bid = ok(book(emp, rid, monday + timedelta(days=7), 1))["id"]
    refused(move(emp, bid, monday + timedelta(days=1)), "department_quota_exceeded")
    ok(move(emp, bid, monday + timedelta(days=7), 2))  # its own hour is not counted twice


def test_the_quota_week_starts_on_monday_in_the_office(admin):
    dept = create_department(admin, "Sales")
    emp = add_member(admin, department_id=dept)
    rid = room(admin)
    ok(admin.put("booking/quotas", {"department_id": dept, "max_hours_per_week": 1}))
    monday = next_monday()
    ok(book(emp, rid, (monday + HOUR / 2).astimezone(UTC)))  # Sunday 21:30 or 22:30 UTC
    tuesday = monday + timedelta(days=1, hours=10)
    refused(book(emp, rid, tuesday.astimezone(UTC)), "department_quota_exceeded")


def test_the_quota_week_ends_with_sunday(admin):
    dept = create_department(admin, "Sales")
    emp = add_member(admin, department_id=dept)
    rid = room(admin)
    ok(admin.put("booking/quotas", {"department_id": dept, "max_hours_per_week": 1}))
    monday, week = next_monday(), timedelta(days=7)
    ok(book(emp, rid, (monday + week + HOUR / 2).astimezone(UTC)))
    sunday = (monday + week - 2 * HOUR).astimezone(UTC)
    ok(book(emp, rid, sunday))
    refused(book(emp, rid, sunday - 5 * HOUR), "department_quota_exceeded")


def test_booking_for_a_colleague_uses_only_the_colleagues_quota(admin):
    dept = create_department(admin, "Assistants")
    helper, boss = add_member(admin, department_id=dept), add_member(admin)
    rid = room(admin)
    settings(admin, max_active_bookings_per_user=1)
    ok(admin.put("booking/quotas", {"department_id": dept, "max_active_bookings": 1}))
    ok(book(helper, rid, future(50), booked_for_user_id=boss.user_id))
    ok(book(helper, rid, future(52)))
    refused(book(boss, rid, future(54)), "booking_quota_exceeded")


def test_requests_waiting_for_approval_count_against_the_personal_quota(admin):
    emp = add_member(admin)
    rid = room(admin, requires_approval=True)
    settings(admin, max_active_bookings_per_user=1)
    ok(book(emp, rid, future(50)))
    refused(book(emp, rid, future(52)), "booking_quota_exceeded")


def _race(calls):
    barrier, codes = threading.Barrier(len(calls)), []

    def go(call):
        barrier.wait()
        codes.append(call().status_code)

    threads = [threading.Thread(target=go, args=(c,)) for c in calls]
    [t.start() for t in threads]
    [t.join() for t in threads]
    return sorted(codes)


def test_parallel_bookings_of_different_rooms_cannot_beat_the_quota(admin):
    emp = add_member(admin)
    settings(admin, max_active_bookings_per_user=1)
    rooms = [room(admin, f"R{i}") for i in range(6)]
    calls = [lambda c=emp.clone(), r=r: book(c, r, future(50)) for r in rooms]
    assert _race(calls) == [201] + [409] * 5


def test_two_managers_may_set_one_quota_at_the_same_time(admin):
    dept = create_department(admin, "Sales")
    body = {"department_id": dept, "max_active_bookings": 3}
    calls = [lambda c=admin.clone(): c.put("booking/quotas", body) for _ in range(6)]
    assert _race(calls) == [200] * 6


def test_a_room_cannot_shrink_below_a_meeting_it_already_holds(admin):
    rid = room(admin, capacity=10)
    ok(book(admin, rid, future(50), attendee_count=8))
    refused(admin.patch(f"resources/{rid}", {"capacity": 4}), "capacity_below_booked")
    ok(admin.patch(f"resources/{rid}", {"capacity": 8}))


def test_a_block_cannot_be_moved_onto_bookings_of_a_shared_resource(admin):
    rid = room(admin, is_shared_capacity=True)
    ok(book(admin, rid, future(50)))
    block = {"resource_id": rid, "purpose": "Paint"}
    bid = ok(admin.post("bookings/blocks", {**block, **slot(future(60))}))["id"]
    refused(move(admin, bid, future(50)), "booking_conflict")
    refused(move(admin, bid, future(-90)), "booking_in_past", 422)


def test_a_repeated_booking_starts_in_the_hour_that_was_asked(admin):
    """When clocks go back 03:30 happens twice; the second one was requested."""
    settings(admin, max_days_ahead=400)
    year = datetime.now(UTC).year
    for y in (year, year + 1):
        sunday = max(d for d in range(25, 32) if datetime(y, 10, d).weekday() == 6)
        second = datetime(y, 10, sunday, 1, 30, tzinfo=UTC)
        if second > datetime.now(UTC):
            break
    rows = ok(repeat(admin, room(admin), second, timezone="Europe/Kyiv"))
    assert datetime.fromisoformat(rows[0]["starts_at"]) == second


# ------------------------------------------------------------------ waiting list


def test_a_promoted_place_still_needs_approval(admin):
    a, b = add_member(admin), add_member(admin)
    rid = room(admin, requires_approval=True)
    bid = ok(book(a, rid, future(50)))["id"]
    ok(admin.post(f"bookings/{bid}/approve"))
    ok(wait(b, rid, future(50)))
    ok(a.post(f"bookings/{bid}/cancel"))
    assert mine(b) == ["PENDING_APPROVAL"]
    assert "A waitlisted slot is yours" not in titles(b)


def test_the_waiting_list_is_no_way_around_the_minimum_priority(admin):
    emp = add_member(admin)
    rid = room(admin, min_priority=5)
    ok(book(admin, rid, future(50)))
    refused(wait(emp, rid, future(50)), "booking_priority_required", 403)


def test_nobody_waits_twice_for_the_same_time(admin):
    emp = add_member(admin)
    rid = room(admin, is_shared_capacity=True, capacity=2)
    full = ok(book(admin, rid, future(50), attendee_count=2))["id"]
    ok(wait(emp, rid, future(50)))
    refused(wait(emp, rid, future(50)), "already_waiting")
    ok(admin.post(f"bookings/{full}/cancel"))
    assert mine(emp) == ["CONFIRMED"]


def test_a_promotion_respects_the_quotas(admin):
    emp = add_member(admin)
    settings(admin, max_active_bookings_per_user=1)
    rid = room(admin)
    held = ok(book(admin, rid, future(50)))["id"]
    ok(wait(emp, rid, future(50)))
    ok(book(emp, rid, future(60)))
    ok(admin.post(f"bookings/{held}/cancel"))
    assert mine(emp) == ["CONFIRMED"]


def test_the_waiting_list_does_not_show_times_that_passed(admin):
    emp = add_member(admin)
    rid = room(admin)
    ok(book(admin, rid, future(50)))
    ok(wait(emp, rid, future(50)))
    assert len(ok(emp.get(f"resources/{rid}/waitlist"))) == 1
    sql(
        "UPDATE booking.waitlist SET starts_at = now() - interval '2 hours',"
        " ends_at = now() - interval '1 hour'"
    )
    assert ok(emp.get(f"resources/{rid}/waitlist")) == []


def test_more_capacity_or_a_reopened_room_serves_the_waiting_list(admin):
    a, b = add_member(admin), add_member(admin)
    desks = room(admin, "Desks", is_shared_capacity=True, capacity=1)
    ok(book(admin, desks, future(50)))
    ok(wait(a, desks, future(50)))
    ok(admin.patch(f"resources/{desks}", {"capacity": 2}))
    assert mine(a) == ["CONFIRMED"]
    rid = room(admin)
    held = ok(book(admin, rid, future(50)))["id"]
    ok(wait(b, rid, future(50)))
    ok(admin.patch(f"resources/{rid}", {"status": "INACTIVE"}))
    ok(admin.post(f"bookings/{held}/cancel"))
    assert mine(b) == []
    ok(admin.patch(f"resources/{rid}", {"status": "ACTIVE"}))
    assert mine(b) == ["CONFIRMED"]


def test_a_disabled_module_hands_out_no_places(admin):
    emp = add_member(admin)
    rid = room(admin)
    ev = event(admin, future(50))
    bid = ok(book(admin, rid, future(50), event_id=ev["id"]))["id"]
    ok(wait(emp, rid, future(50)))
    ok(admin.patch("modules/booking", {"enabled": False}))
    assert admin.get("bookings").status_code in (403, 404)
    ok(admin.post(f"events/{ev['id']}/cancel", {"reason": "off"}))
    ok(admin.patch("modules/booking", {"enabled": True}))
    assert status(admin, bid) == "CANCELLED" and mine(emp) == []


# ------------------------------------------------------------------ check-in


def _running(bid, minutes=30):
    sql(
        "UPDATE booking.bookings SET created_at = now() - interval '1 day',"
        " starts_at = now() - make_interval(mins => :m), ends_at = now() + interval '1 hour'"
        " WHERE id = :id",
        id=bid,
        m=minutes,
    )


def test_a_person_promoted_after_a_no_show_gets_time_to_come(admin):
    a, b = add_member(admin), add_member(admin)
    settings(admin, require_checkin=True, checkin_grace_minutes=10)
    rid = room(admin)
    bid = ok(book(a, rid, future(50)))["id"]
    ok(wait(b, rid, future(50)))
    _running(bid)
    sql(
        "UPDATE booking.waitlist SET starts_at = now() - interval '30 minutes',"
        " ends_at = now() + interval '1 hour'"
    )
    now = datetime.now(UTC)
    assert noshow(now) == {"released": 1}
    assert mine(b) == ["CONFIRMED"]
    assert noshow(now + timedelta(minutes=2)) == {"released": 0}
    assert noshow(now + timedelta(minutes=12)) == {"released": 1}
    assert mine(b) == ["NO_SHOW"]


def test_a_company_without_check_in_does_not_hold_up_the_others(admin, app, monkeypatch):
    from app.modules.booking import service
    from tests.conftest import create_org, signup_login

    monkeypatch.setattr(service, "NOSHOW_BATCH", 1, raising=False)
    other = signup_login(app, name="Other")
    create_org(other)
    _running(ok(book(other, room(other), future(50)))["id"], 50)
    settings(admin, require_checkin=True, checkin_grace_minutes=10)
    bid = ok(book(admin, room(admin), future(50)))["id"]
    _running(bid)
    assert noshow(datetime.now(UTC)) == {"released": 1}
    assert status(admin, bid) == "NO_SHOW"


def test_a_moved_booking_needs_a_new_check_in(admin):
    settings(admin, require_checkin=True, checkin_grace_minutes=10)
    now = datetime.now(UTC)
    bid = ok(book(admin, room(admin), now + timedelta(minutes=5)))["id"]
    ok(admin.post(f"bookings/{bid}/check-in"))
    assert ok(move(admin, bid, future(50)))["checked_in_at"] is None


def test_a_running_booking_can_end_earlier(admin):
    bid = ok(book(admin, room(admin), future(50)))["id"]
    _running(bid)
    b = ok(admin.get(f"bookings/{bid}"))
    end = iso(datetime.now(UTC) + timedelta(minutes=10))
    body = {"starts_at": b["starts_at"], "ends_at": end}
    ok(admin.post(f"bookings/{bid}/reschedule", body))
    body = {"starts_at": iso(datetime.now(UTC) - HOUR / 3), "ends_at": end}
    refused(admin.post(f"bookings/{bid}/reschedule", body), "booking_in_past", 422)


# ------------------------------------------------------------------ people are told


def test_the_owner_hears_when_a_manager_changes_a_booking(admin):
    emp = add_member(admin)
    rid = room(admin)
    first, second = (ok(book(emp, rid, future(h)))["id"] for h in (50, 60))
    ok(admin.post(f"bookings/{first}/cancel", {"reason": "Leak"}))
    ok(move(admin, second, future(70)))
    ok(emp.post(f"bookings/{second}/cancel"))
    seen = titles(emp)
    assert seen.count("Your booking was cancelled") == 1  # not told about one's own act
    assert "Your booking was moved" in seen
    assert "Your booking was moved" not in titles(admin)


def test_the_colleague_hears_that_the_calendar_declined(admin):
    boss = add_member(admin)
    cid, rid = _setup(admin)
    _put_external(admin, cid, "ev123", future(50), future(51))
    ok(book(admin, rid, future(50), booked_for_user_id=boss.user_id))
    assert "Booking declined by calendar: booking" in titles(boss)


def test_calendar_export_hides_a_private_event(admin):
    emp = add_member(admin)
    rid = room(admin)
    private = {"title": "Layoffs", "template_id": template_id(admin, "onboarding_session")}
    start = {"starts_at": iso(future(50)), "capabilities": ["booking"]}
    ev = ok(admin.post("events", {**private, **start}))
    bid = ok(book(admin, rid, future(50), event_id=ev["id"], purpose="Secret review"))["id"]
    period = {"from": iso(future(0)), "to": iso(future(90))}
    for path, params in ((f"bookings/{bid}/ics", None), (f"resources/{rid}/ics", period)):
        assert "Secret review" not in emp.get(path, params=params).text
        assert "Secret review" in admin.get(path, params=params).text


def test_cancelled_rows_do_not_push_bookings_out_of_the_feed(admin):
    rid = room(admin)
    ok(book(admin, rid, future(50)))
    sql(
        "INSERT INTO booking.bookings (id, organization_id, resource_id, user_id, kind, purpose,"
        " starts_at, ends_at, timezone, status, version)"
        " SELECT gen_random_uuid(), organization_id, resource_id, user_id, kind, '',"
        " starts_at - interval '2 hours', ends_at - interval '2 hours', timezone, 'CANCELLED', 1"
        " FROM booking.bookings, generate_series(1, 1000)"
    )
    period = {"from": iso(future(0)), "to": iso(future(90))}
    assert admin.get(f"resources/{rid}/ics", params=period).text.count("BEGIN:VEVENT") == 1


# ------------------------------------------------------------------ events and offboarding


def test_a_request_follows_its_event(admin):
    organizer = add_member(admin, roles=[{"role": "event_organizer"}])
    rid = room(admin, requires_approval=True)
    ev = event(organizer, future(72))
    bid = ok(book(organizer, rid, future(72), event_id=ev["id"]))["id"]
    ok(organizer.post(f"events/{ev['id']}/publish"))
    move_event(organizer, ev, future(75))
    moved = ok(admin.get(f"bookings/{bid}"))
    assert moved["status"] == "PENDING_APPROVAL"
    assert datetime.fromisoformat(moved["starts_at"]) == future(75)
    ok(organizer.post(f"events/{ev['id']}/cancel", {"reason": "off"}))
    assert status(admin, bid) == "CANCELLED"


def test_a_waiting_person_does_not_break_the_events_own_bookings(admin):
    emp = add_member(admin)
    rid = room(admin)
    start = future(72)
    ev = event(admin, start, ends_at=iso(start + 2 * HOUR))
    pair = [ok(book(admin, rid, start + i * HOUR, event_id=ev["id"]))["id"] for i in (0, 1)]
    ok(wait(emp, rid, start + HOUR))
    ok(admin.post(f"events/{ev['id']}/publish"))
    move_event(admin, ev, start + HOUR, 2)
    assert [status(admin, b) for b in pair] == ["CONFIRMED", "CONFIRMED"]
    assert mine(emp) == []


def test_offboarding_releases_everything_the_person_held(admin):
    leaver = add_member(admin)
    approval, busy = room(admin, "A", requires_approval=True), room(admin, "B")
    pending = ok(book(leaver, approval, future(50)))["id"]
    ok(book(admin, busy, future(50)))
    ok(wait(leaver, busy, future(50)))
    offboard(admin, leaver)
    assert status(admin, pending) == "CANCELLED"
    assert ok(admin.get(f"resources/{busy}/waitlist")) == []


def test_offboarding_an_assistant_keeps_the_colleagues_booking(admin):
    helper, boss = add_member(admin), add_member(admin)
    rid = room(admin)
    kept = ok(book(helper, rid, future(50), booked_for_user_id=boss.user_id))["id"]
    gone = ok(book(admin, rid, future(52), booked_for_user_id=helper.user_id))["id"]
    offboard(admin, helper)
    assert status(boss, kept) == "CONFIRMED" and status(admin, gone) == "CANCELLED"


def test_an_event_keeps_its_room_when_the_organizer_leaves(admin):
    organizer = add_member(admin, roles=[{"role": "event_organizer"}])
    rid = room(admin)
    ev = event(organizer, future(72))
    bid = ok(book(organizer, rid, future(72), event_id=ev["id"]))["id"]
    offboard(admin, organizer)
    assert ok(admin.get(f"events/{ev['id']}"))["organizer_user_id"] == admin.user_id
    b = ok(admin.get(f"bookings/{bid}"))
    assert (b["status"], b["user_id"]) == ("CONFIRMED", admin.user_id)


# ------------------------------------------------------------------ calendar


def test_a_declined_move_leaves_no_event_in_the_calendar(admin):
    cid, rid = _setup(admin)
    bid = ok(book(admin, rid, future(50)))["id"]
    drain()
    _put_external(admin, cid, "ev123", future(60), future(61))
    ok(move(admin, bid, future(60)))
    drain()
    assert status(admin, bid) == "REJECTED"
    own = _mock_events(admin, cid)["of" + bid.replace("-", "")]
    assert own["status"] == "cancelled"


def test_a_free_slot_is_not_declined_because_a_deletion_is_late(admin):
    _, rid = _setup(admin)
    old = ok(book(admin, rid, future(50)))["id"]
    drain()
    ok(admin.post(f"bookings/{old}/cancel"))
    new = ok(book(admin, rid, future(50)))["id"]
    sql(
        "UPDATE integration.outbox_deliveries d SET next_attempt_at = now() + interval '1 minute'"
        " FROM integration.outbox_events e WHERE e.id = d.event_id AND d.consumer = 'calendar.push'"
        " AND d.status = 'PENDING' AND e.payload->>'booking_id' = :id",
        id=old,
    )
    drain()
    assert status(admin, new) == "PENDING_EXTERNAL"
    _dispatch_until_settled(2)
    assert status(admin, new) == "CONFIRMED"


def test_a_place_freed_in_the_calendar_goes_to_the_waiting_list(admin):
    a, b = add_member(admin), add_member(admin)
    cid, rid = _setup(admin)
    _put_external(admin, cid, "ev123", future(50), future(51))
    _put_external(admin, cid, "ev456", future(60), future(61))
    _pull(admin, rid)
    ok(wait(a, rid, future(50)))
    ok(wait(b, rid, future(60)))
    _put_external(admin, cid, "ev123", future(50), future(51), cancelled=True)
    _put_external(admin, cid, "ev456", future(70), future(71))
    _pull(admin, rid)
    drain()
    assert mine(a) == ["CONFIRMED"] and mine(b) == ["CONFIRMED"]


def test_a_long_outage_is_one_issue_not_one_per_minute(admin):
    from app.core.scheduler import run_due

    cid, rid = _setup(admin)
    now = datetime.now(UTC)
    outage = {"calendar_id": CAL, "until": iso(now + timedelta(days=1))}
    ok(admin.post(f"calendar-connections/{cid}/mock/outage", outage))
    for minute in range(3):
        run_due(_sf(), now=now + timedelta(minutes=2 * minute), only={"calendar.pull"})
    assert len(_issues(admin, "PULL_FAILED")) == 1


@pytest.mark.parametrize("why", ["revoked", "disabled"])
def test_an_idle_resource_does_not_hold_up_the_pull(admin, app, monkeypatch, why):
    from app.core.config import get_settings
    from app.core.scheduler import run_due
    from tests.conftest import create_org, signup_login

    other = signup_login(app, name="Other")
    create_org(other)
    cid, _ = _setup(other)
    if why == "revoked":
        ok(other.post(f"calendar-connections/{cid}/revoke"))
    else:
        ok(other.patch("modules/booking", {"enabled": False}))
    _setup(admin)
    sql(
        "UPDATE booking.resources SET last_pulled_at = now() - interval '1 day' "
        "WHERE organization_id = :o",
        o=admin.org,
    )
    monkeypatch.setattr(get_settings(), "job_batch_size", 1)
    now = datetime.now(UTC)
    for minute in (0, 1, 2):
        run_due(_sf(), now=now + timedelta(minutes=minute), only={"calendar.pull"})
    (r,) = ok(admin.get("resources"))
    assert datetime.fromisoformat(r["last_pulled_at"]) > now - HOUR


def test_unlinking_waits_for_a_deletion_that_is_on_its_way(admin):
    cid, rid = _setup(admin)
    bid = ok(book(admin, rid, future(50)))["id"]
    drain()
    ok(admin.post(f"bookings/{bid}/cancel"))
    internal = {"mode": "INTERNAL"}
    refused(admin.put(f"resources/{rid}/calendar", internal), "resource_has_pending_sync")
    _dispatch_until_settled(1)
    ok(admin.put(f"resources/{rid}/calendar", internal))
    assert [e["status"] for e in _mock_events(admin, cid).values()] == ["cancelled"]


def test_google_free_and_all_day_events(sa_key):  # noqa: F811
    from app.modules.booking import providers

    key, creds = sa_key
    fake = FakeGoogle(key)
    day = {"start": {"date": "2027-07-01"}, "end": {"date": "2027-07-02"}, "etag": "1"}
    fake.events = {
        "busy1": {"id": "busy1", **day},
        "free1": {"id": "free1", "transparency": "transparent", **day},
    }

    def with_zone(req):
        r = fake(req)
        if req.url.path.endswith("/events"):
            return httpx.Response(r.status_code, json={**r.json(), "timeZone": "Europe/Kyiv"})
        return r

    google = providers.GoogleCalendarProvider(
        providers.validate_google_credentials(creds), transport=httpx.MockTransport(with_zone)
    )
    items = {e.id: e for e in google.changes(CAL, None)[0]}
    assert items["busy1"].starts_at == datetime(2027, 7, 1, tzinfo=KYIV)
    assert items["busy1"].ends_at == datetime(2027, 7, 2, tzinfo=KYIV)
    assert not items["busy1"].cancelled
    assert items["free1"].cancelled  # it holds no time, exactly as the push check sees it


def test_a_person_can_leave_the_waiting_list(admin):
    emp, other = add_member(admin), add_member(admin)
    rid = room(admin)
    held = ok(book(admin, rid, future(50)))["id"]
    entry = ok(wait(emp, rid, future(50)))["id"]
    ok(wait(other, rid, future(50)))
    assert other.delete(f"waitlist/{entry}").status_code == 404
    assert [w["id"] for w in ok(emp.get("waitlist"))] == [entry]
    for _ in range(2):
        assert emp.delete(f"waitlist/{entry}").status_code == 204
    assert ok(emp.get("waitlist")) == []
    ok(admin.post(f"bookings/{held}/cancel"))
    assert mine(emp) == [] and mine(other) == ["CONFIRMED"]
    promoted = other.get(f"resources/{rid}/waitlist")
    assert ok(promoted) == []


def test_seats_freed_at_an_instant_serve_the_booking_that_starts_then(admin):
    rid = room(admin, is_shared_capacity=True, capacity=4)
    start = future(50)
    ok(book(admin, rid, start, attendee_count=3))
    ok(book(admin, rid, start + HOUR, attendee_count=3))
    refused(book(admin, rid, start, 2, attendee_count=2), "booking_conflict")
    ok(book(admin, rid, start, 2, attendee_count=1))
