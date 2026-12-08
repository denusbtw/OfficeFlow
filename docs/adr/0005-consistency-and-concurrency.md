# ADR-0005: Consistency, concurrency and cross-module effects

Status: accepted, 2026-12-08

## Decision

- Booking collisions: GiST exclusion constraint
  `EXCLUDE (resource_id WITH =, period WITH &&) WHERE status = 'CONFIRMED'`
  on a generated `tstzrange(starts_at, ends_at, '[)')`. Adjacent bookings are
  allowed; overlaps fail with SQLSTATE 23P01 → HTTP 409. No application-level
  check-then-insert race exists.
- RSVP capacity: `SELECT … FOR UPDATE` on the event row serialises RSVPs.
- Event edits: optimistic concurrency via a version column exposed as ETag;
  `If-Match` required on PATCH.
- Idempotency keys: stored response per (organization, user, endpoint, key),
  serialised with a transaction-level advisory lock.
- Cross-module effects inside the monolith use a synchronous in-process domain
  event bus within the same transaction (event cancelled → bookings cancelled).
- All timestamps are `timestamptz`; the API rejects naive datetimes. The IANA
  zone is stored for display and future recurrence expansion.

## Not yet

Effects leaving the process (calendar, Telegram, n8n) must go through a
transactional outbox with a dispatcher, retries and deduplication. That is the
first item of the integrations slice; until then nothing is sent externally.
