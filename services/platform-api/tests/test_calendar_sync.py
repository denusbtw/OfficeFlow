"""External calendar mode and synchronization (ADR-0014), against the mock
provider (DB-backed) and the Google adapter over httpx.MockTransport."""

import base64
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from tests.conftest import add_member, drain, future, iso, template_id

CAL = "room-a@resource.example.com"


def _sf():
    from app.core import db as dbmod

    dbmod.get_engine()
    return dbmod._SessionLocal


def _setup(admin, name="Room A"):
    conn = admin.post("calendar-connections", {"name": "Mock", "provider": "MOCK"})
    assert conn.status_code == 201, conn.text
    rid = admin.post("resources", {"resource_type": "ROOM", "name": name}).json()["id"]
    r = admin.put(f"resources/{rid}/calendar", {"mode": "EXTERNAL",
                                                "connection_id": conn.json()["id"],
                                                "external_calendar_id": CAL})
    assert r.status_code == 200 and r.json()["calendar_mode"] == "EXTERNAL", r.text
    return conn.json()["id"], rid


def _book(api, rid, start, end, **extra):
    return api.post("bookings", {"resource_id": rid, "starts_at": iso(start),
                                 "ends_at": iso(end), "purpose": "Standup", **extra})


def _mock_events(admin, cid):
    return {e["event_id"]: e for e in admin.get(f"calendar-connections/{cid}/mock/events",
                                                params={"calendar_id": CAL}).json()}


def _put_external(admin, cid, event_id, start, end, **kw):
    r = admin.put(f"calendar-connections/{cid}/mock/events",
                  {"calendar_id": CAL, "event_id": event_id, "starts_at": iso(start),
                   "ends_at": iso(end), "summary": "Board meeting", **kw})
    assert r.status_code == 200, r.text
    return r.json()


def _pull(admin, rid):
    r = admin.post(f"resources/{rid}/calendar/pull")
    assert r.status_code == 200, r.text
    return r.json()


def _issues(admin, kind=None):
    items = admin.get("calendar-sync-issues", params={"status": "OPEN"}).json()["items"]
    return [i for i in items if kind is None or i["kind"] == kind]


def _dispatch_until_settled(rounds=10):
    from app.core.outbox import dispatch_once

    t = datetime.now(UTC)
    for i in range(rounds):
        dispatch_once(_sf(), now=t + timedelta(hours=2 * (i + 1)))


# ------------------------------------------------------------------ push


def test_local_insert_is_not_a_confirmation(admin):
    cid, rid = _setup(admin)
    r = _book(admin, rid, future(10), future(11))
    assert r.status_code == 201
    b = r.json()
    assert b["status"] == "PENDING_EXTERNAL" and b["external_sync"] == "PENDING"
    # The pending booking holds the slot locally already.
    assert _book(admin, rid, future(10, 30), future(11, 30)).status_code == 409
    drain()
    b = admin.get(f"bookings/{b['id']}").json()
    assert b["status"] == "CONFIRMED" and b["external_sync"] == "SYNCED"
    assert b["external_event_id"] == "of" + b["id"].replace("-", "")
    ev = _mock_events(admin, cid)[b["external_event_id"]]
    assert ev["status"] == "confirmed" and ev["summary"].startswith("Standup")
    titles = [n["title"] for n in admin.get("notifications").json()["items"]]
    assert "Booking confirmed by calendar: Standup" in titles


def test_calendar_declines_overlap_and_slot_is_released(admin):
    cid, rid = _setup(admin)
    # Someone booked the room directly in the corporate calendar; not pulled yet.
    _put_external(admin, cid, "board1", future(10), future(12))
    b = _book(admin, rid, future(11), future(12)).json()
    drain()
    b = admin.get(f"bookings/{b['id']}").json()
    assert b["status"] == "REJECTED" and "declined" in b["sync_error"]
    assert [i["booking_id"] for i in _issues(admin, "EXTERNAL_REJECTED")] == [b["id"]]
    titles = [n["title"] for n in admin.get("notifications").json()["items"]]
    assert "Booking declined by calendar: Standup" in titles
    # REJECTED no longer holds the local slot.
    assert _book(admin, rid, future(12), future(13)).status_code == 201


