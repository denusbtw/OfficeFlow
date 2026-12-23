# ADR-0014: Booking calendar modes and synchronization

Status: accepted (slice 10)

## Context

Spec 9.4–9.5 and 14.3–14.4: a resource is either owned by OfficeFlow (internal
mode) or by a corporate calendar (external mode). A local insert must never be
presented as an external confirmation. Sync must be bidirectional, idempotent,
loop-free and recover from expired sync tokens. A real Google Workspace is not
available to the test suite.

## Decisions

**Two columns, two questions.** `bookings.status` is the reservation state:
`PENDING_EXTERNAL → CONFIRMED | REJECTED | SYNC_ERROR`, and `CANCELLED`.
`bookings.external_sync` (`PENDING | SYNCED | FAILED`, NULL for internal
resources) says whether the provider matches that state. A cancelled booking
whose delete has not reached the provider is `CANCELLED / PENDING`, which a single
status column could not express.

**Slots.** The exclusion constraint holds slots for `CONFIRMED`,
`PENDING_EXTERNAL` and `SYNC_ERROR`. `SYNC_ERROR` keeps the slot because the
provider may or may not have the event; releasing it could double-book. Owner or
manager either retries (`POST /bookings/{id}/retry-sync`) or cancels.

**Push is state-based.** Every change emits `booking.calendar_sync {booking_id}`;
the `calendar.push` outbox consumer reads the *current* booking and makes the
provider match it. Duplicate or reordered messages converge. The provider event
id is deterministic (`"of" + booking_id.hex`, valid for Google), so a create
retried after a lost response updates the same event (Google: 409 → PUT).
Transient errors retry with outbox backoff (6 attempts); the last attempt, or an
authorization error, ends in `SYNC_ERROR` + sync issue + owner notification.
Never fabricated: a revoked or failing connection cannot confirm anything, and
new bookings on such a resource fail with 409 `calendar_unavailable`.

**Provider decides conflicts.** The provider declining an overlapping event →
`REJECTED` (slot released, issue, notification). A declined move also deletes the event at the old
time. While another change of the same resource is still on its way to the provider, a refusal is
retried instead: the slot may be free in fact. The mock declines overlaps the
way room resource calendars do. The Google Calendar API has no atomic
"insert if free": the adapter checks `events.list` in the window first; the
remaining race is closed only if the room calendar auto-declines conflicts
(Workspace resource calendars do). Documented limitation.

**Pull is authoritative for external resources.** Job `calendar.pull` (every
minute; each resource at most every `OFFICEFLOW_CALENDAR_PULL_INTERVAL_SECONDS`,
default 50) reads changes with the stored sync token:
- unknown event → imported as `kind=EXTERNAL` busy block (owner: connection
  creator), cannot be changed in OfficeFlow (409 `external_owned`);
- our event with the same etag → skipped (echo of our own write: loop prevention);
- moved / cancelled in the calendar → applied locally, owner notified;
- a move that would overlap another local booking, or a change while a local push
  is pending → `CONFLICT` issue, local state kept, admin decides;
- an event with our id prefix but no stored id (crash between provider write and
  commit) is matched by id;
- expired token (Google 410) → `TOKEN_EXPIRED` issue and full resync; booked
  events missing from the full listing are treated as deleted.
Polling, not provider push channels: a push notification would only trigger the
same pull, and duplicate notifications are then harmless by construction.
Push channels need a public HTTPS endpoint; deferred.

**Mapping changes are conservative.** Switching a resource to external, or to
another calendar, is refused while it has upcoming active bookings
(`resource_has_upcoming_bookings`); switching back to internal is refused while
bookings or deletions wait for the calendar, and cancels imported busy blocks.

**Credentials.** Google uses a service-account key (JWT bearer grant, RS256 via
`cryptography`), optionally with domain-wide delegation (`subject`). No user
passwords (spec 14.3). The key is validated, `token_uri` is pinned to Google's
endpoint (a stored URL elsewhere would exfiltrate the signed assertion), stored
with AES-GCM (ADR-0012, AAD bound to the connection id), never returned by the
API; revoke wipes it. Managing connections and mappings needs
`integrations.manage_calendars` (org admin; not grantable to API tokens).
Sync issues are reviewable by office managers too.

**Mock provider** lives in PostgreSQL (`mock_calendars`, `mock_calendar_events`,
sequence-based sync tokens) so the API and every worker replica see one calendar.
Control endpoints under `/calendar-connections/{id}/mock/...` simulate direct
calendar edits, token expiry and outages; they work only on MOCK connections.

**ICS.** `GET /bookings/{id}/ics` and `GET /resources/{id}/ics?from&to`
(RFC 5545: CRLF, escaping, 75-octet folding, UTC times, SEQUENCE = version).

## Compensation (spec 12.2)

- Room reserved but calendar sync failed → `SYNC_ERROR`, visible in the booking,
  the issue list and a notification; retry or cancel.
- Event cancelled → its bookings are cancelled in the same transaction and the
  provider events are deleted asynchronously.

## Not done

- Live run against Google Calendar: needs a Workspace, a service account and a
  shared room calendar. The adapter is tested only against `httpx.MockTransport`.
- Microsoft 365 / Outlook adapter.
- Operating hours.
