"""What the events module refuses: strangers, wrong states, impossible values."""

import uuid
from datetime import UTC, datetime, timedelta

from tests.conftest import add_member, create_department, future, iso, template_id

NOBODY = str(uuid.uuid4())


def code(r, status):
    assert r.status_code == status, r.text
    return r.json()["error"]["code"]


def ok(r):
    assert r.status_code < 300, r.text
    return r.json() if r.content else None


def make(api, **over):
    body = {"title": "Talk", "category": "custom", "starts_at": iso(future(48))}
    if "template_id" not in over:
        body["capabilities"] = ["rsvp"]
    return ok(api.post("events", body | over))


def publish(api, ev):
    return ok(api.post(f"events/{ev['id']}/publish"))


def patch(api, ev, **changes):
    version = {"If-Match": str(ev["version"])}
    return api.patch(f"events/{ev['id']}", changes, headers=version)


def test_templates(admin):
    body = {"key": "offsite", "name": "Offsite", "category": "offsite", "capabilities": ["rsvp"]}
    made = ok(admin.post("event-templates", body))
    assert code(admin.post("event-templates", body), 409) == "template_key_taken"
    url = f"event-templates/{made['id']}"
    assert admin.patch(url, {"name": None}).status_code == 422
    ok(admin.patch(url, {"archived": True}))
    keys = {t["key"] for t in ok(admin.get("event-templates"))}
    everything = {
        t["key"] for t in ok(admin.get("event-templates", params={"include_archived": True}))
    }
    assert everything - keys == {"offsite"}
    event = {"title": "x", "starts_at": iso(future(48))}
    r = admin.post("events", {**event, "template_id": made["id"]})
    assert code(r, 422) == "template_archived"
    assert code(admin.post("events", {**event, "template_id": NOBODY}), 422) == "unknown_template"


def test_an_event_has_a_possible_period_place_and_audience(admin):
    organizer = add_member(admin, roles=[{"role": "event_organizer"}])
    other = create_department(admin, "Sales")
    good = {"title": "x", "category": "custom", "starts_at": iso(future(48))}
    for change, why in (
        ({"ends_at": iso(future(47))}, "invalid_period"),
        ({"registration_deadline": iso(future(49))}, "invalid_deadline"),
        ({"visibility": "DEPARTMENT"}, "department_required"),
        ({"location_mode": "ONLINE"}, "online_url_required"),
        ({"department_id": NOBODY}, "unknown_department"),
    ):
        assert code(admin.post("events", good | change), 422) == why
    if organizer.post("events", good).status_code == 201:
        r = add_member(admin).post("events", good | {"department_id": other})
        assert r.status_code == 403
    ok(admin.patch("modules/events", {"settings": {"max_capacity": 5}}))
    assert code(admin.post("events", good | {"capacity": 6}), 422) == "capacity_limit"


def test_only_the_organizer_changes_an_event(admin):
    ev = publish(admin, make(admin))
    stranger = add_member(admin)
    url = f"events/{ev['id']}"
    match = {"If-Match": str(ev["version"])}
    moved = {"starts_at": iso(future(50)), "ends_at": iso(future(51))}
    period = {"title": "One", **moved}
    here = {"user_id": stranger.user_id, "status": "PRESENT"}
    for r in (
        stranger.patch(url, {"title": "Mine"}, headers=match),
        stranger.post(f"{url}/reschedule", moved, headers=match),
        stranger.post(f"{url}/cancel", {"reason": "x"}),
        stranger.post(f"{url}/start"),
        stranger.post(f"{url}/invitations", {"user_ids": [stranger.user_id]}),
        stranger.post(f"{url}/guests", {"full_name": "Eve"}),
        stranger.post(f"{url}/guests/{NOBODY}/check-in"),
        stranger.post(f"{url}/check-in-code", {}),
        stranger.post(f"{url}/sessions", period),
        stranger.request("DELETE", f"{url}/participants/{admin.user_id}"),
        stranger.put(f"{url}/attendance", {"entries": [here]}),
    ):
        assert r.status_code == 403, (r.request.method, r.request.url, r.text)
    after = ok(admin.get(url))
    assert [after[k] for k in ("title", "status", "version")] == [
        "Talk",
        "SCHEDULED",
        ev["version"],
    ]
    assert ok(admin.get(f"{url}/guests")) == [] == ok(admin.get(f"{url}/sessions"))


