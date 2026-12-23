"""What the calendar integration refuses, and how each failure of Google is told apart:
an administrator must act on some, the others are tried again."""

import uuid
from datetime import UTC

import httpx
import pytest

from app.modules.booking import providers
from tests.conftest import add_member, drain, future, iso
from tests.test_calendar_sync import CAL, _book, _put_external, _setup, sa_key  # noqa: F401

NOBODY = str(uuid.uuid4())


def code(r, status):
    assert r.status_code == status, r.text
    return r.json()["error"]["code"]


def google(creds, answer, token=None):
    """The adapter with `answer(request)` in place of the calendar API."""

    def handle(req: httpx.Request) -> httpx.Response:
        if req.url.host == "oauth2.googleapis.com":
            return token(req) if token else httpx.Response(200, json={"access_token": "at"})
        return answer(req)

    checked = providers.validate_google_credentials(creds)
    return providers.GoogleCalendarProvider(checked, transport=httpx.MockTransport(handle))


def status(n, **body):
    return lambda _req: httpx.Response(n, json=body)


def unreachable(_req):
    raise httpx.ConnectError("no route")


@pytest.mark.parametrize(
    ("answer", "needs_an_administrator"),
    [
        (status(401), True),
        (status(403, error="forbidden"), True),
        (status(404), True),  # not shared with the service account
        (status(403, reason="userRateLimitExceeded"), False),
        (status(429), False),
        (status(503), False),
        (status(302), False),
        (unreachable, False),
    ],
)
def test_calendar_failures_are_told_apart(sa_key, answer, needs_an_administrator):  # noqa: F811
    with pytest.raises(providers.ProviderError) as failure:
        google(sa_key[1], answer).test(CAL)
    assert isinstance(failure.value, providers.AuthError) is needs_an_administrator


@pytest.mark.parametrize(
    ("token", "needs_an_administrator"),
    [(status(400), True), (status(500), False), (unreachable, False)],
)
def test_token_failures_are_told_apart(sa_key, token, needs_an_administrator):  # noqa: F811
    with pytest.raises(providers.ProviderError) as failure:
        google(sa_key[1], status(200), token).test()
    assert isinstance(failure.value, providers.AuthError) is needs_an_administrator


def test_an_unexpected_answer_is_never_taken_for_success(sa_key):  # noqa: F811
    s, e = future(10), future(11)
    odd = google(sa_key[1], status(400))
    for call in (
        lambda: odd.upsert(CAL, "of1", s, e, "x"),
        lambda: odd.delete(CAL, "of1"),
        lambda: odd.changes(CAL, None),
        lambda: google(  # the period is free, but the write is refused
            sa_key[1], lambda r: httpx.Response(200 if r.method == "GET" else 400, json={})
        ).upsert(CAL, "of1", s, e, "x"),
    ):
        with pytest.raises(providers.ProviderError):
            call()


def test_changes_follow_every_page_and_the_calendars_time_zone(sa_key):  # noqa: F811
    asked = []

    def pages(req):
        asked.append(dict(req.url.params))
        if "pageToken" not in req.url.params:
            day = {
                "id": "day",
                "start": {"date": "2027-01-10"},
                "end": {"date": "2027-01-11"},
                "etag": "1",
            }
            return httpx.Response(
                200, json={"items": [day], "timeZone": "Europe/Kyiv", "nextPageToken": "p2"}
            )
        items = [
            {"id": "gone", "status": "cancelled"},
            {
                "id": "free",
                "transparency": "transparent",
                "start": {"dateTime": "2027-01-10T09:00:00Z"},
                "end": {"dateTime": "2027-01-10T10:00:00Z"},
            },
        ]
        return httpx.Response(
            200, json={"items": items, "timeZone": "Nowhere/Land", "nextSyncToken": "t"}
        )

    g = google(sa_key[1], pages)
    events, token = g.changes(CAL, "old")
    assert token == "t" and [e.id for e in events] == ["day", "gone", "free"]
    assert [p.get("pageToken") for p in asked] == [None, "p2"]
    assert all(p["syncToken"] == "old" for p in asked)
    day, gone, free = events
    assert day.starts_at.astimezone(UTC).hour == 22  # midnight in Kyiv
    assert gone.cancelled and free.cancelled and not day.cancelled