def test_provider_outage_ends_in_sync_error_then_retry(admin):
    cid, rid = _setup(admin)
    admin.post(f"calendar-connections/{cid}/mock/outage",
               {"calendar_id": CAL, "until": iso(datetime.now(UTC) + timedelta(days=30))})
    b = _book(admin, rid, future(10), future(11)).json()
    stats = drain()
    assert stats["retried"] == 1
    assert admin.get(f"bookings/{b['id']}").json()["status"] == "PENDING_EXTERNAL"
    _dispatch_until_settled()
    b = admin.get(f"bookings/{b['id']}").json()
    assert b["status"] == "SYNC_ERROR" and b["external_sync"] == "FAILED"
    assert "outage" in b["sync_error"]
    assert len(_issues(admin, "PUSH_FAILED")) == 1
    # SYNC_ERROR still holds the slot: the provider may have the event.
    assert _book(admin, rid, future(10), future(11)).status_code == 409
    listed = admin.get("bookings", params={"sync_failed": "true"}).json()
    assert [x["id"] for x in listed["items"]] == [b["id"]]
    # Provider back; the owner retries.
    admin.post(f"calendar-connections/{cid}/mock/outage", {"calendar_id": CAL, "until": None})
    r = admin.post(f"bookings/{b['id']}/retry-sync")
    assert r.status_code == 200 and r.json()["status"] == "PENDING_EXTERNAL"
    drain()
    assert admin.get(f"bookings/{b['id']}").json()["status"] == "CONFIRMED"
    assert admin.post(f"bookings/{b['id']}/retry-sync").status_code == 409


def test_revoked_connection_never_fabricates_confirmation(admin):
    cid, rid = _setup(admin)
    b = _book(admin, rid, future(10), future(11)).json()
    r = admin.post(f"calendar-connections/{cid}/revoke")
    assert r.status_code == 200 and r.json()["status"] == "REVOKED"
    assert r.json()["has_credentials"] is False
    stats = drain()
    assert stats["retried"] == 0  # permanent: no pointless retries
    b = admin.get(f"bookings/{b['id']}").json()
    assert b["status"] == "SYNC_ERROR"
    r = _book(admin, rid, future(12), future(13))
    assert r.status_code == 409 and r.json()["error"]["code"] == "calendar_unavailable"


def test_cancel_and_reschedule_propagate_and_duplicates_are_harmless(admin):
    cid, rid = _setup(admin)
    b = _book(admin, rid, future(10), future(11)).json()
    drain()
    r = admin.post(f"bookings/{b['id']}/reschedule",
                   {"starts_at": iso(future(14)), "ends_at": iso(future(15))})
    assert r.status_code == 200 and r.json()["status"] == "PENDING_EXTERNAL"
    drain()
    eid = "of" + b["id"].replace("-", "")
    ev = _mock_events(admin, cid)[eid]
    assert ev["starts_at"].startswith(future(14).strftime("%Y-%m-%dT%H"))
    assert admin.get(f"bookings/{b['id']}").json()["status"] == "CONFIRMED"
    assert admin.post(f"bookings/{b['id']}/cancel").json()["external_sync"] == "PENDING"
    # A duplicated sync message must not resurrect or double-delete anything.
    from app.core import outbox

    with _sf()() as db:
        org = db.execute(__import__("sqlalchemy").text(
            "select organization_id from booking.bookings where id = :i"), {"i": b["id"]}
        ).scalar()
        outbox.emit(db, organization_id=org, event_type="booking.calendar_sync",
                    payload={"booking_id": b["id"]})
        db.commit()
    drain()
    ev = _mock_events(admin, cid)[eid]
    assert ev["status"] == "cancelled" and ev["etag"] == 3  # create, move, cancel
    b = admin.get(f"bookings/{b['id']}").json()
    assert b["status"] == "CANCELLED" and b["external_sync"] == "SYNCED"