def test_a_move_needs_a_future_period_and_the_current_version(admin):
    draft = make(admin)
    url = f"events/{draft['id']}/reschedule"

    def move(ev, start, end, version=None):
        headers = {"If-Match": str(version or ev["version"])}
        return admin.post(url, {"starts_at": iso(start), "ends_at": iso(end)}, headers=headers)

    assert move(draft, future(50), future(51)).status_code == 409
    draft = ok(patch(admin, draft, registration_deadline=iso(future(47))))
    assert patch(admin, draft, title=None).status_code == 422
    assert patch(admin, draft | {"version": 99}, title="x").status_code == 412
    ev = publish(admin, draft)
    assert code(move(ev, future(51), future(50)), 422) == "invalid_period"
    past = datetime.now(UTC) - timedelta(hours=2)
    assert code(move(ev, past, future(50)), 422) == "event_in_past"
    assert move(ev, future(50), future(51), version=99).status_code == 412
    # The deadline keeps its distance to the start.
    after = ok(move(ev, future(58), future(59)))
    shift = [datetime.fromisoformat(e["registration_deadline"]) for e in (ev, after)]
    assert shift[1] - shift[0] == timedelta(hours=10)


def test_transitions_follow_the_state(admin):
    ev = make(admin)
    url = f"events/{ev['id']}"
    assert code(admin.post(f"{url}/submit"), 409) == "approval_not_required"
    assert admin.post(f"{url}/complete").status_code == 409
    assert admin.post(f"{url}/explode").status_code in (404, 405)
    ok(admin.post(f"{url}/cancel", {"reason": "no budget"}))
    assert admin.post(f"{url}/publish").status_code == 409
    assert patch(admin, ok(admin.get(url)), title="x").status_code == 409
    assert admin.post(f"{url}/invitations", {"user_ids": [admin.user_id]}).status_code == 409
    assert admin.post(f"{url}/guests", {"full_name": "Eve"}).status_code == 409
    period = {"title": "One", "starts_at": ev["starts_at"], "ends_at": ev["ends_at"]}
    assert admin.post(f"{url}/sessions", period).status_code == 409
    approval = make(admin, template_id=template_id(admin, "corporate_party"))
    url = f"events/{approval['id']}"
    ok(admin.post(f"{url}/submit"))
    assert code(admin.post(f"{url}/approve"), 403) == "self_approval_forbidden"
    assert code(add_member(admin).post(f"{url}/approve"), 404)


def test_registration_and_invitations(admin):
    guest, declined = add_member(admin), add_member(admin)
    quiet = publish(admin, make(admin, capabilities=[]))
    yes = {"status": "ACCEPTED"}
    assert code(guest.post(f"events/{quiet['id']}/rsvp", yes), 409) == "rsvp_disabled"
    ev = publish(admin, make(admin))
    url = f"events/{ev['id']}"
    assert code(admin.post(f"{url}/invitations", {"user_ids": [NOBODY]}), 422) == "unknown_users"
    r = admin.post(f"{url}/invitations", {"department_ids": [NOBODY]})
    assert code(r, 422) == "unknown_department"
    ok(guest.post(f"{url}/rsvp", yes))
    ok(declined.post(f"{url}/rsvp", {"status": "DECLINED"}))
    shown = ok(admin.get(f"{url}/participants", params={"rsvp_status": "DECLINED"}))
    assert [p["user_id"] for p in shown["items"]] == [declined.user_id]
    assert admin.request("DELETE", f"{url}/participants/{NOBODY}").status_code == 404
    ok(admin.request("DELETE", f"{url}/participants/{guest.user_id}"))
    assert code(guest.post(f"{url}/rsvp", yes), 403) == "participation_cancelled"


def test_lists_are_filtered(admin):
    sales = create_department(admin, "Sales")
    near = make(admin, title="Near", starts_at=iso(future(30)))
    far = make(admin, title="Far", starts_at=iso(future(300)), department_id=sales)

    def titles(**params):
        return [e["title"] for e in ok(admin.get("events", params=params))["items"]]

    assert titles() == [near["title"], far["title"]]
    assert titles(**{"from": iso(future(100))}) == ["Far"] == titles(department_id=sales)
    assert titles(to=iso(future(100))) == ["Near"]
    assert titles(status="CANCELLED") == []
    assert add_member(admin).get("events", params={"mine": True}).json()["items"] == []