def test_a_delegated_key_signs_for_its_subject(sa_key):  # noqa: F811
    import base64
    import json

    creds = {k: v for k, v in sa_key[1].items() if k != "private_key_id"}
    signed = providers.service_account_assertion({**creds, "subject": "boss@example.com"}, now=1000)
    head, claims, _ = (p + "=" * (-len(p) % 4) for p in signed.split("."))
    assert "kid" not in json.loads(base64.urlsafe_b64decode(head))
    body = json.loads(base64.urlsafe_b64decode(claims))
    assert body["sub"] == "boss@example.com" and body["exp"] - body["iat"] == 3600


def test_an_unreadable_key_is_refused(sa_key):  # noqa: F811
    with pytest.raises(ValueError, match="PEM"):
        providers.validate_google_credentials({**sa_key[1], "private_key": "not a key"})


def test_connections_refuse_wrong_credentials_and_double_names(admin):
    url = "calendar-connections"
    assert code(admin.post(url, {"name": "G", "provider": "GOOGLE"}), 422) == "credentials_required"
    mock = {"name": "M", "provider": "MOCK"}
    r = admin.post(url, {**mock, "credentials": {"type": "service_account"}})
    assert code(r, 422) == "invalid_credentials"
    made = admin.post(url, mock)
    assert made.status_code == 201
    assert code(admin.post(url, mock), 409) == "calendar_connection_exists"
    assert [c["name"] for c in admin.get(url).json()] == ["M"]
    assert admin.get(f"{url}/{NOBODY}").status_code == 404
    emp = add_member(admin)
    assert emp.get(url).status_code == 403
    assert emp.get("calendar-sync-issues").status_code == 403


def test_a_failed_check_is_shown_and_clears_after_recovery(admin):
    cid, _ = _setup(admin)
    url = f"calendar-connections/{cid}"
    body = {"calendar_id": CAL}
    down = admin.post(f"{url}/mock/outage", {**body, "until": iso(future(10))})
    assert down.status_code < 300, down.text
    shown = admin.post(f"{url}/test", body).json()
    assert shown["status"] == "ERROR" and "outage" in shown["last_error"]
    assert admin.post(f"{url}/mock/outage", {**body, "until": None}).status_code < 300
    shown = admin.post(f"{url}/test", body).json()
    assert shown["status"] == "ACTIVE" and shown["last_error"] is None


def test_a_revoked_connection_cannot_be_checked_or_mapped(admin):
    cid, _ = _setup(admin)
    other = admin.post("resources", {"resource_type": "ROOM", "name": "B"}).json()["id"]
    url = f"calendar-connections/{cid}"
    for _ in range(2):  # revoking twice changes nothing
        assert admin.post(f"{url}/revoke").json()["status"] == "REVOKED"
    assert code(admin.post(f"{url}/test", {}), 409) == "connection_revoked"
    mapping = {"mode": "EXTERNAL", "connection_id": cid, "external_calendar_id": "b@x"}
    assert code(admin.put(f"resources/{other}/calendar", mapping), 409) == "connection_revoked"


def test_mapping_waits_for_bookings_and_pulls_need_a_mapping(admin):
    cid, mapped = _setup(admin)
    room = admin.post("resources", {"resource_type": "ROOM", "name": "B"}).json()["id"]
    assert code(admin.post(f"resources/{room}/calendar/pull"), 409) == "not_external"
    assert _book(admin, room, future(10), future(11)).status_code == 201
    mapping = {"mode": "EXTERNAL", "connection_id": cid, "external_calendar_id": "b@x"}
    r = admin.put(f"resources/{room}/calendar", mapping)
    assert code(r, 409) == "resource_has_upcoming_bookings"
    # Not confirmed by the calendar yet: the mapping has to stay.
    assert _book(admin, mapped, future(10), future(11)).status_code in (201, 202)
    r = admin.put(f"resources/{mapped}/calendar", {"mode": "INTERNAL"})
    assert code(r, 409) == "resource_has_pending_sync"


def test_unlinking_frees_the_time_taken_by_the_calendar(admin):
    cid, rid = _setup(admin)
    s, e = future(10), future(11)
    _put_external(admin, cid, "board", s, e)
    assert admin.post(f"resources/{rid}/calendar/pull").status_code == 200
    assert _book(admin, rid, s, e).status_code == 409
    r = admin.put(f"resources/{rid}/calendar", {"mode": "INTERNAL"})
    assert r.status_code == 200 and r.json()["calendar_mode"] == "INTERNAL", r.text
    assert _book(admin, rid, s, e).status_code == 201


