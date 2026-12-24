"""Provider-neutral calendar adapter (ADR-0014).

Every provider implements the same four operations. Event ids are chosen by
OfficeFlow ("of" + booking id hex), so a repeated create after a crash or a
duplicate delivery hits the same provider event instead of making a second one.

Providers:
- MockCalendarProvider: fully functional, stored in PostgreSQL so API and worker
  processes share it; supports sync tokens, token expiry, outages and
  auto-decline of overlapping events (what a room resource calendar does).
- GoogleCalendarProvider: Google Calendar API v3 with a service account
  (JWT bearer grant). Needs externally supplied credentials; untested against
  the live API in this repository.
"""

import base64
import json
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.modules.booking.models import CalendarConnection, MockCalendar, MockCalendarEvent

EVENT_ID_PREFIX = "of"


def event_id_for(booking_id: uuid.UUID) -> str:
    # Google event ids: base32hex characters (a-v, 0-9), 5-1024 long. Hex fits.
    return EVENT_ID_PREFIX + booking_id.hex


def booking_id_from(event_id: str) -> uuid.UUID | None:
    if event_id.startswith(EVENT_ID_PREFIX) and len(event_id) == 34:
        try:
            return uuid.UUID(hex=event_id[2:])
        except ValueError:
            return None
    return None


@dataclass(frozen=True)
class ExternalEvent:
    id: str
    starts_at: datetime
    ends_at: datetime
    summary: str
    cancelled: bool
    etag: str


class ProviderError(Exception):
    """Transient or unknown failure: retry later."""


class AuthError(ProviderError):
    """Credentials rejected: retrying will not help until an admin acts."""


class SlotTaken(Exception):
    """The provider calendar declined the event: the slot is not free there."""


class SyncTokenExpired(Exception):
    """The incremental sync token is no longer valid; do a full resync."""


class CalendarProvider:
    # Google and PostgreSQL mock enumerate the whole calendar on a full pull.
    # A windowed provider must opt out and perform individual reconciliation.
    full_listing_is_complete = True

    def test(self, calendar_id: str | None = None) -> None:
        raise NotImplementedError

    def upsert(
        self, calendar_id: str, event_id: str, starts_at: datetime, ends_at: datetime, summary: str
    ) -> ExternalEvent:
        raise NotImplementedError

    def delete(self, calendar_id: str, event_id: str) -> None:
        """Idempotent: an already deleted event is success."""
        raise NotImplementedError

    def changes(self, calendar_id: str, sync_token: str | None) -> tuple[list[ExternalEvent], str]:
        """Events changed since sync_token (all events when None), and the next token."""
        raise NotImplementedError


# ------------------------------------------------------------------ mock


