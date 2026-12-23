"""No external HTTP: actual connector + scripted Graph v1 transport and isolated SQL."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import pytest
from sqlalchemy import select

from app.modules.booking import outlook_graph as g
from app.modules.booking import providers
from app.modules.booking.models import Booking, Resource

TODAY = datetime(2026, 12, 23, 12, tzinfo=UTC)
CAL = "AQMkCAL=="
TARGET = g.GraphTarget(uuid.UUID(int=1), uuid.UUID(int=2), uuid.UUID(int=3), CAL, "synthetic-only")
CID = uuid.UUID(int=4)
LOCAL = providers.event_id_for(uuid.UUID(int=5))
BASE = f"https://graph.microsoft.com/v1.0/users/{TARGET.mailbox}"


def row(id="AQMk==", dt=TODAY, **kw):
    return {
        "id": id,
        "subject": "private title not copied into resource",
        "type": "singleInstance",
        "isCancelled": False,
        "isOrganizer": True,
        "showAs": "busy",
        "attendees": [],
        "@odata.etag": 'W/"old=="',
        "start": {"dateTime": dt.replace(tzinfo=None).isoformat(), "timeZone": "UTC"},
        "end": {
            "dateTime": (dt + timedelta(hours=1)).replace(tzinfo=None).isoformat(),
            "timeZone": "UTC",
        },
        **kw,
    }


def adapter(handler, known=(), now=lambda: TODAY, connection_id=CID, tracked=None):
    calls = []

    def handle(req):
        calls.append((req.method, str(req.url)))
        if req.url.host == "login.microsoftonline.com":
            assert req.method == "POST" and req.url.path == f"/{TARGET.tenant}/oauth2/v2.0/token"
            assert parse_qs(req.content.decode())["scope"] == [
                "https://graph.microsoft.com/.default"
            ]
            assert not req.headers.get("Authorization")
            return httpx.Response(
                200, json={"token_type": "Bearer", "access_token": "fixture", "expires_in": 3600}
            )
        assert (
            req.url.host == "graph.microsoft.com"
            and req.headers["Authorization"] == "Bearer fixture"
        )
        assert 'IdType="ImmutableId"' in req.headers["Prefer"]
        if str(req.url).split("?")[0] == BASE + "/calendar":
            return httpx.Response(200, json={"id": CAL})
        return handler(req)

    return g.OutlookCalendarProvider(
        TARGET,
        connection_id,
        tracked or (lambda *_: set(known)),
        transport=httpx.MockTransport(handle),
        now=now,
    ), calls


def test_push_retry_reschedule_and_cancellation():
    saved = {}
    writes = []

    def handle(req):
        url = str(req.url).split("?")[0]
        m = req.method
        if m == "GET" and url.endswith("/calendar/events"):
            assert "singleValueExtendedProperties/any" in req.url.params["$filter"]
            return httpx.Response(200, json={"value": [saved] if saved else []})
        if m == "GET" and url.endswith("/calendarView"):
            return httpx.Response(200, json={"value": [saved] if saved else []})
        if m == "POST":
            b = json.loads(req.content)
            assert b["subject"] == "OfficeFlow reservation" and not b.get("attendees")
            saved.update(row(), **b)
            writes.append(m)
            # Model a network outage AFTER Graph accepted the create.
            raise httpx.ReadTimeout("synthetic ambiguous create")
        if m == "PATCH":
            assert req.headers["If-Match"] == saved["@odata.etag"]
            saved.update(json.loads(req.content))
            saved["@odata.etag"] = 'W/"new=="'
            writes.append(m)
            return httpx.Response(200, json=saved)
        assert m == "DELETE" and req.headers["If-Match"] == saved["@odata.etag"]
        saved.clear()
        writes.append(m)
        return httpx.Response(204)

    p, _ = adapter(handle)
    end = TODAY + timedelta(hours=1)
    with pytest.raises(providers.ProviderError, match="connection failed"):
        p.upsert(CAL, LOCAL, TODAY, end, "sensitive purpose")
    created = p.upsert(CAL, LOCAL, TODAY, end, "sensitive purpose")
    assert created.id == "ms:AQMk==" and created.summary == "Busy"
    assert saved["transactionId"] == str(uuid.uuid5(CID, str(uuid.UUID(int=5))))
    moved = p.upsert(CAL, LOCAL, end, end + timedelta(hours=1), "sensitive")
    assert moved.starts_at == end and moved.etag == 'W/"new=="'
    p.delete(CAL, LOCAL)
    p.delete(CAL, LOCAL)
    assert writes == ["POST", "PATCH", "DELETE"]


def test_create_and_target_scope_and_redacted_token():
    seen = []

    def handle(r):
        if r.method == "GET":
            return httpx.Response(200, json={"value": []})
        b = json.loads(r.content)
        seen.append(b)
        return httpx.Response(201, json=row(**b))

    p, calls = adapter(handle)
    with pytest.raises(providers.AuthError):
        p.test("other")
    assert not calls
    out = p.upsert(CAL, LOCAL, TODAY, TODAY + timedelta(hours=1), "not shared")
    assert out.id == "ms:AQMk==" and len(seen) == 1
    assert TARGET.client_secret not in repr(TARGET)


@pytest.mark.parametrize(
    "bad",
    [
        "https://other.invalid/next?t=1",
        BASE.replace(str(TARGET.mailbox), str(CID)) + "/calendarView/delta?t=1",
        BASE + "/calendarView/delta?t=1#frag",
        BASE.replace("graph.microsoft.com", "u@graph.microsoft.com") + "/calendarView/delta?t=1",
    ],
)
def test_bad_continuation_refused_before_follow(bad):
    p, calls = adapter(lambda r: httpx.Response(200, json={"value": [], "@odata.nextLink": bad}))
    with pytest.raises(providers.ProviderError, match="scope|continuation"):
        p.changes(CAL, None)
    assert len(calls) == 3


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_redacted_provider_failures(status):
    p, _ = adapter(lambda r: httpx.Response(status, json={"error": "sensitive@example.com"}))
    with pytest.raises(
        providers.AuthError if status in (401, 403) else providers.ProviderError
    ) as e:
        p.changes(CAL, None)
    assert "sensitive" not in str(e.value)


def test_conflict_on_later_page_prevents_write():
    def handler(r):
        assert r.method == "GET"
        if r.url.path.endswith("/calendar/events"):
            return httpx.Response(200, json={"value": []})
        if "$skiptoken" in r.url.params:
            return httpx.Response(200, json={"value": [row()]})
        return httpx.Response(
            200, json={"value": [], "@odata.nextLink": BASE + "/calendarView?$skiptoken=t"}
        )

    p, _ = adapter(handler)
    with pytest.raises(providers.SlotTaken):
        p.upsert(CAL, LOCAL, TODAY, TODAY + timedelta(hours=1), "")


@pytest.mark.parametrize(
    "overrides",
    [
        {"transactionId": "someone-else"},
        {"attendees": [{"type": "required"}]},
        {"isOrganizer": False},
        {"type": "seriesMaster"},
    ],
)
def test_refuse_external_attendees_series_foreign_owner(overrides):
    key = str(uuid.uuid5(CID, str(uuid.UUID(int=5))))
    record = row(transactionId=key, singleValueExtendedProperties=[{"id": g._PROP, "value": key}])
    record.update(overrides)
    p, calls = adapter(lambda r: httpx.Response(200, json={"value": [record]}))
    with pytest.raises(providers.ProviderError, match="ownership"):
        p.delete(CAL, LOCAL)
    assert all(m == "GET" for m, url in calls if "graph.microsoft.com" in url)


def test_delta_cursor_roundtrip_scope_rollover_and_expiry():
    today = [TODAY]

    def handler(req):
        params = req.url.params
        if "$deltatoken" in params:
            return httpx.Response(410)
        if "$skiptoken" in params:
            return httpx.Response(
                200,
                json={
                    "value": [],
                    "@odata.deltaLink": BASE + "/calendarView/delta?$deltatoken=final",
                },
            )
        assert "startDateTime" in params
        return httpx.Response(
            200,
            json={
                "value": [row("A")],
                "@odata.nextLink": BASE + "/calendarView/delta?$skiptoken=next",
            },
        )

    p, _ = adapter(handler, now=lambda: today[0])
    items, token = p.changes(CAL, None)
    assert [e.id for e in items] == ["ms:A"]
    with pytest.raises(providers.SyncTokenExpired, match="expired"):
        p.changes(CAL, token)
    today[0] += timedelta(days=1)
    with pytest.raises(providers.SyncTokenExpired, match="window"):
        p.changes(CAL, token)
    with pytest.raises(providers.SyncTokenExpired):
        p.changes(CAL, "malformed")


@pytest.mark.parametrize(
    "days,known,expected",
    [(1, False, TODAY + timedelta(days=1)), (110, False, None), (110, True, None), (None, 0, None)],
)
def test_an_event_reported_twice_is_read_again(days, known, expected):
    """A round does not order the states of one event; the direct read decides."""

    def handler(r):
        if r.url.path.endswith("delta"):
            return httpx.Response(
                200,
                json={
                    "value": [row("A"), row("A", TODAY + timedelta(days=2))],
                    "@odata.deltaLink": BASE + "/calendarView/delta?$deltatoken=abc",
                },
            )
        if days is None:
            return httpx.Response(404)
        return httpx.Response(200, json=row("A", TODAY + timedelta(days=days)))

    p, _ = adapter(handler, known={"ms:A"} if known else set())
    items, _ = p.changes(CAL, None)
    if known:
        expected = TODAY + timedelta(days=days)
    assert [e.starts_at for e in items] == ([expected] if expected else [])


def test_ambiguous_removed_item_in_secondary_calendar_never_cancels_local():
    def handler(r):
        if r.url.path.endswith("delta"):
            return httpx.Response(
                200,
                json={
                    "value": [{"id": "moved", "@removed": {"reason": "deleted"}}],
                    "@odata.deltaLink": BASE + "/calendarView/delta?$deltatoken=abc",
                },
            )
        if "/calendar/events/" in r.url.path:
            return httpx.Response(404)
        return httpx.Response(200, json={"id": "moved"})

    p, _ = adapter(handler, known={"ms:moved"})
    with pytest.raises(providers.ProviderError, match="outside the configured calendar"):
        p.changes(CAL, None)


def test_real_pull_never_cancels_outside_window_and_rechecks_missing(admin, monkeypatch):
    from tests.test_calendar_sync import _pull, _sf

    now = datetime.now(UTC).replace(microsecond=0)
    c = admin.post("calendar-connections", {"name": "Test", "provider": "MOCK"}).json()
    r = admin.post("resources", {"name": "Graph sandbox room", "resource_type": "ROOM"}).json()
    assert (
        admin.put(
            f"resources/{r['id']}/calendar",
            {"mode": "EXTERNAL", "connection_id": c["id"], "external_calendar_id": CAL},
        ).status_code
        == 200
    )
    # Preexisting synced bookings carry Graph immutable IDs, not the base32hex
    # IDs accepted by the mock calendar's admin API. Use the production importer
    # on the isolated DB to create that baseline, preserving all business constraints.
    from app.modules.booking.models import CalendarConnection
    from app.modules.booking.sync import _import_event

    with _sf()() as db:
        resource = db.get(Resource, uuid.UUID(r["id"]))
        connection = db.get(CalendarConnection, uuid.UUID(c["id"]))
        for name, days in (("Moved", 3), ("Deleted", 4), ("Far", 150)):
            start = now + timedelta(days=days)
            prior = providers.ExternalEvent(
                "ms:" + name, start, start + timedelta(hours=1), "Busy", False, 'W/"original"'
            )
            assert _import_event(db, resource, connection, prior) == "imported"
        # Simulate an obsolete cursor so the real route exercises both reset
        # and bounded full snapshot against preexisting future records.
        resource.sync_token = "obsolete-graph-cursor"
        db.commit()

    queried = []

    def handler(req):
        path = req.url.path
        if path.endswith("/delta"):
            return httpx.Response(
                200,
                json={
                    "value": [
                        {"id": "Moved", "@removed": {"reason": "deleted"}},
                        {"id": "unrelated", "@removed": {"reason": "deleted"}},
                    ],
                    "@odata.deltaLink": BASE + "/calendarView/delta?$deltatoken=v2",
                },
            )
        name = path.rsplit("/", 1)[-1]
        queried.append(name)
        if name == "Moved":
            return httpx.Response(200, json=row("Moved", now + timedelta(days=110)))
        assert name == "Deleted"
        return httpx.Response(404)

    def use_graph(db, conn):
        resource = db.get(Resource, uuid.UUID(r["id"]))
        p, _ = adapter(
            handler,
            now=lambda: now,
            connection_id=conn.id,
            tracked=g.tracked_for_resource(db, resource, conn),
        )
        return p

    monkeypatch.setattr(providers, "for_connection", use_graph)
    # The obsolete cursor forces a bounded full sync; global absence is never deletion.
    stats = _pull(admin, r["id"])
    assert stats == {"updated": 1, "cancelled": 1}
    with _sf()() as db:
        records = {
            b.external_event_id: b
            for b in db.scalars(select(Booking).where(Booking.resource_id == uuid.UUID(r["id"])))
        }
        assert records["ms:Far"].status == "CONFIRMED"
        assert records["ms:Moved"].status == "CONFIRMED" and records[
            "ms:Moved"
        ].starts_at == now + timedelta(days=110)
        assert records["ms:Deleted"].status == "CANCELLED"
    assert sorted(queried) == ["Deleted", "Deleted", "Moved"]


@pytest.mark.parametrize(
    "response",
    [
        {"value": []},
        {
            "value": [],
            "@odata.nextLink": BASE + "/calendarView/delta?$skiptoken=1",
            "@odata.deltaLink": BASE + "/calendarView/delta?$deltatoken=1",
        },
        {"value": [{"id": "bad"}], "@odata.deltaLink": BASE + "/calendarView/delta?$deltatoken=1"},
    ],
)
def test_incomplete_round_never_returns_cursor(response):
    p, _ = adapter(lambda r: httpx.Response(200, json=response))
    with pytest.raises(providers.ProviderError):
        p.changes(CAL, None)


def test_registry_default_preserves_existing_unbounded_providers():
    assert providers.GoogleCalendarProvider.full_listing_is_complete
    assert providers.MockCalendarProvider.full_listing_is_complete
    assert not g.OutlookCalendarProvider.full_listing_is_complete


def test_calendar_odata_stale_write_is_not_retried_unconditionally():
    key = str(uuid.uuid5(CID, str(uuid.UUID(int=5))))
    saved = row(
        transactionId=key,
        singleValueExtendedProperties=[{"id": g._PROP, "value": key, "@odata.type": "test"}],
    )
    written = []

    def handler(r):
        if r.method == "GET" and r.url.path.endswith("/calendar/events"):
            return httpx.Response(200, json={"value": [saved]})
        if r.method == "GET" and r.url.path.endswith("/calendarView"):
            return httpx.Response(200, json={"value": []})
        written.append((r.method, r.headers["If-Match"]))
        return httpx.Response(412, json={"error": "synthetic-personal-data"})

    p, _ = adapter(handler)
    later = TODAY + timedelta(days=1)
    with pytest.raises(providers.ProviderError, match="412") as error:
        p.upsert(CAL, LOCAL, later, later + timedelta(hours=1), "unchanged")
    assert "synthetic-personal-data" not in str(error.value) and written == [
        ("PATCH", saved["@odata.etag"])
    ]


def test_in_memory_real_query_compilation_limits_tracking_to_org_resource_overlap():
    from types import SimpleNamespace

    from sqlalchemy.dialects.postgresql import dialect

    conn = SimpleNamespace(id=CID, organization_id=uuid.UUID(int=11))
    resource = SimpleNamespace(
        id=uuid.UUID(int=12),
        organization_id=conn.organization_id,
        calendar_connection_id=CID,
        calendar_mode="EXTERNAL",
        external_calendar_id=CAL,
    )
    take = []

    class Db:
        def scalars(self, stmt):
            take.append(stmt.compile(dialect=dialect()))
            return []

    fn = g.tracked_for_resource(Db(), resource, conn)
    with pytest.raises(providers.AuthError):
        fn("other", TODAY, TODAY + timedelta(days=90))
    fn(CAL, TODAY, TODAY + timedelta(days=90))
    assert len(take) == 1
    sql = str(take[0])
    values = take[0].params.values()
    assert (
        "organization_id =" in sql
        and "resource_id =" in sql
        and "starts_at <" in sql
        and "ends_at >" in sql
    )
    assert (
        conn.organization_id in values
        and resource.id in values
        and "SYNCED" in values
        and "CONFIRMED" in values
    )
    resource.organization_id = uuid.UUID(int=13)
    with pytest.raises(providers.AuthError):
        g.tracked_for_resource(Db(), resource, conn)
