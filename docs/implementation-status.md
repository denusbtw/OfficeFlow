# Implementation status

Current verification: `audit/final/FINAL_RELEASE_READINESS.md` (2026-12-22). The notes below record slice 16. Platform `make test` 221 passed (no platform code changed
in slice 16), AI `make test-ai` 40 passed, AI evals pass rate 1.0, n8n checks 23 passed, web 35
passed; typecheck, ESLint, ruff, OpenAPI drift clean. Browser E2E: 11 scenarios
(`tests/e2e`), three consecutive green full runs.
Release assessment against spec section 35: [release-readiness.md](release-readiness.md).
Documentation set (spec 33): [product](product.md), [architecture](architecture.md),
[database](database.md), [security](security.md), [operations](operations.md),
[testing](testing.md), [demo](demo.md), ADRs in `adr/`.

**Slice 16 runs.**
Playwright 1.66 with Chrome against local processes (platform API and worker, AI service with
the test model, a second AI service whose LLM endpoint is unreachable, Vite dev server,
PostgreSQL 16 with pgvector): scenarios A to J from spec 28.4 and K (employee at 390 px). Each
scenario creates its own organization through the API and asserts both the UI and the
resulting server state, including what must not happen. Three product defects found and fixed:
the test model did not count "colleagues"; a requested budget without an amount was silently
dropped (the agent now asks); a failed model call showed the raw server text (the UI now says
the model is unreachable and nothing changed).
Performance (spec 30), `scripts/perf_probe.py`, one API process on 4 vCPU: p95 4.8 to 8.8 ms
sequential and 72 to 121 ms at 10 concurrent clients for the main reads and writes, about 95 to
166 requests per second, zero errors; 50 concurrent bookings of one slot produced exactly one.
AI pipeline overhead with the test model p95 33 ms; real-model latency not measured.
Backup and restore: `pg_dump -Fc` of both databases restored with identical row counts and
revision; the API served the demo login from the restored database.

**Complete Compose stack (after slice 16, 2026-12-12).** Images built from the commit, then one
`docker compose up --wait` with the `observability` and `automation` profiles: PostgreSQL
(pgvector), both migration jobs, platform API, outbox worker, AI service, web (nginx), Prometheus,
Grafana and n8n all healthy; Prometheus scraped API, worker and AI; the AI and n8n database
roles were denied CONNECT to the business database; the web served the CSP and `nosniff`
headers. `make seed` ran twice (second run created nothing). The E2E suite (11 scenarios) passed
three consecutive times through the compose web container, with scenario J's offline-LLM AI
instance as an extra container on the compose network. The perf probe gave p95 77 to 134 ms at
10 concurrent clients inside containers. The only local deviation from the committed compose
file: an override (not committed) that used the prebuilt images and moved PostgreSQL's host port
from 5432, which the sandbox's own PostgreSQL occupies.
**CI workflows, run locally step by step on a clean clone:** all 29 steps that do not need Docker
passed (ruff, format, mypy, contracts, pytest 221/40/23, migration roundtrip, AI evals,
pip-audit, npm ci/lint/generated types/typecheck/test/build/audit, Helm lint/template/kubeconform
for three profiles, guard rails, compose config, promtool, actionlint); the image jobs were
reproduced with `docker build`. **On GitHub** (private repository, 2026-12-12, commit 52e054e): all
four workflows passed, 13 of 13 jobs (platform-api lint/test/audit/image, ai-agent
lint/test/audit/image, web check/image, deploy-config helm/compose-and-monitoring/actionlint). Found and fixed: the Helm steps now pin
`--kube-version 1.31.0`, because helm's built-in default depends on how the binary was built.

**Not verified in slice 16:** everything listed under "Blocking before any production use" in
release-readiness.md.

**Slice 15 runs.**
Observability (ADR-0019): platform, worker and AI service as local processes, Prometheus 3.17 and
Grafana 13.4 in containers; all three scrape targets up, 8 alert rules loaded (promtool OK), the
three provisioned dashboards returned data for every panel; logs are JSON with correlation ids.
Demo data: `make seed` on a freshly migrated database created Atlas Digital (30 people, 6
resources, 3 vendors, policies, budgets, 6 knowledge documents, recurring series, events in
several states, bookings, a group food order, expense requests in pending/approved/partially
approved/rejected/draft) and Borealis Logistics; the second run created nothing. Two seed defects
were business-rule conflicts, fixed in the seed, not in the API: a department manager cannot be
the approver of their own request; HYBRID events need an online URL.
Helm (ADR-0020): `helm lint --strict`, `helm template` and kubeconform (1.31, strict) for local,
staging and production (15/22/24 objects valid); production guard rails reject the fake LLM,
non-Secure cookies, Ingress without TLS and chart-made secrets. The slice-15 images ran under the
chart's pod restrictions with plain Docker (read-only root, uid 10001/101, no capabilities,
writable tmpfs only): migrations, API (`/readyz` ready, staging settings), worker metrics, AI
service, and the web pod with the chart's nginx config (CSP, `/healthz`, `/metrics` not served).
CI: workflows pass actionlint; every step was run locally except the GitHub-hosted actions.

