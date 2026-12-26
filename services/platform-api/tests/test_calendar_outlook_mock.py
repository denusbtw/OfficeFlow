"""Two-way booking synchronization over the local Outlook-shaped MOCK API."""

import uuid
from datetime import UTC

from tests.conftest import add_member, create_org, drain, future, iso, signup_login
from tests.test_calendar_sync import CAL, _book, _setup


def graph_dt(t):
    return {"dateTime": t.astimezone(UTC).replace(tzinfo=None).isoformat(), "timeZone": "UTC"}


def sample(start, end):
    return {
        "transactionId": str(uuid.uuid4()),
        "subject": "OfficeFlow synthetic demo",
        "start": graph_dt(start),
        "end": graph_dt(end),
    }


def route(cid):
    return f"calendar-connections/{cid}/mock/outlook/calendars/{CAL}/events"


def test_outlook_mock_reflects_real_booking_push_and_external_edit(admin):
    cid, rid = _setup(admin)
    url = route(cid)
    start, end = future(10), future(11)
    booking = _book(admin, rid, start, end).json()
    assert booking["status"] == "PENDING_EXTERNAL"
    assert admin.get(url).json()["value"] == []
    drain()
    external = admin.get(url)
    assert external.headers["X-OfficeFlow-Provider-Mode"] == "MOCK"
    (event,) = external.json()["value"]
    assert event["subject"] == "Standup (OfficeFlow)"
    assert event["start"] == graph_dt(start)
    eid = event["id"]
    moved = {"start": graph_dt(future(12)), "end": graph_dt(future(13))}
    response = admin.patch(f"{url}/{eid}", moved, headers={"If-Match": f'"{event["changeKey"]}"'})
    assert response.status_code == 200, response.text
    assert response.json()["changeKey"] != event["changeKey"]
    assert admin.post(f"resources/{rid}/calendar/pull").status_code == 200
    revised = admin.get(f"bookings/{booking['id']}").json()
    assert revised["external_event_id"] == eid and revised["status"] == "CONFIRMED"
    assert revised["starts_at"].startswith(moved["start"]["dateTime"][:16])
    assert admin.delete(f"{url}/{eid}").status_code == 204
    assert admin.post(f"resources/{rid}/calendar/pull").status_code == 200
    assert admin.get(f"bookings/{booking['id']}").json()["status"] == "CANCELLED"
    assert admin.get(url).json()["value"] == []


def test_outlook_mock_create_replay_external_busy_and_recovery(admin):
    cid, rid = _setup(admin)
    url = route(cid)
    start, end = future(10), future(11)
    payload = sample(start, end)
    first = admin.post(url, payload)
    assert first.status_code == 201, first.text
    second = admin.post(url, payload)
    assert second.status_code == 201 and second.headers["Idempotent-Replayed"] == "true"
    assert second.json()["id"] == first.json()["id"]
    assert len(admin.get(url).json()["value"]) == 1
    assert admin.post(f"resources/{rid}/calendar/pull").status_code == 200
    assert _book(admin, rid, start, end).status_code == 409
    assert (
        admin.post(
            f"calendar-connections/{cid}/mock/outage", {"calendar_id": CAL, "until": iso(future(1))}
        ).status_code
        == 204
    )
    assert admin.get(url).status_code == 503
    assert (
        admin.post(
            f"calendar-connections/{cid}/mock/outage", {"calendar_id": CAL, "until": None}
        ).status_code
        == 204
    )
    assert admin.get(url).status_code == 200
    eid = first.json()["id"]
    assert admin.delete(f"{url}/{eid}").status_code == 204
    assert admin.delete(f"{url}/{eid}").status_code == 204


def test_outlook_mock_validates_times_and_admin_scope(admin, app):
    cid, _ = _setup(admin)
    url = route(cid)
    u = add_member(admin)
    assert u.get(url).status_code == 403
    other = signup_login(app)
    create_org(other)
    assert other.get(url).status_code == 404
    start, end = future(10), future(11)
    assert admin.post(url, sample(end, start)).status_code == 422
    payload = sample(start, end)
    payload["start"]["timeZone"] = "Pacific Standard Time"
    assert admin.post(url, payload).status_code == 422
    assert admin.post(f"calendar-connections/{cid}/revoke").status_code == 200
    assert admin.get(url).status_code == 409
