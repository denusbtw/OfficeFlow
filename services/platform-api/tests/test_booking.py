import threading

from tests.conftest import add_member, future, iso, template_id


def _room(api, name="Room A", capacity=8):
    r = api.post("resources", {"resource_type": "ROOM", "name": name, "capacity": capacity})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _book(api, rid, start, end, **extra):
    return api.post(
        "bookings",
        {
            "resource_id": rid,
            "starts_at": iso(start),
            "ends_at": iso(end),
            "purpose": "sync",
            **extra,
        },
    )


def test_only_office_manager_creates_resources(admin):
    emp = add_member(admin)
    om = add_member(admin, roles=[{"role": "office_manager"}])
    assert emp.post("resources", {"resource_type": "ROOM", "name": "X"}).status_code == 403
    assert om.post("resources", {"resource_type": "ROOM", "name": "X"}).status_code == 201
    assert om.post("resources", {"resource_type": "ROOM", "name": "X"}).status_code == 409


def test_overlap_rejected_adjacent_allowed(admin):
    rid = _room(admin)
    emp = add_member(admin)
    assert _book(emp, rid, future(10), future(11)).status_code == 201
    r = _book(admin, rid, future(10, 30), future(11, 30))
    assert r.status_code == 409 and r.json()["error"]["code"] == "booking_conflict"
    assert _book(admin, rid, future(11), future(12)).status_code == 201  # [) ranges touch


def test_concurrent_bookings_only_one_wins(admin):
    rid = _room(admin)
    users = [add_member(admin, name=f"U{i}") for i in range(6)]
    barrier = threading.Barrier(len(users))
    codes = []

    def go(u):
        c = u.clone()
        barrier.wait()
        codes.append(_book(c, rid, future(14), future(15)).status_code)

    threads = [threading.Thread(target=go, args=(u,)) for u in users]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(codes) == [201] + [409] * 5


def test_cancel_frees_slot_and_permissions(admin):
    rid = _room(admin)
    a = add_member(admin)
    b = add_member(admin)
    bid = _book(a, rid, future(9), future(10)).json()["id"]
    assert b.post(f"bookings/{bid}/cancel").status_code == 403
    r = a.post(f"bookings/{bid}/cancel", {"reason": "not needed"})
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED"
    assert a.post(f"bookings/{bid}/cancel").status_code == 409
    assert _book(b, rid, future(9), future(10)).status_code == 201


def test_reschedule(admin):
    rid = _room(admin)
    b1 = _book(admin, rid, future(9), future(10)).json()["id"]
    _book(admin, rid, future(11), future(12))
    r = admin.post(
        f"bookings/{b1}/reschedule",
        {"starts_at": iso(future(10, 30)), "ends_at": iso(future(11, 30))},
    )
    assert r.status_code == 409
    r = admin.post(
        f"bookings/{b1}/reschedule", {"starts_at": iso(future(10)), "ends_at": iso(future(11))}
    )
    assert r.status_code == 200 and r.json()["version"] == 2


def test_rules(admin):
    rid = _room(admin, capacity=4)
    r = _book(admin, rid, future(9), future(10), attendee_count=5)
    assert r.status_code == 422 and r.json()["error"]["code"] == "capacity_exceeded"
    r = _book(admin, rid, future(9), future(20))
    assert r.status_code == 422 and r.json()["error"]["code"] == "booking_too_long"
    r = _book(admin, rid, future(-72), future(-71))
    assert r.status_code == 422 and r.json()["error"]["code"] == "booking_in_past"
    r = _book(admin, rid, future(10), future(9))
    assert r.status_code == 422
    admin.patch(f"resources/{rid}", {"status": "INACTIVE"})
    r = _book(admin, rid, future(9), future(10))
    assert r.status_code == 409 and r.json()["error"]["code"] == "resource_inactive"


def test_admin_block_conflicts_and_blocks(admin):
    rid = _room(admin)
    emp = add_member(admin)
    _book(emp, rid, future(9), future(10))
    r = admin.post(
        "bookings/blocks",
        {
            "resource_id": rid,
            "starts_at": iso(future(8)),
            "ends_at": iso(future(12)),
            "purpose": "Maintenance",
        },
    )
    assert r.status_code == 409
    r = admin.post(
        "bookings/blocks",
        {
            "resource_id": rid,
            "starts_at": iso(future(12)),
            "ends_at": iso(future(14)),
            "purpose": "Maintenance",
        },
    )
    assert r.status_code == 201
    assert _book(emp, rid, future(13), future(14)).status_code == 409
    assert (
        emp.post(
            "bookings/blocks",
            {
                "resource_id": rid,
                "starts_at": iso(future(20)),
                "ends_at": iso(future(21)),
                "purpose": "x",
            },
        ).status_code
        == 403
    )


def test_availability(admin):
    big = _room(admin, "Big", 20)
    small = _room(admin, "Small", 4)
    _book(admin, big, future(9), future(10))
    r = admin.get(
        "resources/availability", params={"from": iso(future(9, 30)), "to": iso(future(10, 30))}
    )
    got = {x["resource"]["id"]: x["available"] for x in r.json()}
    assert got == {big: False, small: True}
    r = admin.get(
        "resources/availability",
        params={"from": iso(future(9, 30)), "to": iso(future(10, 30)), "min_capacity": 10},
    )
    assert [x["resource"]["id"] for x in r.json()] == [big]


def test_idempotent_booking(admin):
    rid = _room(admin)
    body = {"resource_id": rid, "starts_at": iso(future(9)), "ends_at": iso(future(10))}
    r1 = admin.post("bookings", body, headers={"Idempotency-Key": "abc"})
    r2 = admin.post("bookings", body, headers={"Idempotency-Key": "abc"})
    assert r1.status_code == r2.status_code == 201 and r1.json()["id"] == r2.json()["id"]
    assert admin.get("bookings").json()["total"] == 1


def test_event_link_and_cancellation_cascade(admin):
    rid = _room(admin)
    party = admin.post(
        "events",
        {
            "title": "Party",
            "template_id": template_id(admin, "training"),
            "starts_at": iso(future(48)),
        },
    ).json()
    bid = _book(admin, rid, future(48), future(49), event_id=party["id"]).json()["id"]
    other = add_member(admin)
    # Not the organizer -> cannot attach bookings to the event (and draft is invisible).
    assert _book(other, rid, future(50), future(51), event_id=party["id"]).status_code == 404
    r = admin.post(f"events/{party['id']}/cancel", {"reason": "postponed"})
    assert r.status_code == 200
    b = admin.get(f"bookings/{bid}").json()
    assert b["status"] == "CANCELLED" and b["cancel_reason"] == "event cancelled"
    r = _book(admin, rid, future(52), future(53), event_id=party["id"])
    assert r.status_code == 409


def test_event_without_booking_capability(admin):
    rid = _room(admin)
    ev = admin.post(
        "events",
        {
            "title": "Webinar",
            "template_id": template_id(admin, "webinar"),
            "starts_at": iso(future(48)),
            "location_mode": "ONLINE",
            "online_url": "https://meet.example.com/x",
        },
    ).json()
    r = _book(admin, rid, future(48), future(49), event_id=ev["id"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "booking_capability_missing"


def test_booking_works_with_events_disabled(admin):
    rid = _room(admin)
    admin.patch("modules/events", {"enabled": False})
    assert _book(admin, rid, future(9), future(10)).status_code == 201