**Not verified in slice 15:** a real Kubernetes install (kind could not start in the sandbox:
kubeadm init failed), ingress routing and NetworkPolicy enforcement in a cluster, the workflows on
GitHub, Alertmanager routing.

**Slice 14 live runs** (`apps/web/scripts/live-smoke.mjs`, Chrome via Playwright),
twice, against the real platform API and AI service as local uvicorn processes on
fresh PostgreSQL databases (AI with the deterministic test model):
(1) Vite dev server with its proxy, (2) the production image (`apps/web/Dockerfile`,
nginx, CSP on) with the upstreams mapped to the local processes. Steps: signup →
organization setup → navigation shows all sections for the owner → dashboard →
department added → room added → room booked and listed in "My bookings" → event
created through the builder and shown as Scheduled → finance page → AI page shows
the test-mode label, a conversation answers (abstains: no documents) through the
proxy with the session cookie → integration status → activity → account → sign out
→ Mini App outside Telegram explains itself. No console errors, no CSP violations.
Three defects found by the live run and fixed: the dashboard showed "No integration
permissions" while queries were still loading; creating an AI conversation failed
silently when the AI database was missing (now a toast); `/platform/jobs` is for
platform operators only, which the Integrations tab now says.

**Not verified in slice 14:** the Mini App inside a real Telegram client (needs a
bot token and a public HTTPS URL; covered by unit tests and the platform's
initData tests), the `web` service in a full `docker compose up` (the image was run
on its own), screen-reader testing, the Ukrainian translation beyond navigation
and common strings.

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
| Password change and reset | Implemented | Change needs the current password and ends the other sessions. Reset by e-mail: single-use link, 30 minutes, only the SHA-256 stored, ends every session. Reset needs `OFFICEFLOW_EMAIL_MODE=smtp`; without e-mail nobody can reset a forgotten password. |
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
| PostgreSQL Row-Level Security | Implemented | Enforced for API requests through the `officeflow_tenant` role (migration 0017, ADR-0002); workers are exempt by design. |
| Rate limiting (general) | Not implemented | Only login lockout and a Content-Length cap. |

## Events module

| Area | Status | Notes |
|---|---|---|
| System templates (10) and organization templates | Implemented | System templates read-only; org templates versioned. |
| Template snapshot on events | Implemented | Later template edits do not change existing events. |
| Lifecycle state machine | Implemented | DRAFT, PENDING_APPROVAL, APPROVED, REJECTED, SCHEDULED, ACTIVE, COMPLETED, CANCELLED; all transitions explicit. |
| Approval with segregation of duties | Implemented | Organizer cannot approve own event; department managers approve only in their department. |
| Org policy "approval for all" | Implemented | Templates cannot weaken it. |
| Visibility (organization / department / invite-only, drafts private) | Implemented | Invisible = 404. A draft that is cancelled stays private. |
| Invitations (users, departments) | Implemented | Idempotent; foreign users rejected. |
| RSVP with capacity and deadline | Implemented | Concurrency-safe (row lock), tested with 8 parallel requests. |
| Optimistic concurrency (ETag / If-Match) | Implemented | |
| Recurring series | Implemented | DAILY/WEEKLY(+weekdays)/MONTHLY, interval, count/until, IANA time zone with wall-clock time kept across DST (gap → shifted forward, overlap → first instant). Occurrences are real events, identity = local date; materialized 180 days ahead, extended hourly by a job. Single-occurrence edit/cancel = exception. Series edits (content, time of day, duration, end) apply only to future non-exception occurrences; ACTIVE/COMPLETED/CANCELLED never change, and approved ones go back for approval. Changing frequency/weekdays is not supported (end the series, create a new one); no "this and following" split. ADR-0013. |
| Attendance | Implemented | Separate from RSVP: self check-in (30 min before start until end, LATE after 15 min), organizer marking PRESENT/LATE/ABSENT/EXCUSED for ACTIVE/COMPLETED events, report with RSVP counts and no-shows. |
| Multi-session agenda | Implemented | Sessions inside an event's period; no own lifecycle/RSVP. They move with the event; a period they no longer fit in is refused. |
| Automatic ACTIVE/COMPLETED by time | Implemented | Job every minute; org setting `auto_lifecycle` (default on). Manual transitions still work. |
| Notifications | Implemented | Publish, change, cancel: to invited/accepted/tentative/waitlisted participants, never about an event that was not published. Late invitations: to the invited person. Submit: to the approvers; approve/reject: to the organizer. |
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
| Linking to events, cancel cascade | Implemented | Event cancellation cancels its bookings and requests in the same transaction; a moved event moves them. |
| Recurring bookings | Implemented | Daily or weekly, up to 52; wall-clock time is kept across DST. All or nothing. |
| Approval, priority, quotas | Implemented | The same on single, recurring and waiting-list bookings. Moving an approved booking to another time asks for approval again. Quota weeks run Monday to Sunday in the organization's time zone. |
| Waiting list | Implemented | First come, first served; the place is offered when a booking is cancelled, moved or released, and when capacity grows. No endpoint to leave the list. |
| Operating hours | Not implemented | |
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
| Estimated vs actual report | Implemented | Summary columns and a variance view with CSV export. |
| Food-order expenses | Implemented | Finalizing a company-funded food session creates and submits a finance request. |
| Attachments (receipts) | Not implemented | Needs file storage and upload security. |
| Vendor invoices | Implemented | Received, approved, paid, reconciled, voided. Paying the invoice of a request records its expense. |
| Payouts and bank reconciliation | Implemented | Entered by hand; the payout keeps the amount it covered. No bank statement import. |
| Currency conversion | Partial | Converts by rates entered by hand; there is no automatic rate source. Requests and budgets stay in one currency. |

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
| Mini App frontend | Implemented | `apps/web/mini.html`: initData sign-in, events + RSVP, food orders, my bookings, assistant. Not run inside Telegram. |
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

