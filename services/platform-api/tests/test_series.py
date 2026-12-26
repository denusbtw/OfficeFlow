"""Recurring series, attendance and agenda sessions (ADR-0013)."""

import uuid
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import update

from app.core import db as dbmod
from app.core.scheduler import run_due
from app.modules.events.models import Event
from tests.conftest import add_member, drain, iso, template_id

KYIV = ZoneInfo("Europe/Kyiv")
_SOON = datetime.now(KYIV).date() + timedelta(days=10)
MONDAY = _SOON + timedelta(days=-_SOON.weekday() % 7)
START = f"{MONDAY}T09:00:00"


def day(n):
    """The local date `n` days after the first occurrence."""
    return str(MONDAY + timedelta(days=n))


def at(clock):
    """A local time on the first day, in UTC."""
    local = datetime.combine(MONDAY, time.fromisoformat(clock), KYIV)
    return local.astimezone(UTC).strftime("%Y-%m-%dT%H:%M")


def _sf():
    dbmod.get_engine()
    return dbmod._SessionLocal


def _series(api, key="training", **rec):
    body = {
        "title": "Standup",
        "template_id": template_id(api, key),
        "start_local": START,
        "timezone": "Europe/Kyiv",
        "duration_minutes": 30,
        "visibility": "ORGANIZATION",
        "recurrence": {"freq": "WEEKLY", "by_weekday": [0, 2], "count": 6, **rec},
    }
    r = api.post("event-series", body)
    assert r.status_code == 201, r.text
    return r.json()


def _etag(api, path):
    return api.get(path).headers["ETag"]


def test_create_publish_and_invite(admin):
    emp = add_member(admin, name="Emp")
    s = _series(admin)
    occ = s["occurrences"]
    assert [o["occurrence_key"] for o in occ] == [day(n) for n in (0, 2, 7, 9, 14, 16)]
    assert occ[0]["starts_at"].startswith(at("09:00"))
    assert {o["status"] for o in occ} == {"DRAFT"}
    r = admin.post(f"event-series/{s['id']}/invitations", {"user_ids": [emp.user_id]})
    assert r.status_code == 200 and r.json()["invited"] == 6
    r = admin.post(f"event-series/{s['id']}/publish")
    assert r.status_code == 200 and {o["status"] for o in r.json()["occurrences"]} == {"SCHEDULED"}
    drain()
    titles = [n["title"] for n in emp.get("notifications").json()["items"]]
    assert titles.count("Event published: Standup") == 6
    ev = emp.get(f"events/{occ[0]['id']}").json()
    assert ev["series_id"] == s["id"] and ev["occurrence_key"] == day(0)


def test_series_edit_skips_exceptions_and_running_occurrences(admin):
    s = _series(admin)
    occ = s["occurrences"]
    # occurrence 1 edited individually -> exception
    e1 = f"events/{occ[1]['id']}"
    r = admin.patch(e1, {"title": "Special standup"}, headers={"If-Match": _etag(admin, e1)})
    assert r.status_code == 200 and r.json()["is_exception"] is True
    # occurrence 2 is running: never touched by series edits
    with _sf()() as db:
        db.execute(update(Event).where(Event.id == uuid.UUID(occ[2]["id"])).values(status="ACTIVE"))
        db.commit()
    path = f"event-series/{s['id']}"
    r = admin.patch(
        path,
        {"title": "Daily sync", "start_time": "10:30"},
        headers={"If-Match": _etag(admin, path)},
    )
    assert r.status_code == 200, r.text
    by_id = {e["id"]: admin.get(f"events/{e['id']}").json() for e in occ}
    assert by_id[occ[0]["id"]]["title"] == "Daily sync"
    assert by_id[occ[0]["id"]]["starts_at"].startswith(at("10:30"))
    assert by_id[occ[1]["id"]]["title"] == "Special standup"
    assert by_id[occ[2]["id"]]["title"] == "Standup"
    # stale version is rejected
    r = admin.patch(path, {"title": "x"}, headers={"If-Match": '"1"'})
    assert r.status_code == 412


def test_shorten_cancel_single_and_end(admin):
    s = _series(admin)
    occ = s["occurrences"]
    assert admin.post(f"events/{occ[0]['id']}/cancel", {"reason": "holiday"}).status_code == 200
    path = f"event-series/{s['id']}"
    r = admin.patch(path, {"count": 4}, headers={"If-Match": _etag(admin, path)})
    assert r.status_code == 200
    status = {
        o["occurrence_key"]: (o["status"], o["is_exception"]) for o in r.json()["occurrences"]
    }
    assert status[day(0)] == ("CANCELLED", True)
    assert status[day(14)][0] == "CANCELLED" and status[day(16)][0] == "CANCELLED"
    assert status[day(9)][0] == "DRAFT"
    r = admin.post(f"{path}/end")
    assert r.json()["status"] == "ENDED"
    assert {o["status"] for o in r.json()["occurrences"]} == {"CANCELLED"}


def test_open_series_materializes_to_horizon_and_job_extends(admin):
    s = _series(admin, count=None, by_weekday=[])
    n = len(s["occurrences"])
    assert 20 <= n <= 27  # weekly over ~180 days from now
    later = datetime.now(UTC) + timedelta(days=60)
    r = run_due(_sf(), now=later, only={"events.series_horizon"})
    assert r["events.series_horizon"]["occurrences_created"] > 0
    assert len(admin.get(f"event-series/{s['id']}").json()["occurrences"]) > n