class MockCalendarProvider(CalendarProvider):
    def __init__(self, db: Session, connection: CalendarConnection):
        self.db = db
        self.conn = connection

    def _calendar(self, calendar_id: str) -> MockCalendar:
        cal = self.db.get(MockCalendar, (self.conn.id, calendar_id))
        if cal is None:
            cal = MockCalendar(connection_id=self.conn.id, calendar_id=calendar_id, token_floor=0)
            self.db.add(cal)
            self.db.flush()
        return cal

    def _check_outage(self, calendar_id: str) -> None:
        cal = self.db.get(MockCalendar, (self.conn.id, calendar_id))
        if cal and cal.outage_until and cal.outage_until > datetime.now(UTC):
            raise ProviderError("mock calendar unavailable (simulated outage)")

    def _next_seq(self) -> int:
        return self.db.scalar(text("SELECT nextval('booking.mock_calendar_seq')"))

    @staticmethod
    def _out(e: MockCalendarEvent) -> ExternalEvent:
        return ExternalEvent(
            e.event_id, e.starts_at, e.ends_at, e.summary, e.status == "cancelled", str(e.etag)
        )

    def test(self, calendar_id: str | None = None) -> None:
        if calendar_id:
            self._check_outage(calendar_id)

    def upsert(self, calendar_id, event_id, starts_at, ends_at, summary) -> ExternalEvent:
        self._check_outage(calendar_id)
        self._calendar(calendar_id)
        # Lock the calendar row: two concurrent upserts see each other's events.
        self.db.execute(
            select(MockCalendar)
            .where(
                MockCalendar.connection_id == self.conn.id, MockCalendar.calendar_id == calendar_id
            )
            .with_for_update()
        )
        clash = self.db.scalar(
            select(func.count())
            .select_from(MockCalendarEvent)
            .where(
                MockCalendarEvent.connection_id == self.conn.id,
                MockCalendarEvent.calendar_id == calendar_id,
                MockCalendarEvent.event_id != event_id,
                MockCalendarEvent.status == "confirmed",
                MockCalendarEvent.starts_at < ends_at,
                MockCalendarEvent.ends_at > starts_at,
            )
        )
        if clash:
            raise SlotTaken("declined: the calendar already has an event in this period")
        return self.put_event(calendar_id, event_id, starts_at, ends_at, summary)

    def put_event(
        self, calendar_id, event_id, starts_at, ends_at, summary, cancelled: bool = False
    ) -> ExternalEvent:
        """Write without the overlap check: used for changes made 'outside'
        OfficeFlow (a person editing the calendar directly)."""
        self._calendar(calendar_id)
        e = self.db.get(MockCalendarEvent, (self.conn.id, calendar_id, event_id))
        status = "cancelled" if cancelled else "confirmed"
        if e is None:
            e = MockCalendarEvent(
                connection_id=self.conn.id,
                calendar_id=calendar_id,
                event_id=event_id,
                etag=1,
                seq=self._next_seq(),
            )
            e.starts_at, e.ends_at, e.summary, e.status = starts_at, ends_at, summary, status
            self.db.add(e)
            self.db.flush()
            return self._out(e)
        elif (e.starts_at, e.ends_at, e.summary, e.status) == (starts_at, ends_at, summary, status):
            return self._out(e)  # no-op write keeps the etag, like a real provider
        else:
            e.etag += 1
        e.starts_at, e.ends_at, e.summary, e.status = starts_at, ends_at, summary, status
        e.seq = self._next_seq()
        self.db.flush()
        return self._out(e)

    def delete(self, calendar_id, event_id) -> None:
        self._check_outage(calendar_id)
        e = self.db.get(MockCalendarEvent, (self.conn.id, calendar_id, event_id))
        if e is None or e.status == "cancelled":
            return
        e.status, e.etag, e.seq = "cancelled", e.etag + 1, self._next_seq()
        self.db.flush()

    def changes(self, calendar_id: str, sync_token: str | None) -> tuple[list[ExternalEvent], str]:
        self._check_outage(calendar_id)
        cal = self._calendar(calendar_id)
        since = 0
        if sync_token is not None:
            try:
                since = int(sync_token)
            except ValueError:
                raise SyncTokenExpired("unparseable sync token") from None
            if since < cal.token_floor:
                raise SyncTokenExpired("sync token expired")
        stmt = select(MockCalendarEvent).where(
            MockCalendarEvent.connection_id == self.conn.id,
            MockCalendarEvent.calendar_id == calendar_id,
            MockCalendarEvent.seq > since,
        )
        if sync_token is None:  # full sync lists live events only, like Google
            stmt = stmt.where(MockCalendarEvent.status == "confirmed")
        rows = self.db.scalars(stmt.order_by(MockCalendarEvent.seq)).all()
        top = (
            self.db.scalar(
                select(func.max(MockCalendarEvent.seq)).where(
                    MockCalendarEvent.connection_id == self.conn.id,
                    MockCalendarEvent.calendar_id == calendar_id,
                )
            )
            or 0
        )
        return [self._out(e) for e in rows], str(max(top, since))

    def expire_tokens(self, calendar_id: str) -> None:
        cal = self._calendar(calendar_id)
        cal.token_floor = self._next_seq()
        self.db.flush()


# ------------------------------------------------------------------ google


GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"  # noqa: S105 - endpoint, not a secret
GOOGLE_API = "https://www.googleapis.com/calendar/v3"
GOOGLE_SCOPE = "https://www.googleapis.com/auth/calendar"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def service_account_assertion(creds: dict, now: int | None = None) -> str:
    """RS256-signed JWT for the OAuth 2.0 JWT bearer grant (RFC 7523)."""
    now = int(now if now is not None else time.time())
    claims = {
        "iss": creds["client_email"],
        "scope": GOOGLE_SCOPE,
        "aud": GOOGLE_TOKEN_URI,
        "iat": now,
        "exp": now + 3600,
    }
    if creds.get("subject"):
        claims["sub"] = creds["subject"]  # domain-wide delegation
    header = {"alg": "RS256", "typ": "JWT"}
    if creds.get("private_key_id"):
        header["kid"] = creds["private_key_id"]
    signing_input = (
        _b64url(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + _b64url(json.dumps(claims, separators=(",", ":")).encode())
    )
    key = serialization.load_pem_private_key(creds["private_key"].encode(), password=None)
    sig = key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())  # type: ignore[arg-type,call-arg,union-attr]
    return signing_input + "." + _b64url(sig)


