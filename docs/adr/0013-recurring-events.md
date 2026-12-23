# ADR-0013: Recurring event series, attendance, agenda

Status: accepted (slice 9)

## Decisions

**Occurrences are ordinary events.** Each occurrence has its own lifecycle, RSVPs,
bookings, food sessions and finance links, so every existing rule (visibility,
approval, capacity, cancellation cascade) applies unchanged. A series stores a
snapshot of the resolved event fields plus the rule.

**Rule subset.** FREQ DAILY / WEEKLY (BYDAY) / MONTHLY, INTERVAL, COUNT or UNTIL.
Sub-daily frequencies are excluded, which lets the occurrence identity be the
local *date* of the original start: it stays stable when the series time of day
changes or an occurrence is moved.

**Time zones.** Occurrences keep their local wall-clock time in the series IANA
zone. RFC 5545 handling: nonexistent local times shift forward by the gap;
ambiguous ones use the first instant. Monthly rules skip months without the day.

**Materialization.** Up to 180 days ahead (max 500 occurrences at a time); an hourly job
extends the horizon. Unbounded series therefore never create unbounded rows.

**Exceptions and series edits.** Editing or cancelling one occurrence marks it as
an exception. Series edits (title, description, location, capacity, time of day,
duration, count/until) touch only future, non-exception occurrences. Running,
completed and cancelled occurrences are never modified (spec 8.7). An APPROVED or
SCHEDULED occurrence that needs approval and is changed goes back to
PENDING_APPROVAL, like a single event that is rescheduled; agenda sessions move with
their occurrence and must still fit in it. Occurrences that fall outside a shortened rule are cancelled
through the normal transition, so linked bookings/food/finance are cancelled too.
Published occurrences whose time or content changed emit `events.event_updated`
(in-app notification "Event changed", webhook).

**Publishing.** `publish` on a series publishes each draft or approved occurrence,
individually edited ones included, through the normal transition; approval-required
drafts fail with `approval_required` (approval stays per occurrence). New occurrences of a published series are
published by the job only if no approval is required at that moment.

**Invitations.** Series invitations apply to all future invitable occurrences
and are stored (users and departments); departments are resolved again for each
new occurrence.

**Attendance** is a separate table from RSVP (spec 8.6): self check-in from
30 min before start until the end (LATE after 15 min, idempotent), organizer
marking for ACTIVE/COMPLETED events, report with no-shows (accepted, but neither
present nor excused). People who come without an answer take a seat.

**Agenda sessions** are children of an event, within its period, without their
own lifecycle (spec 8.8).

## Not supported (recorded, not hidden)

- Changing FREQ/INTERVAL/BYDAY of an existing series; "this and following" splits.
- Registration deadlines on series occurrences.