def test_approval_required_series_cannot_bulk_publish(admin):
    s = _series(admin, key="corporate_party")
    r = admin.post(f"event-series/{s['id']}/publish")
    assert r.status_code == 409 and r.json()["error"]["code"] == "approval_required"


def test_series_is_private_to_its_managers(admin):
    s = _series(admin)
    emp = add_member(admin)
    assert emp.get(f"event-series/{s['id']}").status_code == 404
    assert emp.post(f"event-series/{s['id']}/end").status_code == 404


def test_rejects_past_start_and_bad_rule(admin):
    body = {
        "title": "x",
        "template_id": template_id(admin, "training"),
        "start_local": "2020-01-01T09:00:00",
        "recurrence": {"freq": "DAILY", "count": 2},
    }
    assert admin.post("event-series", body).status_code == 422
    body["start_local"] = START
    body["recurrence"] = {"freq": "DAILY", "count": 2, "until": f"{day(28)}T00:00:00Z"}
    assert admin.post("event-series", body).status_code == 422
    body["recurrence"] = {"freq": "DAILY", "by_weekday": [1]}
    assert admin.post("event-series", body).status_code == 422
    body["recurrence"] = {"freq": "DAILY", "count": 2}
    body["start_local"] = START + "+02:00"
    assert admin.post("event-series", body).status_code == 422


# ------------------------------------------------------------------ attendance


def _soon_event(admin, invitees=()):
    start = datetime.now(UTC) + timedelta(minutes=10)
    ev = admin.post(
        "events",
        {
            "title": "Workshop",
            "template_id": template_id(admin, "training"),
            "starts_at": iso(start),
            "ends_at": iso(start + timedelta(hours=1)),
            "visibility": "INVITE_ONLY",
        },
    ).json()
    if invitees:
        admin.post(f"events/{ev['id']}/invitations", {"user_ids": [u.user_id for u in invitees]})
    assert admin.post(f"events/{ev['id']}/publish").status_code == 200
    return ev["id"]


def test_check_in_and_attendance_report(admin):
    a, b, c, outsider = (add_member(admin, name=n) for n in ("A", "B", "C", "Out"))
    eid = _soon_event(admin, (a, b, c))
    for u in (a, b):
        assert u.post(f"events/{eid}/rsvp", {"status": "ACCEPTED"}).status_code == 200
    assert c.post(f"events/{eid}/rsvp", {"status": "DECLINED"}).status_code == 200
    r = a.post(f"events/{eid}/check-in")
    assert r.status_code == 200 and r.json() == {"status": "PRESENT"}
    assert a.post(f"events/{eid}/check-in").json() == {"status": "PRESENT"}  # idempotent
    assert c.post(f"events/{eid}/check-in").status_code == 403  # declined
    assert outsider.post(f"events/{eid}/check-in").status_code == 404  # invisible
    assert a.get(f"events/{eid}/attendance").status_code == 403  # organizer only
    # organizer records attendance only once the event runs
    r = admin.put(
        f"events/{eid}/attendance", {"entries": [{"user_id": c.user_id, "status": "EXCUSED"}]}
    )
    assert r.status_code == 409
    assert admin.post(f"events/{eid}/start").status_code == 200
    r = admin.put(
        f"events/{eid}/attendance", {"entries": [{"user_id": c.user_id, "status": "EXCUSED"}]}
    )
    assert r.status_code == 200
    assert admin.post(f"events/{eid}/complete").status_code == 200
    rep = admin.get(f"events/{eid}/attendance").json()
    s = rep["summary"]
    assert s["PRESENT"] == 1 and s["EXCUSED"] == 1 and s["no_show"] == 1  # b accepted, absent
    assert s["rsvp_accepted"] == 2 and s["rsvp_declined"] == 1


def test_check_in_window(admin):
    start = datetime.now(UTC) + timedelta(hours=3)
    ev = admin.post(
        "events",
        {"title": "Later", "template_id": template_id(admin, "training"), "starts_at": iso(start)},
    ).json()
    admin.post(f"events/{ev['id']}/publish")
    r = admin.post(f"events/{ev['id']}/check-in")
    assert r.status_code == 409 and r.json()["error"]["code"] == "check_in_closed"


# ------------------------------------------------------------------ agenda


def test_agenda_sessions(admin):
    emp = add_member(admin)
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(days=3)
    ev = admin.post(
        "events",
        {
            "title": "Conference",
            "template_id": template_id(admin, "training"),
            "starts_at": iso(start),
            "ends_at": iso(start + timedelta(hours=6)),
        },
    ).json()
    eid = ev["id"]
    body = {
        "title": "Keynote",
        "speaker": "CEO",
        "starts_at": iso(start),
        "ends_at": iso(start + timedelta(hours=1)),
    }
    r = admin.post(f"events/{eid}/sessions", body)
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    bad = {**body, "ends_at": iso(start + timedelta(hours=7))}
    r = admin.post(f"events/{eid}/sessions", bad)
    assert r.status_code == 422 and r.json()["error"]["code"] == "session_outside_event"
    assert emp.post(f"events/{eid}/sessions", body).status_code in (403, 404)
    admin.post(f"events/{eid}/publish")
    items = emp.get(f"events/{eid}/sessions").json()
    assert [i["title"] for i in items] == ["Keynote"]
    r = admin.put(f"events/{eid}/sessions/{sid}", {**body, "title": "Opening keynote"})
    assert r.status_code == 200 and r.json()["title"] == "Opening keynote"
    assert admin.request("DELETE", f"events/{eid}/sessions/{sid}").status_code == 204
    assert emp.get(f"events/{eid}/sessions").json() == []
