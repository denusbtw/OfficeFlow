# Implementation status

Last verified: 2026-12-12 (slice 6). Verification = `make test` (152 passed),
`make lint` (clean), `alembic upgrade → downgrade 0005 → upgrade` and
`alembic check` (no drift). The worker loop (scheduler, webhook sender) was not
run as a process or in Docker in slices 4–5; jobs and the sender are tested by
calling them directly, with an injected clock and a mocked HTTP transport/DNS.
No webhook was sent to a real network endpoint. Docker image built; API and outbox worker ran as
separate containers against PostgreSQL 16: signup → organization → invitation →
expense request → submit → worker delivers "Approval needed" → approve → worker
delivers "Request approved", both deliveries DELIVERED (slice 2; slice 3 was not
re-run in Docker). The compose file itself
was validated with `docker compose config` only (image pulls from ghcr are
blocked in the build environment).

Legend: **Implemented** = code + automated tests. **Partial** = works, with the
stated gaps. **Not implemented** = nothing in the code.

## Platform core

| Area | Status | Notes |
|---|---|---|
| Organizations (create, read, update) | Implemented | Creator becomes `org_admin`. |
| Departments | Implemented | Hierarchy via `parent_id`; no teams entity yet. |
| Memberships, invitations | Partial | Token is returned to the inviter once; **no email delivery**. Invitation is bound to the invited email. |
| Roles and scoped assignments | Implemented | Static role catalog in code; department-scoped `department_manager`. Privilege-escalation and last-admin guards. |
| Platform Operator role | Partial | `is_platform_operator` grants only `GET /platform/jobs`. No API to set it (database only). |
| Finance Approver role | Implemented | `finance.approve`, `finance.view_reports`, `finance.manage_policies`. |
| Session auth (cookie, CSRF, idle and absolute expiry, logout, logout-all) | Implemented | |
| Password hashing | Implemented | Argon2id (argon2-cffi defaults), rehash on login. |
| Login abuse protection | Partial | Per-account lockout after 5 failures for 15 min. No per-IP rate limit; lockout can be abused to lock a victim out. |
| OIDC/SSO | Not implemented | `password_hash` is nullable to allow SSO-only accounts later. |
| Telegram identity | Not implemented | |
| Module registry, per-org enable/settings, API enforcement, dependency checks | Implemented | Contract test registers a demo module. |
| Audit log | Implemented | Same transaction as the change; `GET /audit-events` for admins. |
| Idempotency keys | Implemented | `POST /events`, `POST /bookings`. |
| Transactional outbox | Implemented | Per-consumer deliveries, backoff, DEAD state, replay API, parallel workers (SKIP LOCKED). ADR-0006. |
| In-app notifications | Implemented | First outbox consumer; idempotent; tenant-filtered recipients. |
| Outbound webhooks | Implemented | Org admin CRUD, event-type filter, Standard Webhooks HMAC signature, secret rotation with 24 h overlap, per-endpoint retries/DEAD, delivery log, redeliver, ping, SSRF guard (https only, public IPs only, re-checked per send, no redirects). ADR-0010. |
| Webhook secrets at rest | Partial | Stored in plaintext (needed for HMAC); no KMS/envelope encryption. |
| API tokens / service accounts | Implemented | Org admin issues `oft_` bearer tokens (SHA-256 stored, shown once, 1–365 days, max 20 active). Scopes ⊆ creator's org-wide permissions; admin, role, module, webhook, token and approval permissions are never grantable. Organization fixed by the token; no CSRF. Service account = password-less user + SERVICE membership, hidden from member lists and invitations. ADR-0011. |
| Token rotation, per-token rate limit, IP allow-list | Not implemented | Rotate = create new + revoke old. |
| Email / Telegram delivery | Not implemented | |
| Outbox retention / cleanup | Implemented | Hourly job deletes events older than `OFFICEFLOW_OUTBOX_RETENTION_DAYS` (30) whose deliveries are all DELIVERED; PENDING/DEAD kept. |
| Background job scheduler | Implemented | In the worker; advisory lock per job, state in `integration.scheduled_jobs`, `GET /platform/jobs`. ADR-0009. Fixed intervals, no cron expressions. |
| Session / idempotency / webhook-log retention | Implemented | Hourly `core.cleanup`: sessions 7 days after expiry/revocation, idempotency records after 24 h, finished webhook deliveries after 30 days. Audit log is kept forever. |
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
| Automatic ACTIVE/COMPLETED by time | Implemented | Job every minute; org setting `auto_lifecycle` (default on). Manual transitions still work. |
| Recurring events, multi-session agenda | Not implemented | |
| Attendance (actual presence) | Not implemented | RSVP is kept separate so it can be added. |
| Notifications on publish/cancel | Implemented | In-app, to invited/accepted/tentative participants. |
| Reminders | Implemented | In-app, once per event, `reminder_hours_before` (default 24, 0 = off) to ACCEPTED/TENTATIVE. An event published inside the window gets its reminder on the next run. |
| Calendar publication | Not implemented | |
| Finance capability | Implemented | Expense requests can link to events with the `finance` capability; event cancellation cancels open requests. |
| Food capability | Implemented | Food sessions can link to events with the `food` capability; event cancellation cancels them. |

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