def test_sync_issues_are_resolved_once(admin):
    cid, rid = _setup(admin)
    b = _book(admin, rid, future(10), future(11)).json()
    drain()
    _put_external(admin, cid, "meet1", future(12), future(13))
    admin.post(f"resources/{rid}/calendar/pull")
    _put_external(admin, cid, "meet1", future(10), future(11))  # moved onto a local booking
    admin.post(f"resources/{rid}/calendar/pull")
    issues = admin.get("calendar-sync-issues", params={"status": "OPEN"}).json()["items"]
    assert issues, b
    url = f"calendar-sync-issues/{issues[0]['id']}/resolve"
    first = admin.post(url).json()
    assert first["status"] == "RESOLVED"
    assert admin.post(url).json()["resolved_at"] == first["resolved_at"]
    assert admin.post(f"calendar-sync-issues/{NOBODY}/resolve").status_code == 404
    left = admin.get("calendar-sync-issues", params={"status": "OPEN"}).json()["items"]
    assert issues[0]["id"] not in [i["id"] for i in left]


def test_busy_event_on_later_page_prevents_write(sa_key):  # noqa: F811
    start, end = future(10), future(11)
    calls = []

    def reply(req):
        calls.append((req.method, dict(req.url.params)))
        assert req.method == "GET"  # A later-page conflict must not create an event.
        if "pageToken" not in req.url.params:
            return httpx.Response(
                200,
                json={
                    "items": [{"id": "free", "transparency": "transparent"}],
                    "nextPageToken": "next",
                },
            )
        return httpx.Response(
            200, json={"items": [{"id": "already-booked", "status": "confirmed"}]}
        )

    with pytest.raises(providers.SlotTaken):
        google(sa_key[1], reply).upsert(CAL, "of1", start, end, "OfficeFlow demo")
    assert [params.get("pageToken") for _, params in calls] == [None, "next"]
    assert all(
        p["timeMin"] == start.isoformat() and p["timeMax"] == end.isoformat() for _, p in calls
    )


def test_calendar_page_chain_ends_before_writing(sa_key):  # noqa: F811
    start, end = future(10), future(11)
    calls = []

    def reply(req):
        calls.append(req.method)
        if req.method == "GET":
            body = {} if "pageToken" in req.url.params else {"nextPageToken": "next"}
            return httpx.Response(200, json=body)
        return httpx.Response(
            201,
            json={
                "id": "of1",
                "start": {"dateTime": start.isoformat()},
                "end": {"dateTime": end.isoformat()},
                "etag": "demo",
            },
        )

    created = google(sa_key[1], reply).upsert(CAL, "of1", start, end, "OfficeFlow demo")
    assert created.id == "of1" and calls == ["GET", "GET", "POST"]


def test_repeated_page_token_does_not_report_a_free_slot(sa_key):  # noqa: F811
    with pytest.raises(providers.ProviderError, match="continuation"):
        google(sa_key[1], status(200, nextPageToken="repeated")).upsert(
            CAL, "of1", future(10), future(11), "OfficeFlow demo"
        )


def test_provider_error_does_not_expose_upstream_body(sa_key):  # noqa: F811
    with pytest.raises(providers.AuthError) as err:
        google(sa_key[1], status(403, error="private-room@example.invalid")).test(CAL)
    assert "403" in str(err.value)
    assert "private-room" not in str(err.value)


def test_calendar_status_separates_configured_from_checked(admin):
    created = admin.post("calendar-connections", {"name": "Mock status", "provider": "MOCK"})
    assert created.status_code == 201
    cid = created.json()["id"]
    assert created.json()["provider_mode"] == "MOCK"
    assert created.json()["check_status"] == "NOT_CHECKED"
    assert created.json()["last_checked_at"] is None
    verified = admin.post(f"calendar-connections/{cid}/test", {"calendar_id": "demo"}).json()
    assert verified["check_status"] == "SUCCEEDED" and verified["last_checked_at"]
    assert verified["provider_mode"] == "MOCK"
    revoked = admin.post(f"calendar-connections/{cid}/revoke").json()
    assert revoked["provider_mode"] == "DISCONNECTED" and revoked["check_status"] == "REVOKED"
