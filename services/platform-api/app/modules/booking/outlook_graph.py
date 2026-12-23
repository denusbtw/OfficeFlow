"""Microsoft Graph v1.0 adapter for one dedicated test mailbox's primary calendar.

Not exposed by the active calendar connection API. Never enable against an
unscoped mailbox. The caller supplies the IDs of *this resource's* synced
bookings that overlap the requested window for authoritative rechecks.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlsplit

import httpx

from app.modules.booking.providers import (
    AuthError,
    CalendarProvider,
    ExternalEvent,
    ProviderError,
    SlotTaken,
    SyncTokenExpired,
    booking_id_from,
)

_GRAPH = "https://graph.microsoft.com/v1.0"
_PROP = "String {838bfef7-0870-494f-8d20-f38ef719a41f} Name OfficeFlowBooking"
_PREFER = 'IdType="ImmutableId", outlook.timezone="UTC", odata.maxpagesize=100'
_PREFIX = "ms:"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_REMOTE_ID = re.compile(r"[A-Za-z0-9_+=/-]{1,297}\Z")


@dataclass(frozen=True)
class GraphTarget:
    tenant: uuid.UUID
    application: uuid.UUID
    mailbox: uuid.UUID
    calendar: str
    client_secret: str = field(repr=False)

    def __post_init__(self):
        if not all(isinstance(v, uuid.UUID) for v in (self.tenant, self.application, self.mailbox)):
            raise ValueError("Tenant, application and mailbox must be immutable object IDs")
        if not _REMOTE_ID.fullmatch(self.calendar) or not self.client_secret:
            raise ValueError("Missing primary calendar ID or application credential")


def _json(response: httpx.Response) -> dict:
    try:
        value = response.json()
        if not isinstance(value, dict):
            raise ValueError
        return value
    except ValueError:
        raise ProviderError("Graph returned invalid JSON") from None


def _remote(value) -> str:
    if not isinstance(value, str) or not _REMOTE_ID.fullmatch(value):
        raise ProviderError("Unsupported Graph event identifier")
    return value


def _utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ProviderError("Timezone-aware datetime required")
    return value.astimezone(UTC)


def _clock(field):
    try:
        if field["timeZone"] != "UTC":
            raise ValueError
        value = datetime.fromisoformat(field["dateTime"])
        if value.utcoffset() not in (None, timedelta(0)):
            raise ValueError
        return value.replace(tzinfo=UTC)
    except (KeyError, ValueError, TypeError):
        raise ProviderError("Expected UTC Graph event time") from None


def _period(row):
    start, end = _clock(row.get("start")), _clock(row.get("end"))
    if end <= start:
        raise ProviderError("Invalid Graph event duration")
    return start, end


def _etag(row):
    tag = row.get("@odata.etag")
    if not isinstance(tag, str) or not re.fullmatch(r'(?:W/)?"[A-Za-z0-9_+/=:.-]{1,260}"', tag):
        raise ProviderError("Missing or invalid Graph event version")
    return tag


def _active(row):
    if not isinstance(row.get("isCancelled"), bool) or not isinstance(row.get("showAs"), str):
        raise ProviderError("Incomplete Graph availability")
    return not row["isCancelled"] and row["showAs"] != "free"


def _out(row):
    # External titles may be private. A busy slot does not need a meeting subject.
    start, end = _period(row)
    return ExternalEvent(
        _PREFIX + _remote(row.get("id")), start, end, "Busy", not _active(row), _etag(row)
    )


class OutlookCalendarProvider(CalendarProvider):
    # Graph's range snapshot is NEVER authority to cancel all unseen bookings.
    full_listing_is_complete = False

    def __init__(
        self,
        target: GraphTarget,
        connection_id: uuid.UUID,
        tracked: Callable[[str, datetime, datetime], set[str]],
        *,
        transport: httpx.BaseTransport | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.target = target
        self.connection_id = connection_id
        self.tracked = tracked
        self.transport = transport
        self.now = now
        self.base = f"{_GRAPH}/users/{target.mailbox}"
        self.token = ""
        self.deadline = 0.0
        self.checked = False

    def _send(self, method, url, **kw):
        try:
            with httpx.Client(
                transport=self.transport, trust_env=False, follow_redirects=False, timeout=10.0
            ) as client:
                return client.request(method, url, **kw)
        except httpx.RequestError:
            raise ProviderError("Graph connection failed") from None

    def _access(self):
        if time.monotonic() < self.deadline and self.token:
            return self.token
        r = self._send(
            "POST",
            f"https://login.microsoftonline.com/{self.target.tenant}/oauth2/v2.0/token",
            data={
                "client_id": str(self.target.application),
                "client_secret": self.target.client_secret,
                "scope": "https://graph.microsoft.com/.default",
                "grant_type": "client_credentials",
            },
        )
        if r.status_code in (400, 401, 403):
            raise AuthError("Graph credential refused")
        if r.status_code != 200:
            raise ProviderError(f"Entra token exchange returned HTTP {r.status_code}")
        data = _json(r)
        token = data.get("access_token")
        if (
            not isinstance(token, str)
            or not token
            or any(ord(c) < 33 or ord(c) > 126 for c in token)
            or str(data.get("token_type", "")).lower() != "bearer"
        ):
            raise AuthError("Invalid Graph bearer credential")
        ttl = data.get("expires_in")
        self.token = token
        self.deadline = time.monotonic() + max(0, min(ttl if type(ttl) is int else 0, 3600) - 60)
        return token

    def _call(self, method, url, expected, **kw):
        headers = {
            "Authorization": "Bearer " + self._access(),
            "Prefer": _PREFER,
            **kw.pop("headers", {}),
        }
        r = self._send(method, url, headers=headers, **kw)
        if r.status_code in (401, 403):
            raise AuthError("Graph access refused")
        if r.status_code not in expected:
            raise ProviderError(f"Graph {method} returned HTTP {r.status_code}")
        return r

    def test(self, calendar_id=None):
        if calendar_id not in (None, self.target.calendar):
            raise AuthError("Calendar is outside the configured primary calendar")
        if not self.checked:
            r = self._call("GET", self.base + "/calendar", {200}, params={"$select": "id"})
            if _json(r).get("id") != self.target.calendar:
                raise AuthError("Configured primary calendar does not match Graph")
            self.checked = True

    def _link(self, url, path):
        if not isinstance(url, str) or len(url) > 16384:
            raise ProviderError("Invalid Graph continuation")
        # Validate the whole authority (no credentials, port, fragment or aliases).
        try:
            u = urlsplit(url)
        except ValueError:
            raise ProviderError("Invalid Graph continuation") from None
        if (
            u.scheme != "https"
            or u.netloc != "graph.microsoft.com"
            or u.fragment
            or not u.query
            or u.path.lower() not in {path.lower(), path.lower() + "()"}
            or any(ord(c) < 33 or ord(c) > 126 for c in url)
            or "\\" in url
        ):
            raise ProviderError("Out-of-scope Graph continuation")
        return url

    def _pages(
        self, endpoint, params, *, delta=False, link=None
    ) -> Iterator[tuple[list, str | None]]:
        path = urlsplit(endpoint).path
        url = self._link(link, path) if link is not None else endpoint
        seen = set()
        for _ in range(100):
            if url in seen:
                raise ProviderError("Repeated Graph continuation")
            seen.add(url)
            r = self._call(
                "GET",
                url,
                {200, 410} if delta else {200},
                params=params if url == endpoint else None,
            )
            if r.status_code == 410:
                raise SyncTokenExpired("Graph delta cursor expired")
            data = _json(r)
            rows = data.get("value")
            more = data.get("@odata.nextLink")
            last = data.get("@odata.deltaLink")
            if (
                not isinstance(rows, list)
                or not all(isinstance(row, dict) for row in rows)
                or (more is not None and last is not None)
            ):
                raise ProviderError("Malformed Graph collection")
            if more is not None:
                more = self._link(more, path)
            if last is not None:
                last = self._link(last, path)
            if delta and more is None and last is None:
                raise ProviderError("Missing Graph delta cursor")
            yield rows, last
            if more is None:
                return
            url = more
        raise ProviderError("Graph pagination limit reached")

    def _key(self, event_id):
        booking = booking_id_from(event_id)
        if booking is None:
            raise ProviderError("Expected OfficeFlow booking identity")
        return str(uuid.uuid5(self.connection_id, str(booking)))

    def _find(self, key):
        # Persisted extended property recovers the immutable remote ID even after
        # a crash between POST and local commit; transactionId de-duplicates POST.
        filt = f"singleValueExtendedProperties/any(p:p/id eq '{_PROP}' and p/value eq '{key}')"
        expand = f"singleValueExtendedProperties($filter=id eq '{_PROP}')"
        found = []
        for rows, _ in self._pages(
            self.base + "/calendar/events", {"$filter": filt, "$expand": expand}
        ):
            found.extend(rows)
            if len(found) > 1:
                raise ProviderError("Ambiguous Graph booking ownership")
        if not found:
            return None
        row = found[0]
        if not self._owned(row, key):
            raise ProviderError("Graph booking ownership mismatch")
        return row

    @staticmethod
    def _owned(row, key):
        return (
            row.get("transactionId") == key
            and isinstance(row.get("singleValueExtendedProperties"), list)
            and any(
                isinstance(prop, dict) and prop.get("id") == _PROP and prop.get("value") == key
                for prop in row["singleValueExtendedProperties"]
            )
            and row.get("attendees") == []
            and row.get("isOrganizer") is True
            and row.get("type") == "singleInstance"
        )

    def _event_url(self, row):
        return self.base + "/calendar/events/" + quote(_remote(row.get("id")), safe="")

    def upsert(self, calendar_id, event_id, starts_at, ends_at, summary):
        self.test(calendar_id)
        start, end = _utc(starts_at), _utc(ends_at)
        if end <= start:
            raise ProviderError("Invalid Graph booking period")
        key = self._key(event_id)
        existing = self._find(key)
        # Graph calendarView includes expanded series. Never mutate meetings/invitees.
        for rows, _ in self._pages(
            self.base + "/calendarView",
            {"startDateTime": start.isoformat(), "endDateTime": end.isoformat()},
        ):
            for row in rows:
                if existing and _remote(row.get("id")) == existing["id"]:
                    continue
                if _active(row):
                    a, b = _period(row)
                    if a < end and b > start:
                        raise SlotTaken("Outlook calendar slot is occupied")
        fields = {
            "subject": "OfficeFlow reservation",
            "start": {"dateTime": start.replace(tzinfo=None).isoformat(), "timeZone": "UTC"},
            "end": {"dateTime": end.replace(tzinfo=None).isoformat(), "timeZone": "UTC"},
            "showAs": "busy",
        }
        if existing:
            if existing.get("isCancelled") is not False:
                raise ProviderError("Graph reservation was cancelled externally")
            if _period(existing) == (start, end) and existing.get("showAs") == "busy":
                return _out(existing)
            url = self._event_url(existing)
            result = self._call(
                "PATCH", url, {200}, headers={"If-Match": _etag(existing)}, json=fields
            )
        else:
            fields.update(
                transactionId=key, singleValueExtendedProperties=[{"id": _PROP, "value": key}]
            )
            result = self._call("POST", self.base + "/calendar/events", {201}, json=fields)
        row = _json(result)
        if (
            (existing and row.get("id") != existing["id"])
            or row.get("transactionId") != key
            or _period(row) != (start, end)
            or not _active(row)
        ):
            raise ProviderError("Graph did not confirm the requested reservation")
        return _out(row)

    def delete(self, calendar_id, event_id):
        self.test(calendar_id)
        existing = self._find(self._key(event_id))
        if existing:
            self._call(
                "DELETE",
                self._event_url(existing),
                {204, 404},
                headers={"If-Match": _etag(existing)},
            )

    def changes(self, calendar_id, sync_token):
        self.test(calendar_id)
        day = _utc(self.now()).replace(hour=0, minute=0, second=0, microsecond=0)
        start, end = day - timedelta(days=1), day + timedelta(days=90)
        endpoint = self.base + "/calendarView/delta"
        scope = [
            str(self.connection_id),
            str(self.target.mailbox),
            calendar_id,
            day.date().isoformat(),
        ]
        link = None
        if sync_token:
            try:
                saved = json.loads(sync_token)
                if (
                    not isinstance(saved, dict)
                    or saved.get("scope") != scope
                    or not isinstance(saved.get("link"), str)
                ):
                    raise ValueError
                link = self._link(saved["link"], urlsplit(endpoint).path)
            except (TypeError, ValueError, ProviderError):
                raise SyncTokenExpired("Graph cursor scope or window changed") from None
        known = {
            _remote(e[len(_PREFIX) :])
            for e in self.tracked(calendar_id, start, end)
            if e.startswith(_PREFIX)
        }
        seen = {}
        removed = set()
        final = None
        for rows, last in self._pages(
            endpoint,
            {"startDateTime": start.isoformat(), "endDateTime": end.isoformat()},
            delta=True,
            link=link,
        ):
            for row in rows:
                rid = _remote(row.get("id"))
                if "@removed" in row:
                    removed.add(rid)
                elif rid in seen:
                    # Multiple states of one event in the round have no ordering guarantee.
                    removed.add(rid)
                else:
                    observed = _out(row)
                    if rid in known or (observed.starts_at < end and observed.ends_at > start):
                        seen[rid] = observed
            final = last
        if not final:
            raise ProviderError("Missing final Graph cursor")
        # Omitted (full snapshot), duplicate or @removed does not mean deleted.
        # Only confirm absence for previously tracked in-window bookings.
        verify = (known - set(seen) if not link else set()) | (removed & (known | set(seen)))
        for rid in verify:
            # Direct GET in the primary calendar finds a reschedule beyond the window.
            # A second mailbox-level lookup distinguishes deletion from a move into a
            # different calendar. Never import that secondary calendar's content.
            r = self._call("GET", self.base + "/calendar/events/" + quote(rid, safe=""), {200, 404})
            if r.status_code == 404:
                exists = self._call(
                    "GET",
                    self.base + "/events/" + quote(rid, safe=""),
                    {200, 404},
                    params={"$select": "id"},
                )
                if exists.status_code == 200:
                    raise ProviderError(
                        "Tracked event moved outside the configured calendar; review mapping"
                    )
            if r.status_code == 404:
                if rid in known:
                    seen[rid] = ExternalEvent(
                        _PREFIX + rid, _EPOCH, _EPOCH, "", True, "graph:not-found"
                    )
                else:
                    seen.pop(rid, None)
            else:
                row = _json(r)
                if row.get("id") != rid:
                    raise ProviderError("Unexpected Graph event identity")
                observed = _out(row)
                if rid in known or (observed.starts_at < end and observed.ends_at > start):
                    seen[rid] = observed
                else:
                    seen.pop(rid, None)
        return list(seen.values()), json.dumps(
            {"scope": scope, "link": final}, separators=(",", ":")
        )


def tracked_for_resource(db, resource, connection):
    """Resolver used by a future reviewed Outlook connection factory, never global."""
    from sqlalchemy import select

    from app.modules.booking.models import Booking

    if (
        resource.organization_id != connection.organization_id
        or resource.calendar_connection_id != connection.id
        or resource.calendar_mode != "EXTERNAL"
    ):
        raise AuthError("Calendar mapping is outside the connection scope")

    def resolve(calendar_id, start, end):
        if calendar_id != resource.external_calendar_id:
            raise AuthError("Calendar is outside the resource scope")
        return set(
            db.scalars(
                select(Booking.external_event_id).where(
                    Booking.organization_id == connection.organization_id,
                    Booking.resource_id == resource.id,
                    Booking.external_sync == "SYNCED",
                    Booking.status == "CONFIRMED",
                    Booking.external_event_id.startswith(_PREFIX),
                    Booking.starts_at < end,
                    Booking.ends_at > start,
                )
            )
        )

    return resolve