## Finance module

| Area | Status | Notes |
|---|---|---|
| Categories | Implemented | Archive instead of delete. |
| Expense requests (purchase, reimbursement) | Implemented | Integer minor units + ISO currency; ETag/If-Match; Idempotency-Key. |
| Approval policies: thresholds, category, department, priority | Implemented | Fallback: single `org_admin` step. ADR-0007. |
| Multi-stage approval with department scope | Implemented | Steps snapshotted per round. |
| Reject → revise → resubmit, history | Implemented | |
| Cancellation | Implemented | Not after expenses are recorded. |
| Self-approval ban, distinct approvers | Implemented | Configurable per organization. |
| Delegation | Implemented | Time-boxed, revocable, recorded as `on_behalf_of`. |
| Budgets with limits | Implemented | Enforced at final approval under row lock; concurrency-tested. |
| Expense records, overspend guard, duplicate guard | Implemented | `external_ref` unique per tenant. |
| Reports: by category / department / status / event, budget utilization, approval stats | Implemented | Per currency. Period filter on `expected_on`. |
| Estimated vs actual report | Partial | Summary has estimated/approved/actual columns; no variance view. |
| Food-order expenses | Implemented | Finalizing a company-funded food session creates and submits a finance request. |
| Attachments (receipts) | Not implemented | Needs file storage and upload security. |
| Currency conversion | Not implemented | By design; no rates source. |

## Food module

| Area | Status | Notes |
|---|---|---|
| Vendors, menus, availability, dietary labels | Implemented | Office manager manages. |
| Menu modifiers | Not implemented | |
| Sessions: deadline, vendor policy (single/multiple), audience (org/department) | Implemented | |
| Funding: company / employee / mixed allowance | Implemented | Per-person split in the summary. |
| Individual orders: edit and remove before deadline, price snapshot | Implemented | |
| Shared items with weighted, deterministic split | Implemented | Largest remainder, ADR-0008. |
| Per-vendor fulfillment groups | Implemented | Independent submit/confirm/deliver/fail. |
| Vendor threshold and minimum order, explicit drop/keep | Implemented | Affected people are notified on drop. |
| Finance hand-off and decision feedback | Implemented | |
| CSV export per vendor | Implemented | Formula-injection guarded. |
| Simulated vendor adapter | Implemented | Outbox consumer; deterministic `SIM-` reference. |
| Real provider integrations | Not implemented | None claimed. |
| Automatic lock at deadline | Implemented | Job every minute: sessions with orders are locked (same path as manual close), empty ones cancelled. Up to ~1 min lag. |
| Payment collection from employees | Not implemented | Summary shows who owes what. |

## Not started

AI agent service and RAG, n8n automation,
Telegram bot and Mini App, React frontend, Kubernetes/Helm, CI pipeline,
observability.

## Known limitations and debt

- Offset pagination; switch to keyset for large audit logs.
- `GET /organizations/current/members` is visible to every member (names, emails).
- Signup reveals whether an email is registered (409).
- `starlette.testclient` warns that `httpx` support is deprecated; tests still pass.
