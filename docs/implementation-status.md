# Implementation status

Last verified: 2026-12-12 (slice 13). Platform: `make test` (215 passed),
`make lint` (clean), migrations unchanged (0001–0012). AI service
(`services/ai-agent`, ADR-0017): `make test-ai` (34 passed, PostgreSQL 16 +
pgvector 1.0 in Docker), eval suite (9 knowledge + 10 agent cases, all passed
**with the deterministic test implementation**, not a model), AI migration 0001
upgrade → downgrade → upgrade and `alembic check` clean.

**Slice 13 end-to-end runs** (`services/ai-agent/scripts/e2e_platform.py`), twice:
(1) both services as local uvicorn processes on real PostgreSQL databases,
(2) in Docker Compose (pgvector postgres image, migrate, platform-api, ai-migrate,
ai-agent; images built in a temporary context with the sandbox CA). Steps:
organization, organizer and finance approver via invitations, rooms, vendor and
menu, expense category → AI service refuses a POST without CSRF (verified by the
platform) → policy upload and a cited answer → plan request without date asks for
details → follow-up produces a proposal; no event exists before confirmation →
confirm → the platform shows a PENDING_APPROVAL event, a CONFIRMED booking, an
OPEN food session linked to the event, and a PENDING_APPROVAL expense request of
3650.00 UAH (180.00 × 20 + 50.00 delivery) → a second confirm gets 409. In
compose the AI role was denied CONNECT to the business database.

**Not verified:** any real LLM or embedding model (Ollama registry unreachable
from the sandbox). Ollama/OpenAI-compatible adapters are wired but untested;
answer quality numbers do not exist yet. Run `make eval-ai` with
`LLM_PROVIDER=ollama` on the GPU host to get them.

Fixed in slice 13: compose used `${N8N_DB_PASSWORD:?}` / `${N8N_ENCRYPTION_KEY:?}`
in the profiled n8n service, which made `docker compose up` fail when those were
unset even without the `automation` profile (slice-12 regression).

Earlier verification (slice 12): `make test-n8n` (23 passed), `make e2e-n8n`
(passed, real n8n 3.5.6 image). Slices 9 (series, attendance, agenda), 10 (calendar
sync) and 11 (Telegram) are verified by API tests against PostgreSQL only; they
were not exercised in the live/compose runs. The Google Calendar adapter and the
Telegram Bot API client are tested only against fake HTTP transports, never
against Google or Telegram.
(Correction: the slice-8 report said 163 tests; the real count after slice 8 was 162.)

**Docker Compose run (slice 8)** with the current code: image built from
`services/platform-api/Dockerfile` (CA added only in a temporary build context
because of the sandbox proxy), `docker compose up` with postgres, migrate (0001→0007,
later 0008), platform-api (healthy), **two** outbox-worker replicas and a webhook
receiver container. The slice-7 smoke ran inside compose with the same results as
below (auth, token calls without CSRF, food autoclose, ACTIVE by scheduler, reminder,
webhooks signed and delivered once, 429 rate limit, rotation, revoke). Then the
image was rebuilt with slice 8 and services recreated: migration 0008 applied, the
`secrets.reencrypt` job encrypted the subscription created by the old code, and
new deliveries still verified against the original secret. No 500s, no errors in
worker logs. A compose override was used for the smoke (different API port, no
host port for postgres, local webhook flags on API and worker, receiver service).

