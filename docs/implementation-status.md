# Implementation status

Last verified: 2026-12-08. Verification = `make test` (65 passed), `make lint`
(clean), `alembic upgrade → downgrade → upgrade` and `alembic check` (no drift),
Docker image built and smoke-tested (migrate, `/readyz`, signup → login → create
organization → list templates). The full compose stack was validated with
`docker compose config` only; it has not been brought up end to end here.

Legend: **Implemented** = code + automated tests. **Partial** = works, with the
stated gaps. **Not implemented** = nothing in the code.

## Platform core

| Area | Status | Notes |
|---|---|---|
| Organizations (create, read, update) | Implemented | Creator becomes `org_admin`. |
| Departments | Implemented | Hierarchy via `parent_id`; no teams entity yet. |
| Memberships, invitations | Partial | Token is returned to the inviter once; **no email delivery**. Invitation is bound to the invited email. |
| Roles and scoped assignments | Implemented | Static role catalog in code; department-scoped `department_manager`. Privilege-escalation and last-admin guards. |
| Platform Operator role | Not implemented | `is_platform_operator` column exists and grants nothing. |
| Finance Approver role | Not implemented | Arrives with the Finance module. |
| Session auth (cookie, CSRF, idle and absolute expiry, logout, logout-all) | Implemented | |
| Password hashing | Implemented | Argon2id (argon2-cffi defaults), rehash on login. |
| Login abuse protection | Partial | Per-account lockout after 5 failures for 15 min. No per-IP rate limit; lockout can be abused to lock a victim out. |
| OIDC/SSO | Not implemented | `password_hash` is nullable to allow SSO-only accounts later. |
| Telegram identity | Not implemented | |
| Module registry, per-org enable/settings, API enforcement, dependency checks | Implemented | Contract test registers a demo module. |
| Audit log | Implemented | Same transaction as the change; `GET /audit-events` for admins. |
| Idempotency keys | Implemented | `POST /events`, `POST /bookings`. |
| Transactional outbox / external delivery | Not implemented | In-process domain events only (see ADR-0005). |
| PostgreSQL Row-Level Security | Not implemented | Tenant isolation = app filters + composite FKs. |
| Rate limiting (general) | Not implemented | Only login lockout and a Content-Length cap. |

## Events module

| Area | Status | Notes |
|---|---|---|
| System templates (10) and organization templates | Implemented | System templates read-only; org templates versioned. |
| Template snapshot on events | Implemented | Later template edits do not change existing events. |
| Lifecycle state machine | Implemented | DRAFT, PENDING_APPROVAL, APPROVED, REJECTED, SCHEDULED, ACTIVE, COMPLETED, CANCELLED; all transitions explicit. |
| Approval with segregation of duties | Implemented | Organizer cannot approve own event; department managers approve only in their department. |
| Org policy "approval for all" | Implemented | Templates cannot weaken it. |
| Visibility (organization / department / invite-only, drafts private) | Implemented | Invisible = 404. |
| Invitations (users, departments) | Implemented | Idempotent; foreign users rejected. |
| RSVP with capacity and deadline | Implemented | Concurrency-safe (row lock), tested with 8 parallel requests. |
| Optimistic concurrency (ETag / If-Match) | Implemented | |
| Automatic ACTIVE/COMPLETED by time | Not implemented | Transitions are manual; no scheduler yet. |
| Recurring events, multi-session agenda | Not implemented | |
| Attendance (actual presence) | Not implemented | RSVP is kept separate so it can be added. |
| Reminders, notifications, calendar publication | Not implemented | |
| Food and finance capabilities | Flag only | Stored on the event; no behaviour until those modules exist. |

## Booking module

| Area | Status | Notes |
|---|---|---|
| Resources (room, equipment, other) | Implemented | Office manager only. |
| Bookings with collision safety | Implemented | GiST exclusion constraint; 6 parallel requests → exactly one wins. |
| Cancel, reschedule | Implemented | Owner or office manager. |
| Administrative blocks | Implemented | Refuse to overwrite existing bookings. |
| Availability search | Implemented | By period, type, minimum capacity. |
| Rules: capacity, max duration, horizon, past bookings | Implemented | Horizon configurable per organization. |
| Linking to events, cancel cascade | Implemented | Event cancellation cancels its bookings in the same transaction. |
| Operating hours, recurring bookings | Not implemented | |
| External calendar mode, Google Calendar, mock calendar | Not implemented | Statuses for external confirmation are deliberately absent until the adapter exists. |

## Not started

Food Orders, Finance & Approvals, AI agent service and RAG, n8n automation,
Telegram bot and Mini App, React frontend, Kubernetes/Helm, CI pipeline,
observability.

## Known limitations and debt

- Offset pagination; switch to keyset for large audit logs.
- `GET /organizations/current/members` is visible to every member (names, emails).
- Signup reveals whether an email is registered (409).
- `starlette.testclient` warns that `httpx` support is deprecated; tests still pass.