def _zone(name: str | None) -> tzinfo:
    try:
        return ZoneInfo(name) if name else UTC
    except (ZoneInfoNotFoundError, ValueError):
        return UTC


def _parse_dt(v: dict, zone: tzinfo = UTC) -> datetime:
    if "dateTime" in v:
        return datetime.fromisoformat(v["dateTime"].replace("Z", "+00:00"))
    return datetime.fromisoformat(v["date"]).replace(tzinfo=zone)  # all-day event


class GoogleCalendarProvider(CalendarProvider):
    def __init__(self, creds: dict, transport: httpx.BaseTransport | None = None):
        self.creds = creds
        self.http = httpx.Client(timeout=15.0, transport=transport, follow_redirects=False)
        self._token: tuple[str, float] | None = None

    def _access_token(self) -> str:
        if self._token and self._token[1] > time.time() + 60:
            return self._token[0]
        try:
            r = self.http.post(
                GOOGLE_TOKEN_URI,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": service_account_assertion(self.creds),
                },
            )
        except httpx.HTTPError as e:
            raise ProviderError(f"token endpoint unreachable: {type(e).__name__}") from None
        if r.status_code in (400, 401, 403):
            raise AuthError(f"token request rejected: HTTP {r.status_code}")
        if r.status_code != 200:
            raise ProviderError(f"token endpoint returned {r.status_code}")
        body = r.json()
        self._token = (body["access_token"], time.time() + int(body.get("expires_in", 3600)))
        return self._token[0]

    def _call(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            r = self.http.request(
                method,
                GOOGLE_API + path,
                headers={"Authorization": f"Bearer {self._access_token()}"},
                **kw,
            )
        except httpx.HTTPError as e:
            raise ProviderError(f"Google Calendar unreachable: {type(e).__name__}") from None
        if r.status_code == 403 and "ateLimitExceeded" in r.text:
            # Google signals quota exhaustion with 403 (rateLimitExceeded,
            # userRateLimitExceeded): transient, not an authorization failure.
            raise ProviderError("Google Calendar rate limit exceeded")
        if r.status_code in (401, 403):
            raise AuthError(f"Google Calendar refused access: HTTP {r.status_code}")
        if r.status_code == 429 or r.status_code >= 500:
            raise ProviderError(f"Google Calendar returned {r.status_code}")
        return r

    @staticmethod
    def _cal(calendar_id: str) -> str:
        return "/calendars/" + quote(calendar_id, safe="@.")

    @staticmethod
    def _out(e: dict, zone: tzinfo = UTC) -> ExternalEvent:
        # Someone else's event shown as "free" holds no time, as in the check in `upsert`.
        free = e.get("transparency") == "transparent" and booking_id_from(e["id"]) is None
        cancelled = e.get("status") == "cancelled" or free
        start = _parse_dt(e["start"], zone) if "start" in e else datetime.min.replace(tzinfo=UTC)
        end = _parse_dt(e["end"], zone) if "end" in e else start
        return ExternalEvent(
            e["id"], start, end, e.get("summary", ""), cancelled, e.get("etag", "")
        )

    def test(self, calendar_id: str | None = None) -> None:
        if calendar_id:
            r = self._call("GET", self._cal(calendar_id))
            if r.status_code == 404:
                raise AuthError("calendar not found or not shared with the service account")
            if r.status_code != 200:
                raise ProviderError(f"calendar lookup returned {r.status_code}")
        else:
            self._access_token()

    def upsert(self, calendar_id, event_id, starts_at, ends_at, summary) -> ExternalEvent:
        cal = self._cal(calendar_id)
        # Conflict check: Calendar API has no atomic "insert if free"; resource
        # calendars with auto-decline close the remaining race (ADR-0014).
        params = {
            "timeMin": starts_at.isoformat(),
            "timeMax": ends_at.isoformat(),
            "singleEvents": "true",
            "maxResults": "50",
        }
        for page in self._event_pages(cal, params):
            for e in page.get("items", []):
                if (
                    e.get("id") != event_id
                    and e.get("status") != "cancelled"
                    and e.get("transparency") != "transparent"
                ):
                    raise SlotTaken("the calendar already has an event in this period")
        body = {
            "id": event_id,
            "summary": summary,
            "start": {"dateTime": starts_at.isoformat()},
            "end": {"dateTime": ends_at.isoformat()},
            "status": "confirmed",
        }
        r = self._call("POST", cal + "/events", json=body)
        if r.status_code == 409:  # already exists (our earlier attempt): update it
            r = self._call("PUT", f"{cal}/events/{event_id}", json=body)
        if r.status_code not in (200, 201):
            raise ProviderError(f"event write returned HTTP {r.status_code}")
        return self._out(r.json())

    def delete(self, calendar_id, event_id) -> None:
        r = self._call("DELETE", f"{self._cal(calendar_id)}/events/{event_id}")
        if r.status_code not in (200, 204, 404, 410):
            raise ProviderError(f"event delete returned {r.status_code}")

    def changes(self, calendar_id: str, sync_token: str | None) -> tuple[list[ExternalEvent], str]:
        cal = self._cal(calendar_id)
        params: dict[str, str] = {"singleEvents": "true", "maxResults": "250"}
        if sync_token:
            params["syncToken"] = sync_token
        else:
            params["timeMin"] = datetime.now(UTC).isoformat()
        items: list[ExternalEvent] = []
        for page in self._event_pages(cal, params):
            zone = _zone(page.get("timeZone"))
            items += [self._out(e, zone) for e in page.get("items", [])]
            if not page.get("nextPageToken"):
                if not isinstance(token := page.get("nextSyncToken"), str) or not token:
                    raise ProviderError("events.list returned no next sync token")
                return items, token
        raise ProviderError("events.list returned no final page")

    def _event_pages(self, cal: str, params: dict[str, str]):
        """Follow every page before declaring an interval free or a pull complete."""
        seen = set()
        while True:
            r = self._call("GET", cal + "/events", params=params)
            if r.status_code == 410 and "syncToken" in params:
                raise SyncTokenExpired("Google returned 410 Gone for the sync token")
            if r.status_code != 200:
                raise ProviderError(f"events.list returned {r.status_code}")
            try:
                body = r.json()
            except ValueError:
                raise ProviderError("events.list returned invalid JSON") from None
            if not isinstance(body, dict) or not isinstance(body.get("items", []), list):
                raise ProviderError("events.list returned an invalid page")
            if any(not isinstance(item, dict) for item in body.get("items", [])):
                raise ProviderError("events.list returned an invalid event")
            yield body
            token = body.get("nextPageToken")
            if not token:
                return
            if not isinstance(token, str) or token in seen:
                raise ProviderError("events.list returned an invalid continuation token")
            seen.add(token)
            params = {**params, "pageToken": token}


def validate_google_credentials(creds: dict) -> dict:
    """Service-account key JSON as Google issues it. The token endpoint is pinned:
    a stored token_uri pointing elsewhere would be a credential-exfiltration path."""
    required = ("client_email", "private_key")
    missing = [k for k in required if not isinstance(creds.get(k), str) or not creds[k]]
    if creds.get("type") != "service_account" or missing:
        raise ValueError(
            "expected a Google service-account key (type=service_account, "
            "client_email, private_key)"
        )
    if creds.get("token_uri", GOOGLE_TOKEN_URI) != GOOGLE_TOKEN_URI:
        raise ValueError(f"token_uri must be {GOOGLE_TOKEN_URI}")
    try:
        serialization.load_pem_private_key(creds["private_key"].encode(), password=None)
    except (ValueError, TypeError):
        raise ValueError("private_key is not a valid unencrypted PEM key") from None
    keep = ("type", "client_email", "private_key", "private_key_id", "subject")
    return {k: creds[k] for k in keep if creds.get(k)}


# Test hook: tests swap in an httpx.MockTransport for Google.
GOOGLE_TRANSPORT: httpx.BaseTransport | None = None


def for_connection(db: Session, conn: CalendarConnection) -> CalendarProvider:
    from app.core import crypto

    if conn.status == "REVOKED" or (conn.provider != "MOCK" and not conn.credentials):
        raise AuthError("calendar connection is revoked")
    if conn.provider == "MOCK":
        return MockCalendarProvider(db, conn)
    creds = json.loads(crypto.decrypt(conn.credentials or "", credentials_aad(conn.id)))
    return GoogleCalendarProvider(creds, transport=GOOGLE_TRANSPORT)


def credentials_aad(connection_id: uuid.UUID) -> str:
    return f"calendar_connections:{connection_id}:credentials"