**Live run (slice 7)**, as real processes, not Docker: PostgreSQL 16, `uvicorn`
API, **two** worker replicas, a local HTTP webhook receiver
(`scripts/webhook_receiver.py`, verifies signatures). Steps that were actually executed
(`scripts/smoke_setup.py` + manual checks):
signup → login → organization → CSRF refusal without header → webhook
subscription + ping → API token → event created, invited and published **with
the token** (no cookie, no CSRF, no org header) → RSVP → people-only and
scope-denied calls refused (401/403) → food session with an order and an empty
one → after the deadline the worker locked the first and cancelled the second →
event moved SCHEDULED → ACTIVE → COMPLETED by the scheduler → reminder sent
(in-app + webhook) → receiver stopped: deliveries retried with
`Connection refused`, receiver restarted: delivered on the next attempt →
rate limit (5/min in the smoke config) returned 429 with `Retry-After` →
rotation with and without grace period → revoke → 401. Every received webhook had
a valid signature and a unique `webhook-id` (no double send with two workers);
each job ran once per interval across both replicas; no errors in API or worker
logs; workers stopped cleanly on SIGTERM.
Not run: Docker/compose images for slices 3–7 (last image run was slice 2), real
external webhook endpoints, real n8n.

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
| Webhook secrets at rest | Implemented | AES-256-GCM with an app keyring (`OFFICEFLOW_SECRETS_KEYS`), row-bound AAD, key rotation via `secrets.reencrypt` job. Required outside development. No external KMS. ADR-0012. |
| API tokens / service accounts | Implemented | Org admin issues `oft_` bearer tokens (SHA-256 stored, shown once, 1–365 days, max 20 active). Scopes ⊆ creator's org-wide permissions; admin, role, module, webhook, token and approval permissions are never grantable. Organization fixed by the token; no CSRF. Service account = password-less user + SERVICE membership, hidden from member lists and invitations. ADR-0011. |
| Token rotation | Implemented | `POST /api-tokens/{id}/rotate`: new secret, same service account and scopes; old secret valid for `grace_hours` (0–168, default 24). |
| Per-token rate limit | Implemented | Fixed one-minute window in PostgreSQL (shared by all replicas), `OFFICEFLOW_API_TOKEN_RATE_LIMIT_PER_MINUTE` (120); 429 + `Retry-After`. Up to 2× burst across a window boundary. People (cookie sessions) are not rate-limited. |
| Token IP allow-list | Not implemented | |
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
| Recurring series | Implemented | DAILY/WEEKLY(+weekdays)/MONTHLY, interval, count/until, IANA time zone with wall-clock time kept across DST (gap → shifted forward, overlap → first instant). Occurrences are real events, identity = local date; materialized 180 days ahead, extended hourly by a job. Single-occurrence edit/cancel = exception. Series edits (content, time of day, duration, end) apply only to future DRAFT/REJECTED/SCHEDULED non-exception occurrences; ACTIVE/COMPLETED/CANCELLED never change. Changing frequency/weekdays is not supported (end the series, create a new one); no "this and following" split. ADR-0013. |
| Attendance | Implemented | Separate from RSVP: self check-in (30 min before start until end, LATE after 15 min), organizer marking PRESENT/LATE/ABSENT/EXCUSED for ACTIVE/COMPLETED events, report with RSVP counts and no-shows. |
| Multi-session agenda | Implemented | Sessions inside an event's period; no own lifecycle/RSVP. Editing the event period does not re-validate existing sessions. |
| Automatic ACTIVE/COMPLETED by time | Implemented | Job every minute; org setting `auto_lifecycle` (default on). Manual transitions still work. |
| Notifications on publish/cancel | Implemented | In-app, to invited/accepted/tentative participants. |
| Reminders | Implemented | In-app + webhook, once per event, `reminder_hours_before` (default 24, 0 = off) to ACCEPTED/TENTATIVE. Job runs every minute; an event published less than a minute before its start gets none. |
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
| External calendar mode | Implemented | ADR-0014. `PENDING_EXTERNAL → CONFIRMED / REJECTED / SYNC_ERROR`; a local insert is never shown as confirmed. |
| Mock calendar provider | Implemented | DB-backed, shared by API and workers; sync tokens, expiry, outages, auto-decline; control endpoints. |
| Google Calendar adapter | Implemented, **not run against Google** | Service-account JWT, events insert/update/delete/list, 410 → full resync, rate-limit 403 transient. Needs real credentials. |
| Bidirectional sync | Implemented | Push = state-based outbox consumer, deterministic event ids; pull job every minute, etag echo skip, conflicts → issue list. Polling only, no provider push channels. |
| Sync issue review, retry | Implemented | `/calendar-sync-issues`, `POST /bookings/{id}/retry-sync`, owner notifications. |
| ICS export | Implemented | Single booking and resource feed. |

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

## Telegram (ADR-0015)

| Feature | Status | Notes |
|---|---|---|
| Account linking | Implemented | One-time deep-link code, claim in bot, confirmation in the web session; unique both ways; unlink web or `/unlink`. |
| Mini App sign-in | Implemented (backend) | Server-side initData HMAC, freshness, single use; cookie session for the linked user. |
| Bot webhook | Implemented | Secret-token header, update de-duplication, commands `/start`, `/unlink`, `/notifications_on|off`; groups: `/connect` only. |
| Direct notifications | Implemented | Same recipients as in-app notifications; members only; opt-out. |
| Group announcements | Implemented | Admin-approved chats, group-safe renderers only (org-wide events). |
| Sender | Implemented | Queue with retry, 429 `retry_after`, blocked bot detection; mock mode. |
| Mini App frontend | Not implemented | Planned with the web frontend (slice 14). |
| Live Telegram run | Not done | Needs a bot token and a public HTTPS endpoint. |

## Automation and e-mail (ADR-0016)

| Feature | Status | Notes |
|---|---|---|
| n8n workflows (5) | Implemented | Event announcement, vendor order hand-off, failure digest, approval reminder, food deadline reminder. |
| Webhook signature + dedupe in n8n | Implemented, run in real n8n | Event-announcement flow executed in `n8nio/n8n:3.5.6` against mocks. Other four: imported, not executed. |
| n8n in compose | Implemented | Profile `automation`, own database and role (no CONNECT on business DB, verified), UI on localhost. |
| Internal webhook target | Implemented | Operator setting `OFFICEFLOW_WEBHOOK_INTERNAL_TARGETS`. |
| n8n licence review | Documented | `docs/n8n-licensing.md`; SaaS use needs clarification with n8n. |
| E-mail notifications | Implemented | Same recipients as in-app, opt-out, retry/dead-letter. Fake SMTP in tests; no real server run. |
| Invitation e-mails | Implemented | Body encrypted at rest, wiped after send. |
| Multi-organization n8n | Not implemented | One organization per workflow set. |

## Not started

AI agent service and RAG, React frontend and Mini App UI,
Kubernetes/Helm, CI pipeline, observability.

## Known limitations and debt

- Offset pagination; switch to keyset for large audit logs.
- `GET /organizations/current/members` is visible to every member (names, emails).
- Signup reveals whether an email is registered (409).
- `starlette.testclient` warns that `httpx` support is deprecated; tests still pass.