## Web frontend (ADR-0018)

| Feature | Status | Notes |
|---|---|---|
| Sign-in, signup, session expiry, organization setup, invitation code | Implemented | Cookie session + CSRF; 401 anywhere shows the expired screen. |
| Permission- and module-aware navigation | Implemented | From `my-access` and `modules`; server still enforces. |
| Role dashboards | Implemented | Employee, HR/organizer, office manager, finance, admin sections from real data only. |
| Events: list, builder, detail, lifecycle, RSVP, invitations, edit | Implemented | Builder steps follow template capabilities and modules; edits use If-Match. |
| Resources: availability, booking, conflict feedback, my bookings, reschedule/cancel, catalog | Implemented | 409 `booking_conflict` has its own message. |
| Food: sessions, menu, my order, shared items, organizer summary and group actions | Implemented | CSV export not linked (needs the org header; download via API). |
| Finance: my requests, approval inbox, all requests, budgets, detail with approval chain, record expense | Implemented | Budgets, policies, categories, delegations, tax and variance screens included. |
| AI assistant: chat, citations, proposal review/confirm/reject, tool activity, knowledge upload | Implemented | Test-model label; unavailable state; model failures (`llm_error`) explained. |
| Administration: organization, departments, members/roles, invitations, modules, audit | Implemented | No invitation list (no API for it). |
| Integration status: webhooks + deliveries, API tokens, calendars + sync issues, Telegram groups, outbox, jobs | Implemented | Secrets shown once. Jobs need a platform operator. |
| Account: profile, language, Telegram linking | Implemented | |
| i18n | Implemented | English and Ukrainian with type-enforced key parity; server-written texts stay English. |
| Image | Implemented | nginx, unprivileged, CSP; compose service `web` on 127.0.0.1:5173. |

## Operations (ADR-0019, ADR-0020)

| Feature | Status | Notes |
|---|---|---|
| Metrics (API, worker, AI), JSON logs, correlation id | Implemented | Route templates as labels; `/metrics` optionally token-protected. |
| Alerts and dashboards | Implemented | 8 rules, 3 dashboards; no Alertmanager routing. |
| Tracing | Not implemented | OpenTelemetry is the next step. |
| Synthetic demo companies | Implemented | `make seed`, through the API, idempotent; see `data/README.md`. |
| Browser E2E (spec 28.4) | Implemented | `tests/e2e`, scenarios A to K, `make e2e`; run by `.github/workflows/e2e.yml`. |
| Performance probe (spec 30) | Implemented | `make perf`; results and objectives in `docs/testing.md`. |
| Backup and restore | Documented, verified locally | `docs/operations.md`. |
| Helm chart + 3 profiles | Partial | Validated statically and by running images under the same restrictions; never installed in a cluster. |
| CI workflows | Partial | actionlint clean, steps reproduced locally; never run on GitHub. Images built, not pushed. |

## Not started

Nothing from the slice plan. Planned follow-ups are listed in
[release-readiness.md](release-readiness.md).

## Known limitations and debt

- Offset pagination; switch to keyset for large audit logs.
- `GET /organizations/current/members` is visible to every member (names, emails).
- Signup reveals whether an email is registered (409).
- mypy ratchet: 24 platform and 12 AI modules still have `ignore_errors` (pre-existing typing debt).
- The AI evaluation run leaves psycopg pool threads that log a warning at exit (cosmetic).
- `starlette.testclient` warns that `httpx` support is deprecated; tests still pass.