def test_a_check_in_code_works_for_those_who_attend(admin):
    guest, declined, late = (add_member(admin) for _ in range(3))
    now = datetime.now(UTC)
    times = {"starts_at": iso(now + timedelta(minutes=5)), "ends_at": iso(now + timedelta(hours=1))}
    ev = make(admin, capacity=1, **times)
    url = f"events/{ev['id']}"
    assert admin.post(f"{url}/check-in-code", {}).status_code == 409  # still a draft
    publish(admin, ev)
    ok(guest.post(f"{url}/rsvp", {"status": "ACCEPTED"}))
    ok(declined.post(f"{url}/rsvp", {"status": "DECLINED"}))
    ok(late.post(f"{url}/waitlist"))
    old = ok(admin.post(f"{url}/check-in-code", {}))["token"]
    token = ok(admin.post(f"{url}/check-in-code", {}))["token"]

    def scan(api, **body):
        return api.post(f"{url}/check-in/qr", {"token": token, **body})

    assert code(scan(guest, token=old), 422) == "invalid_qr_token"  # a new code ends the old one
    assert code(scan(declined), 403) == "not_attending"
    assert code(scan(late), 409) == "waitlisted"
    assert code(declined.post(f"{url}/check-in"), 403) == "not_attending"
    assert code(late.post(f"{url}/check-in"), 409) == "waitlisted"
    assert code(scan(guest, user_id=late.user_id), 403) == "permission_denied"
    assert scan(admin, user_id=NOBODY).status_code == 404
    assert ok(scan(admin, user_id=guest.user_id))["already_checked_in"] is False
    assert ok(scan(guest))["already_checked_in"] is True

    visitor = ok(admin.post(f"{url}/guests", {"full_name": "Ada", "email": "ada@example.com"}))
    assert admin.post(f"{url}/guests/{NOBODY}/check-in").status_code == 404
    arrived = [ok(admin.post(f"{url}/guests/{visitor['id']}/check-in")) for _ in range(2)]
    assert arrived[0] == arrived[1] and arrived[0]["status"] == "CHECKED_IN"

    assert admin.put(f"{url}/attendance", {"entries": []}).status_code == 422
    tomorrow = publish(admin, make(admin))
    assert code(guest.post(f"events/{tomorrow['id']}/check-in"), 409) == "check_in_closed"


def test_an_invite_only_event_stays_closed(admin):
    now = datetime.now(UTC)
    times = {"starts_at": iso(now + timedelta(minutes=5)), "ends_at": iso(now + timedelta(hours=1))}
    ev = publish(admin, make(admin, visibility="INVITE_ONLY", **times))
    url = f"events/{ev['id']}"
    token = ok(admin.post(f"{url}/check-in-code", {}))["token"]
    stranger = add_member(admin)
    for r in (
        stranger.get(url),
        stranger.post(f"{url}/rsvp", {"status": "ACCEPTED"}),
        stranger.post(f"{url}/check-in"),
        stranger.post(f"{url}/check-in/qr", {"token": token}),
    ):
        assert r.status_code == 404
    r = admin.post(f"{url}/check-in/qr", {"token": token, "user_id": stranger.user_id})
    assert code(r, 403) == "not_invited"


def test_the_agenda_stays_inside_the_event(admin):
    ev = make(admin, ends_at=iso(future(50)))
    url = f"events/{ev['id']}/sessions"

    def item(start, end):
        return {"title": "One", "starts_at": iso(future(start)), "ends_at": iso(future(end))}

    assert code(admin.post(url, item(47, 49)), 422) == "session_outside_event"
    assert admin.post(url, item(49, 49)).status_code == 422
    made = ok(admin.post(url, item(48.5, 49)))
    assert code(admin.put(f"{url}/{made['id']}", item(49, 51)), 422) == "session_outside_event"
    ok(admin.put(f"{url}/{made['id']}", item(49, 50)))
    assert admin.put(f"{url}/{NOBODY}", item(49, 50)).status_code == 404
    ok(admin.request("DELETE", f"{url}/{made['id']}"))
    assert ok(admin.get(url)) == []


def test_series(admin):
    first = (datetime.now(UTC) + timedelta(days=3)).strftime("%Y-%m-%dT10:00:00")
    body = {
        "title": "Standup",
        "category": "custom",
        "start_local": first,
        "duration_minutes": 30,
        "recurrence": {"freq": "DAILY", "count": 3},
    }
    for bad in (
        {"count": 3, "until": iso(future(90))},
        {"by_weekday": [1]},
        {"freq": "WEEKLY", "by_weekday": [7]},
    ):
        recurrence = body["recurrence"] | bad  # type: ignore[operator]
        assert admin.post("event-series", body | {"recurrence": recurrence}).status_code == 422
    made = ok(admin.post("event-series", body))
    url = f"event-series/{made['id']}"
    stranger = add_member(admin)
    assert ok(stranger.get("event-series")) == []
    assert [s["id"] for s in ok(admin.get("event-series"))] == [made["id"]]
    for r in (
        stranger.get(url),
        stranger.post(f"{url}/publish"),
        stranger.post(f"{url}/submit"),
        stranger.post(f"{url}/end"),
        admin.get(f"event-series/{NOBODY}"),
    ):
        assert r.status_code in (403, 404)
    tag = {"If-Match": admin.get(url).headers["ETag"]}
    assert admin.patch(url, {"title": None}, headers=tag).status_code == 422
    assert admin.patch(url, {"title": "x"}, headers={"If-Match": "99"}).status_code == 412
    r = admin.patch(url, {"count": 2, "until": iso(future(90))}, headers=tag)
    assert r.status_code == 422
    assert code(admin.post(f"{url}/submit"), 409) == "approval_not_required"
    ok(admin.post(f"{url}/end"))
    tag = {"If-Match": admin.get(url).headers["ETag"]}
    assert admin.patch(url, {"title": "x"}, headers=tag).status_code == 409
    assert admin.post(f"{url}/publish").status_code == 409
