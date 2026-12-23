"""Regressions for the Booking/Events defects of the final business audit
(NB-01, 04, 07, 08, 10, 12, 13, 14, 16; D-020, D-031)."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tests.conftest import add_member, drain, future, iso


def ok(r, *codes):
    assert r.status_code in (codes or (200, 201, 204)), (r.status_code, r.text)
    return r.json() if r.content else None


def code(r):
    return r.json()["error"]["code"]


def room(api, name="R1", **kw):
    body = {"resource_type": "ROOM", "name": name, "capacity": 4, "max_booking_minutes": 600, **kw}
    return ok(api.post("resources", body))["id"]


def book(api, rid, start, end, **kw):
    body = {"resource_id": rid, "starts_at": iso(start), "ends_at": iso(end), **kw}
    return api.post("bookings", body)


def event(api, start, **kw):
    body = {
        "title": "Planning",
        "category": "meeting",
        "starts_at": iso(start),
        "ends_at": iso(start + timedelta(hours=1)),
        "capabilities": ["rsvp", "booking"],
        **kw,
    }
    return ok(api.post("events", body))


def series(api, **kw):
    start = (datetime.now(UTC) + timedelta(days=3)).replace(
        tzinfo=None, hour=10, minute=0, second=0, microsecond=0
    )
    body = {
        "title": "Weekly",
        "category": "meeting",
        "start_local": start.isoformat(),
        "capabilities": ["rsvp", "booking"],
        "recurrence": {"freq": "WEEKLY", "count": 3},
        **kw,
    }
    return ok(api.post("event-series", body))


def titles(api):
    drain()
    return [n["title"] for n in ok(api.get("notifications"))["items"]]


def test_shared_resource_cannot_turn_exclusive_over_overlapping_bookings(admin):
    rid = room(admin, is_shared_capacity=True)
    s, e = future(50), future(51)
    ok(book(admin, rid, s, e, attendee_count=1))
    ok(book(admin, rid, s, e, attendee_count=1))
    r = admin.patch(f"resources/{rid}", {"is_shared_capacity": False})
    assert r.status_code == 409 and code(r) == "capacity_below_booked", r.text
    r = admin.patch(f"resources/{rid}", {"capacity": 1})
    assert r.status_code == 409 and code(r) == "capacity_below_booked", r.text


def test_toggled_exclusive_resource_protects_existing_bookings(admin):
    rid = room(admin, is_shared_capacity=True)
    s, e = future(50), future(51)
    ok(book(admin, rid, s, e, attendee_count=1))
    ok(admin.patch(f"resources/{rid}", {"is_shared_capacity": False}))
    r = book(admin, rid, s, e)
    assert r.status_code == 409 and code(r) == "booking_conflict", r.text


def test_shared_capacity_counts_peak_not_sum(admin):
    rid = room(admin, is_shared_capacity=True, capacity=2)
    d = future(50)
    ok(book(admin, rid, d, d + timedelta(hours=1), attendee_count=1))
    ok(book(admin, rid, d + timedelta(hours=1), d + timedelta(hours=2), attendee_count=1))
    ok(book(admin, rid, d, d + timedelta(hours=2), attendee_count=1))
    assert book(admin, rid, d, d + timedelta(hours=2), attendee_count=1).status_code == 409


def test_recurring_booking_keeps_wall_clock_time_across_dst(admin):
    ok(admin.patch("modules/booking", {"enabled": True, "settings": {"max_days_ahead": 365}}))
    rid = room(admin)
    zone = ZoneInfo("Europe/Kyiv")
    now = datetime.now(zone)
    # The next last-Sunday-of-March transition: book the Monday before it, twice.
    year = now.year if now.month < 3 else now.year + 1
    sunday = max(
        datetime(year, 3, d, 10, 0, tzinfo=zone)
        for d in range(25, 32)
        if datetime(year, 3, d).weekday() == 6
    )
    start = sunday - timedelta(days=6)
    body = {
        "resource_id": rid,
        "starts_at": iso(start),
        "ends_at": iso(start + timedelta(hours=1)),
        "timezone": "Europe/Kyiv",
        "freq": "WEEKLY",
        "count": 2,
    }
    r = admin.post("bookings/recurring", body)
    assert r.status_code == 201, r.text
    items = r.json() if isinstance(r.json(), list) else r.json()["items"]
    local = [datetime.fromisoformat(b["starts_at"]).astimezone(zone).hour for b in items]
    assert local == [10, 10]


def test_waitlist_rejects_free_slot(admin):
    rid = room(admin)
    r = admin.post(
        f"resources/{rid}/waitlist", {"starts_at": iso(future(50)), "ends_at": iso(future(51))}
    )
    assert r.status_code == 409 and code(r) == "slot_available", r.text


def test_reschedule_promotes_waitlist_and_notifies(admin):
    rid = room(admin)
    other = add_member(admin)
    b = ok(book(admin, rid, future(50), future(51)))
    ok(
        other.post(
            f"resources/{rid}/waitlist",
            {"starts_at": iso(future(50)), "ends_at": iso(future(51))},
        )
    )
    ok(
        admin.post(
            f"bookings/{b['id']}/reschedule",
            {"starts_at": iso(future(60)), "ends_at": iso(future(61))},
        )
    )
    mine = ok(other.get("bookings", params={"mine": True}))["items"]
    assert [x["status"] for x in mine] == ["CONFIRMED"]
    assert "A waitlisted slot is yours" in titles(other)


def test_deactivating_a_resource_notifies_booking_owners(admin):
    rid = room(admin)
    other = add_member(admin)
    ok(book(other, rid, future(50), future(51)))
    ok(admin.patch(f"resources/{rid}", {"status": "INACTIVE"}))
    assert "Your booked resource was deactivated" in titles(other)


def test_published_event_reschedule_moves_or_cancels_bookings(admin):
    free, taken = room(admin, "A"), room(admin, "B")
    start = future(72)
    ev = event(admin, start)
    moved = ok(book(admin, free, start, start + timedelta(hours=1), event_id=ev["id"]))
    lost = ok(book(admin, taken, start, start + timedelta(hours=1), event_id=ev["id"]))
    new = start + timedelta(hours=3)
    ok(book(admin, taken, new, new + timedelta(hours=1)))
    ok(admin.post(f"events/{ev['id']}/publish"))
    version = ok(admin.get(f"events/{ev['id']}"))["version"]
    out = ok(
        admin.post(
            f"events/{ev['id']}/reschedule",
            {"starts_at": iso(new), "ends_at": iso(new + timedelta(hours=1))},
            headers={"If-Match": str(version)},
        )
    )
    assert out["status"] == "SCHEDULED"
    after = ok(admin.get(f"bookings/{moved['id']}"))
    assert datetime.fromisoformat(after["starts_at"]) == new and after["status"] == "CONFIRMED"
    assert ok(admin.get(f"bookings/{lost['id']}"))["status"] == "CANCELLED"
    seen = titles(admin)
    assert "Booking moved with its event" in seen
    assert "Booking cancelled: event moved and the slot is taken" in seen
    stale = admin.post(
        f"events/{ev['id']}/reschedule",
        {"starts_at": iso(new), "ends_at": iso(new + timedelta(hours=1))},
        headers={"If-Match": str(version)},
    )
    assert stale.status_code == 412


@pytest.mark.parametrize("shift", [1, -1])
def test_back_to_back_bookings_of_an_event_move_together(admin, shift):
    """The first booking's new slot is the second one's old slot (and the reverse)."""
    rid = room(admin, "A")
    start, hour = future(72), timedelta(hours=1)
    ev = event(admin, start, ends_at=iso(start + 2 * hour))
    pair = [
        ok(book(admin, rid, start + i * hour, start + (i + 1) * hour, event_id=ev["id"]))
        for i in (0, 1)
    ]
    ok(admin.post(f"events/{ev['id']}/publish"))
    version = ok(admin.get(f"events/{ev['id']}"))["version"]
    new = start + shift * hour
    ok(
        admin.post(
            f"events/{ev['id']}/reschedule",
            {"starts_at": iso(new), "ends_at": iso(new + 2 * hour)},
            headers={"If-Match": str(version)},
        )
    )
    after = [ok(admin.get(f"bookings/{b['id']}")) for b in pair]
    assert [b["status"] for b in after] == ["CONFIRMED", "CONFIRMED"]
    assert [datetime.fromisoformat(b["starts_at"]) for b in after] == [new, new + hour]


def test_series_change_from_a_date_moves_following_occurrences_and_bookings(admin):
    s = series(admin)
    ok(admin.post(f"event-series/{s['id']}/publish"))
    s = ok(admin.get(f"event-series/{s['id']}"))
    first, second = s["occurrences"][0], s["occurrences"][1]
    rid = room(admin)
    bookings = []
    for occ in (first, second):
        st = datetime.fromisoformat(occ["starts_at"])
        bookings.append(ok(book(admin, rid, st, st + timedelta(hours=1), event_id=occ["id"])))
    out = ok(
        admin.patch(
            f"event-series/{s['id']}",
            {"start_time": "15:00:00", "from_date": second["occurrence_key"]},
            headers={"If-Match": str(s["version"])},
        )
    )
    assert out["occurrences"][0]["starts_at"] == first["starts_at"]
    assert out["occurrences"][1]["starts_at"] != second["starts_at"]
    a, b = (ok(admin.get(f"bookings/{x['id']}")) for x in bookings)
    assert a["starts_at"] == bookings[0]["starts_at"]
    assert datetime.fromisoformat(b["starts_at"]) == datetime.fromisoformat(
        out["occurrences"][1]["starts_at"]
    )


def test_offboarding_frees_seats_and_reassigns_events(admin):
    organizer = add_member(admin, roles=[{"role": "event_organizer"}], name="Org")
    leaver, waiting = add_member(admin, name="Leaver"), add_member(admin, name="Waiting")
    full = event(admin, future(72), capacity=1)
    ok(admin.post(f"events/{full['id']}/publish"))
    ok(leaver.post(f"events/{full['id']}/rsvp", {"status": "ACCEPTED"}))
    ok(waiting.post(f"events/{full['id']}/waitlist"))
    theirs = event(organizer, future(80))
    ok(organizer.post(f"events/{theirs['id']}/publish"))
    owned_series = series(organizer)
    members = ok(admin.get("organizations/current/members"))
    members = members["items"] if isinstance(members, dict) else members
    for who in (leaver, organizer):
        m = next(x for x in members if x["user_id"] == who.user_id)
        mid = m.get("membership_id", m.get("id"))
        ok(admin.patch(f"organizations/current/members/{mid}", {"status": "DEACTIVATED"}))
    rows = ok(admin.get(f"events/{full['id']}/participants"))["items"]
    by_user = {p["user_id"]: p["rsvp_status"] for p in rows}
    assert by_user[leaver.user_id] == "CANCELLED"
    assert by_user[waiting.user_id] == "ACCEPTED"
    assert ok(admin.get(f"events/{theirs['id']}"))["organizer_user_id"] == admin.user_id
    handed = ok(admin.get(f"event-series/{owned_series['id']}"))
    assert handed["organizer_user_id"] == admin.user_id


def test_reschedule_keeps_the_events_own_back_to_back_bookings(admin):
    rid = room(admin)
    start = future(96)
    hour = timedelta(hours=1)
    ev = event(admin, start, ends_at=iso(start + 2 * hour))
    first = ok(book(admin, rid, start, start + hour, event_id=ev["id"]))
    second = ok(book(admin, rid, start + hour, start + 2 * hour, event_id=ev["id"]))
    ok(admin.post(f"events/{ev['id']}/publish"))
    for new in (start + hour, start):  # later, then back again
        version = ok(admin.get(f"events/{ev['id']}"))["version"]
        ok(
            admin.post(
                f"events/{ev['id']}/reschedule",
                {"starts_at": iso(new), "ends_at": iso(new + 2 * hour)},
                headers={"If-Match": str(version)},
            )
        )
        for booking, offset in ((first, 0), (second, 1)):
            now = ok(admin.get(f"bookings/{booking['id']}"))
            assert now["status"] == "CONFIRMED"
            assert datetime.fromisoformat(now["starts_at"]) == new + offset * hour