def test_event_cancellation_removes_external_event(admin):
    cid, rid = _setup(admin)
    party = admin.post("events", {"title": "Party", "template_id": template_id(admin, "training"),
                                  "starts_at": iso(future(48))}).json()
    b = _book(admin, rid, future(48), future(49), event_id=party["id"]).json()
    drain()
    assert admin.post(f"events/{party['id']}/cancel", {"reason": "postponed"}).status_code == 200
    drain()
    eid = "of" + b["id"].replace("-", "")
    assert _mock_events(admin, cid)[eid]["status"] == "cancelled"


# ------------------------------------------------------------------ pull


def test_pull_imports_moves_cancels_and_skips_echoes(admin):
    cid, rid = _setup(admin)
    mine = _book(admin, rid, future(10), future(11)).json()
    drain()
    assert _pull(admin, rid) == {"unchanged": 1}  # our own write echoed back
    _put_external(admin, cid, "board1", future(14), future(16))
    assert _pull(admin, rid) == {"imported": 1}
    assert _pull(admin, rid) == {}  # nothing new since the token
    ext = admin.get("bookings", params={"resource_id": rid, "status": "CONFIRMED"}).json()
    imported = next(b for b in ext["items"] if b["kind"] == "EXTERNAL")
    assert imported["external_event_id"] == "board1"
    assert _book(admin, rid, future(15), future(16)).status_code == 409  # busy externally
    r = admin.post(f"bookings/{imported['id']}/cancel")
    assert r.status_code == 409 and r.json()["error"]["code"] == "external_owned"
    # Someone moves our booking in the calendar: the calendar is authoritative.
    eid = mine["id"].replace("-", "")
    _put_external(admin, cid, "of" + eid, future(11), future(12), summary="Standup moved")
    assert _pull(admin, rid) == {"updated": 1}
    b = admin.get(f"bookings/{mine['id']}").json()
    assert b["starts_at"].startswith(future(11).strftime("%Y-%m-%dT%H"))
    drain()
    titles = [n["title"] for n in admin.get("notifications").json()["items"]]
    assert "Booking changed in calendar: Standup" in titles
    # And cancels the imported meeting there.
    _put_external(admin, cid, "board1", future(14), future(16), cancelled=True)
    assert _pull(admin, rid) == {"cancelled": 1}
    assert admin.get(f"bookings/{imported['id']}").json()["status"] == "CANCELLED"


def test_external_move_onto_local_booking_is_a_conflict(admin):
    cid, rid = _setup(admin)
    a = _book(admin, rid, future(10), future(11)).json()
    b = _book(admin, rid, future(12), future(13)).json()
    drain()
    _pull(admin, rid)
    _put_external(admin, cid, "of" + a["id"].replace("-", ""), future(12), future(13))
    assert _pull(admin, rid) == {"conflict": 1}
    assert admin.get(f"bookings/{a['id']}").json()["starts_at"].startswith(
        future(10).strftime("%Y-%m-%dT%H"))  # local state kept, admin decides
    issue = _issues(admin, "CONFLICT")[0]
    assert issue["booking_id"] == a["id"]
    r = admin.post(f"calendar-sync-issues/{issue['id']}/resolve")
    assert r.status_code == 200 and r.json()["status"] == "RESOLVED"
    assert b["id"]


def test_expired_sync_token_triggers_full_resync(admin):
    cid, rid = _setup(admin)
    a = _book(admin, rid, future(10), future(11)).json()
    drain()
    _pull(admin, rid)
    # While the token is stale, the event is deleted directly in the calendar.
    _put_external(admin, cid, "of" + a["id"].replace("-", ""), future(10), future(11),
                  cancelled=True)
    _put_external(admin, cid, "lunch1", future(20), future(21))
    admin.post(f"calendar-connections/{cid}/mock/expire-sync-tokens", {"calendar_id": CAL})
    stats = _pull(admin, rid)
    assert stats == {"imported": 1, "cancelled": 1}
    assert admin.get(f"bookings/{a['id']}").json()["status"] == "CANCELLED"
    assert len(_issues(admin, "TOKEN_EXPIRED")) == 1


def test_pull_job_runs_for_external_resources(admin):
    from app.core.scheduler import run_due

    cid, rid = _setup(admin)
    _put_external(admin, cid, "board1", future(14), future(16))
    r = run_due(_sf(), now=datetime.now(UTC) + timedelta(minutes=5), only={"calendar.pull"})
    assert r["calendar.pull"]["imported"] == 1


def test_permissions_and_mapping_rules(admin):
    om = add_member(admin, roles=[{"role": "office_manager"}])
    assert om.post("calendar-connections", {"name": "X", "provider": "MOCK"}).status_code == 403
    cid, rid = _setup(admin)
    assert om.get("calendar-sync-issues").status_code == 200  # managers review issues
    emp = add_member(admin)
    assert emp.get("calendar-sync-issues").status_code == 403
    _book(admin, rid, future(10), future(11))
    r = admin.put(f"resources/{rid}/calendar", {"mode": "INTERNAL"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "resource_has_pending_sync"
    drain()
    assert admin.put(f"resources/{rid}/calendar", {"mode": "INTERNAL"}).status_code == 200
    room2 = admin.post("resources", {"resource_type": "ROOM", "name": "B"}).json()["id"]
    _book(admin, room2, future(10), future(11))
    r = admin.put(f"resources/{room2}/calendar", {"mode": "EXTERNAL", "connection_id": cid,
                                                  "external_calendar_id": "b@x"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "resource_has_upcoming_bookings"
    assert admin.put(f"resources/{room2}/calendar", {"mode": "EXTERNAL"}).status_code == 422


# ------------------------------------------------------------------ ICS


def test_ics_export(admin):
    rid = admin.post("resources", {"resource_type": "ROOM", "name": "Room, A; 1",
                                   "location": "Floor 2"}).json()["id"]
    long = "Retro " + "x" * 120
    b = _book(admin, rid, future(10), future(11), purpose=long).json()
    r = admin.get(f"bookings/{b['id']}/ics")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/calendar")
    text = r.text
    assert text.startswith("BEGIN:VCALENDAR\r\n") and text.endswith("END:VCALENDAR\r\n")
    assert f"UID:{b['id']}@officeflow" in text and "STATUS:CONFIRMED" in text
    assert "X-WR-CALNAME:Room\\, A\\; 1" in text
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))
    unfolded = text.replace("\r\n ", "")
    assert f"SUMMARY:{long}" in unfolded
    feed = admin.get(f"resources/{rid}/ics", params={"from": iso(future(0)),
                                                     "to": iso(future(100))})
    assert feed.text.count("BEGIN:VEVENT") == 1


# ------------------------------------------------------------------ google


@pytest.fixture
def sa_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    return key, {"type": "service_account", "client_email": "of@proj.iam.gserviceaccount.com",
                 "private_key": pem, "private_key_id": "k1",
                 "token_uri": "https://oauth2.googleapis.com/token"}


def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class FakeGoogle:
    def __init__(self, key):
        self.key = key
        self.events: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.gone = False
        self.token_status = 200
        self.rate_limited = False

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.calls.append((req.method, req.url.path))
        if req.url.host == "oauth2.googleapis.com":
            form = dict(x.split("=", 1) for x in req.content.decode().split("&"))
            head, claims, sig = form["assertion"].split(".")
            self.key.public_key().verify(_b64d(sig), f"{head}.{claims}".encode(),
                                         padding.PKCS1v15(), hashes.SHA256())
            assert json.loads(_b64d(claims))["aud"] == "https://oauth2.googleapis.com/token"
            return httpx.Response(self.token_status, json={"access_token": "at",
                                                           "expires_in": 3600})
        assert req.headers["authorization"] == "Bearer at"
        path = req.url.path.split("/events")
        if self.rate_limited:
            return httpx.Response(403, json={"error": {"errors": [
                {"reason": "rateLimitExceeded"}]}})
        if req.method == "GET" and req.url.path.endswith("/events"):
            if self.gone and "syncToken" in req.url.params:
                return httpx.Response(410, json={})
            return httpx.Response(200, json={"items": list(self.events.values()),
                                             "nextSyncToken": "tok2"})
        if req.method == "POST":
            body = json.loads(req.content)
            if body["id"] in self.events:
                return httpx.Response(409, json={})
            self.events[body["id"]] = {**body, "etag": '"1"'}
            return httpx.Response(200, json=self.events[body["id"]])
        if req.method == "PUT":
            body = json.loads(req.content)
            self.events[body["id"]] = {**body, "etag": '"2"'}
            return httpx.Response(200, json=self.events[body["id"]])
        if req.method == "DELETE":
            eid = path[1].strip("/")
            return httpx.Response(204 if self.events.pop(eid, None) else 404)
        return httpx.Response(500)


def test_google_adapter_over_mock_transport(sa_key):
    from app.modules.booking import providers

    key, creds = sa_key
    fake = FakeGoogle(key)
    g = providers.GoogleCalendarProvider(providers.validate_google_credentials(creds),
                                         transport=httpx.MockTransport(fake))
    s, e = future(10), future(11)
    ev = g.upsert(CAL, "ofabc12", s, e, "Standup")
    assert ev.id == "ofabc12" and ev.etag == '"1"'
    assert ("POST", "/calendar/v3/calendars/room-a@resource.example.com/events") in fake.calls
    # A retried create after a lost response updates instead of duplicating.
    fake.events.clear()
    fake.events["ofabc12"] = {"id": "ofabc12", "start": {"dateTime": s.isoformat()},
                              "end": {"dateTime": e.isoformat()}, "etag": '"1"'}
    fake.calls.clear()
    assert g.upsert(CAL, "ofabc12", s, e, "Standup").etag == '"2"'
    assert [m for m, _ in fake.calls] == ["GET", "POST", "PUT"]
    fake.events["other"] = {"id": "other", "start": {"dateTime": s.isoformat()},
                            "end": {"dateTime": e.isoformat()}}
    with pytest.raises(providers.SlotTaken):
        g.upsert(CAL, "ofdef34", s, e, "Clash")
    items, token = g.changes(CAL, None)
    assert token == "tok2" and {i.id for i in items} == {"ofabc12", "other"}
    fake.gone = True
    with pytest.raises(providers.SyncTokenExpired):
        g.changes(CAL, "tok1")
    g.delete(CAL, "ofabc12")
    g.delete(CAL, "ofabc12")  # 404: already gone is success
    fake.rate_limited = True
    with pytest.raises(providers.ProviderError) as exc:
        g.changes(CAL, None)
    assert not isinstance(exc.value, providers.AuthError)
    fake.rate_limited = False
    fake.token_status = 401
    g._token = None
    with pytest.raises(providers.AuthError):
        g.test()


def test_google_credentials_validated_encrypted_and_never_returned(admin, sa_key):
    _, creds = sa_key
    bad = {**creds, "token_uri": "https://evil.example.com/token"}
    r = admin.post("calendar-connections", {"name": "G", "provider": "GOOGLE",
                                            "credentials": bad})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_credentials"
    r = admin.post("calendar-connections", {"name": "G", "provider": "GOOGLE",
                                            "credentials": {"password": "hunter2"}})
    assert r.status_code == 422
    r = admin.post("calendar-connections", {"name": "G", "provider": "GOOGLE",
                                            "credentials": creds})
    assert r.status_code == 201, r.text
    assert r.json()["has_credentials"] is True and "credentials" not in r.json()
    assert "PRIVATE KEY" not in admin.get(f"calendar-connections/{r.json()['id']}").text
    with _sf()() as db:
        stored = db.execute(__import__("sqlalchemy").text(
            "select credentials from booking.calendar_connections")).scalar()
    assert stored.startswith("enc:v1:") and "PRIVATE" not in stored
