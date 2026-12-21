# OfficeFlow Known Defects Register (Baseline Commit `cb59e781`)

**Total Verified Defects:** 68 (16 P0 Critical/Blocker, 31 P1 High, 21 P2 Medium)  
**Scope:** Full-stack audit of `services/platform-api`, `services/ai-agent`, `apps/web`, `automation/n8n`, `infrastructure/`, and `.github/workflows/`.

Severity definitions:
- **P0 (Blocker):** Data corruption, security/RBAC bypass, broken production runtime (real Ollama, key rotation, webhook duplication), or missing mandatory production workflow.
- **P1 (High):** Modularity violation blocking extensibility, functional gaps in core domains (Finance tax/adjustments, offboarding cascades, RAG lifecycle), or unverified CI/DR gates.
- **P2 (Medium):** UX gaps, localization completeness, type-safety debt, observability/ergonomics polish.

---

## 1. Core Platform & Module Extensibility SDK (D-001 to D-009)

| ID | Sev | Location (`file:line`) | Summary | Root Cause | Planned Fix |
|---|---|---|---|---|---|
| D-001 | P0 | `services/platform-api/app/core/modules.py:28-54` | `ModuleSpec` lacks lifecycle hooks (`on_enable`, `on_disable`, `on_uninstall`), UI manifest metadata, and health/metrics/secret-rotation hooks | Initial slice-1 registry only declared `router_factory`, `permissions`, `depends_on`, `settings_model`, `business_events` | Extend `ModuleSpec` into a full Module SDK (ADR-0021) with lifecycle hooks, dynamic permissions, metric providers, secret-field rotators, AI tool descriptors, and frontend nav manifest |
| D-002 | P1 | `services/platform-api/app/core/observability.py:112` | Core observability executes raw SQL against `booking.calendar_sync_issues` | Hardcoded domain table query inside `core/observability.py` | Replace with a Core metric-hook registry where `booking` (and any future module) registers its own gauge SQL/callback |
| D-003 | P1 | `services/platform-api/app/core/permissions.py:16-106` | All domain permissions are hardcoded inside Core `Perm(StrEnum)` and `ROLE_PERMISSIONS` | Static enum prevents external/custom modules (e.g., `inventory`) from declaring permissions without editing Core | Support dynamic permission registration via `ModuleSpec.permissions` with role-grant bindings |
| D-004 | P1 | `services/platform-api/app/core/telegram.py:627` | `DEFAULT_GROUP_EVENTS` hardcodes `events.event_published` and `events.event_cancelled` in Core | Core directly embeds Events module event names | Read default group notification events from module registry declarations |
| D-005 | P1 | `services/platform-api/app/db_models.py:11-14` | Static imports of all 4 domain `models.py` in `db_models.py` | Manual list breaks plug-and-play module addition | Auto-discover module model packages from registered `ModuleSpec` / entry points |
| D-006 | P1 | `services/platform-api/app/core/api_platform.py` | No `/api/v1/modules/manifest` endpoint advertising enabled modules, UI routes, icons, permissions, and AI tool schemas | Frontend and AI service hardcode routes and tools | Expose tenant-scoped module manifest endpoint driven by `ModuleSpec` |
| D-007 | P1 | `services/platform-api/app/core/models.py:224-239` | `ModuleConfiguration` only stores boolean `enabled` + JSON `settings`; no lifecycle state (`INSTALLED`, `ENABLED`, `DISABLED`, `ARCHIVED`) or schema version | Missing formal module lifecycle state machine | Add lifecycle status column, timestamps, and guarded transitions (ADR-0021) |
| D-008 | P2 | `services/platform-api/pyproject.toml:61-87` | 24 platform-api modules have `ignore_errors = true` in `mypy` | Deferred typing debt from slice 15 ratchet | Burn down mypy ignores across core and domain modules; tighten CI check |
| D-009 | P2 | `services/platform-api/app/core/models.py:260` | `IdempotencyRecord` cleanup relies solely on hourly job; no payload-hash mismatch audit telemetry | Basic key storage without metrics on replay vs conflict | Emit Prometheus counters for idempotency hits/conflicts and add index coverage |

---

## 2. Security, Tenancy, Offboarding & RBAC (D-010 to D-019)

| ID | Sev | Location (`file:line`) | Summary | Root Cause | Planned Fix |
|---|---|---|---|---|---|
| D-010 | P0 | `services/platform-api/app/core/api_org.py:344-347` | No atomic employee offboarding workflow | Deactivating a membership only flips `Membership.status = 'DEACTIVATED'`, leaving active sessions, Telegram links, pending finance approvals, upcoming bookings, and open food orders intact | Implement atomic `POST /organizations/current/members/{id}/offboard` orchestrating session revocation, Telegram unlinking, delegation/approval reassignment, booking/food/event cleanup via outbox + synchronous core revocation (ADR-0022) |
| D-011 | P0 | `services/platform-api/app/core/api_org.py:291-297` | Last-admin guard `_admin_count()` fails to filter `RoleAssignment.department_id.is_(None)` | Query counts any `role == ORG_ADMIN` row regardless of department scope | Restrict `_admin_count()` to `RoleAssignment.department_id.is_(None)` and forbid department-scoped `ORG_ADMIN` assignments in `_validate_assignments()` |
| D-012 | P0 | `services/platform-api/app/core/jobs.py:92-113` | `secrets.reencrypt` omits `booking.CalendarConnection.credentials` | Job only queries `WebhookSubscription`; calendar credentials (`booking/calendar_admin.py:98`) remain encrypted under retired key IDs and break on key removal | Introduce a Core secret-reencryption registry; register both `WebhookSubscription` and `CalendarConnection` rotators |
| D-013 | P1 | `services/platform-api/app/core/api_auth.py:38-58` | Public signup reveals whether an email is already registered | Returns explicit 409 conflict on duplicate email (`docs/release-readiness.md:138`) | Normalize signup response or gate open signup behind org invitation / generic verification flow |
| D-014 | P1 | `services/platform-api/app/core/api_org.py:220-260` | Full member directory (emails, roles, statuses) visible to every employee | No privacy projection for non-admin callers | Scope non-admin member directory projection to active display name + department, hiding admin metadata/deactivated accounts |
| D-015 | P1 | `services/platform-api/app/core/api_tokens.py:56-120` | Service-account API tokens are not automatically revoked when owning service membership is deactivated | Membership deactivation does not cascade to `identity.api_tokens` | Revoke all active `ApiToken` rows when a service membership is deactivated/offboarded |
| D-016 | P1 | `services/platform-api/app/core/db.py` | Multi-tenant isolation lacks PostgreSQL Row-Level Security (RLS) defense-in-depth | ADR-0002 deferred RLS; a single missing `.where(organization_id == ...)` filter could leak cross-tenant data | Document RLS readiness and enforce tenant-context session variable + automated isolation tests on every new query |
| D-017 | P1 | `services/platform-api/app/core/api_auth.py:83-105` | Login lockout is per-user only; no IP/route rate limiting against credential stuffing or password spraying | No brute-force throttling middleware on `/auth/login` or `/auth/signup` | Add sliding-window rate limiter on auth endpoints backed by PostgreSQL or in-process token bucket with proxy headers |
| D-018 | P2 | `services/platform-api/app/core/crypto.py:71-74` | Silent fallback to plaintext storage when `OFFICEFLOW_SECRETS_KEYS` is unset in `development` | `encrypt()` returns `plain` without warning log if keyring empty | Emit explicit startup warning in dev and keep hard fail-fast outside dev/test |
| D-019 | P2 | `services/platform-api/app/core/models.py:189-215` | `Invitation` expiry is checked at acceptance time only; expired invitations stay `status='PENDING'` indefinitely in DB and UI | No `EXPIRED` status transition or periodic expiry sweep | Mark expired invitations cleanly in queries/UI and sweep stale pending invitations in `core.cleanup` |

---

## 3. Events Module (D-020 to D-025)

| ID | Sev | Location (`file:line`) | Summary | Root Cause | Planned Fix |
|---|---|---|---|---|---|
| D-020 | P1 | `services/platform-api/app/modules/events/series.py` | Recurring series cannot change frequency in place or perform "this and following" updates | Only single-occurrence detached edits or full-series end are implemented (`docs/release-readiness.md:139`) | Add split-series ("this and following") mutation preserving historical occurrences and attendance |
| D-021 | P1 | `services/platform-api/app/modules/events/recurrence.py` | DST spring-forward / fall-back edge cases for wall-clock recurring series lack explicit ambiguity/non-existent time policy tests | Local wall-clock expansion across Europe/Kyiv DST transitions can shift UTC offset or fold silently | Pin IANA timezone expansion policy (`zoneinfo`, fold=0, gap shift forward) with dedicated DST unit tests |
| D-022 | P1 | `services/platform-api/app/modules/events/service.py` | Event cancellation cascades to `booking` and `finance` via outbox asynchronously, creating brief window where linked bookings/requests remain active if worker is paused | Async eventual cascade without synchronous lock/status guard on event cancel | Document explicit async SLA + guard booking/finance mutations against cancelled parent events |
| D-023 | P2 | `services/platform-api/app/modules/events/models.py:169` | No waitlist promotion when an `ACCEPTED` participant changes RSVP to `DECLINED` on a capacity-capped event | Waitlist state not modeled in `RSVP_STATUSES` | Add optional waitlist or explicit capacity-freed notification event |
| D-024 | P2 | `services/platform-api/app/modules/events/router.py` | Offset pagination only on `/events` list | Standard `limit`/`offset` degrades and skips rows under concurrent writes | Add keyset/cursor pagination option alongside backwards-compatible offset |
| D-025 | P2 | `services/platform-api/app/modules/events/models.py:89` | `SCHEDULED -> ACTIVE -> COMPLETED` transitions rely on scheduler/manual calls without grace-period auto-completion guard for long-running events | Basic time-based sweep | Add configurable completion grace window and audit attribution for system transitions |

---

## 4. Booking & Calendar Sync Module (D-026 to D-031)

| ID | Sev | Location (`file:line`) | Summary | Root Cause | Planned Fix |
|---|---|---|---|---|---|
| D-026 | P0 | `services/platform-api/app/modules/booking/calendar_admin.py:98` | `CalendarConnection.credentials` encrypted with AES-GCM but excluded from `secrets.reencrypt` | No module secret-rotation hook in Core (linked to D-012) | Register `CalendarConnection` with Core secret re-encryption job and add rotation test |
| D-027 | P1 | `services/platform-api/app/modules/booking/service.py:156` | Direct cross-module Python import `from app.modules.events import service as events` + cross-schema FK `booking.bookings -> events.events` (`booking/models.py:88-92`) | Tight coupling between peer modules | Route event validation through Core cross-module reference/facade contract; document FK migration path |
| D-028 | P1 | `services/platform-api/app/modules/booking/sync.py` & `providers.py` | Real Google Calendar API path has never been verified against live Google API; quota/429 backoff and token refresh edge cases only mock-tested | Mock provider used in all tests | Add deterministic HTTP-transport integration tests simulating 429/503/token-expiry and staging verification checklist |
| D-029 | P1 | `services/platform-api/app/modules/booking/service.py` | No bulk/recurring booking creation tied to recurring `EventSeries` | Bookings are single-slot only | Add batch slot-availability check and atomic/partial series booking helper with conflict report |
| D-030 | P2 | `services/platform-api/app/modules/booking/models.py:104-110` | `SYNC_ERROR` bookings retain the GiST exclusion lock indefinitely until manually resolved/cancelled | Intentional safety against double-booking (`models.py:70-71`), but lacks escalation alert or TTL reminder | Add metric/alert for `SYNC_ERROR` bookings older than 24h and one-click resolve/retry action in UI |
| D-031 | P2 | `services/platform-api/app/modules/booking/service.py` | Deactivating a `Resource` does not automatically notify or flag existing future `CONFIRMED` bookings | Resource status toggle only blocks new bookings | Emit `booking.resource_deactivated` event and return count of impacted future bookings |

---

## 5. Food Ordering Module (D-032 to D-037)

| ID | Sev | Location (`file:line`) | Summary | Root Cause | Planned Fix |
|---|---|---|---|---|---|
| D-032 | P0 | `services/platform-api/app/modules/food/service.py:495-498, 691, 795` | Live `Vendor.delivery_fee_minor` is queried on every `compute()` instead of freezing a session-level fee snapshot | Unlike `MenuItem.price_minor` (snapshotted on `OrderLine`), delivery fee is fetched live from `Vendor`, mutating totals and finance requests retroactively if vendor fees change while a session is open/locked | Snapshot `delivery_fee_minor` (and `min_order_minor`) onto `SessionVendor` / `FulfillmentGroup` at session creation/lock; freeze calculations after `LOCKED` |
| D-033 | P0 | `services/platform-api/app/modules/food/service.py:247, 799-800, 896-897` | Direct import of Finance private helpers (`_category`, `_cancel`) and ORM model (`ExpenseRequest`) + cross-schema FK (`food/models.py:149`) | Food bypasses Finance public service API and locks Finance tables directly | Replace with a clean Finance public facade / Core service interface; forbid private cross-module imports via lint/architecture test |
| D-034 | P1 | `services/platform-api/app/modules/food/service.py:275` | Direct import `from app.modules.events import service as events` | Same peer coupling pattern as D-027 | Route event lookup through Core reference validator |
| D-035 | P1 | `services/platform-api/app/modules/food/service.py` | Offboarded/deactivated employee's `OrderLine` and `SharedItemShare` remain counted in `OPEN` food sessions | No offboarding listener in Food module | Subscribe Food to `core.member_offboarded` to drop open-session lines/shares (preserving locked/historical snapshots) |
| D-036 | P2 | `services/platform-api/app/modules/food/service.py:930-937` | CSV export sanitizes leading formula characters on item names only, not vendor/session metadata if added later | Narrow CSV formula-injection guard | Centralize RFC 4180 CSV formula sanitization across all exported cells (`=`, `+`, `-`, `@`, `\t`, `\r`) |
| D-037 | P2 | `services/platform-api/app/modules/food/models.py:176` | No per-participant dietary/allergy note field or vendor cutoff timezone display | Minimal order line schema | Add optional order note with length cap and explicit session timezone metadata |

---

## 6. Finance & Tax Module (D-038 to D-044)

| ID | Sev | Location (`file:line`) | Summary | Root Cause | Planned Fix |
|---|---|---|---|---|---|
| D-038 | P0 | `services/platform-api/app/modules/finance/models.py` & `service.py` | Zero tax/VAT modeling or jurisdiction tax adapter | `ExpenseRequest` and `ExpenseRecord` only store a single gross `amount_minor` + `currency` | Add pluggable tax-jurisdiction adapter (`NONE`, `UA_VAT_20`, `EU_VAT`, `US_SALES_TAX`), storing `net_amount_minor`, `tax_amount_minor`, `tax_rate_bps`, `tax_jurisdiction` on requests/records (ADR-0023) |
| D-039 | P0 | `services/platform-api/app/modules/finance/service.py:911-940` | No post-`COMPLETED` refund, credit note, or adjustment workflow | `ExpenseRecord` only allows `amount_minor > 0` (`finance/models.py:285`) and only while request is `APPROVED`; `COMPLETED` is immutable with no corrective ledger entry | Add append-only `ExpenseAdjustment` / credit-note support (`REFUND`, `CORRECTION`, `TAX_ADJUSTMENT`) with audit trail and budget reconciliation (ADR-0023) |
| D-040 | P1 | `services/platform-api/app/modules/finance/service.py:1045-1109` | Missing estimated-vs-actual variance report (`docs/release-readiness.md:62,136`) | Report endpoints aggregate totals separately without variance calculation or overspend flagging | Add `/finance/reports/variance` returning estimated, actual, adjusted net, variance minor, and variance percentage |
| D-041 | P1 | `services/platform-api/app/modules/finance/service.py:559` | Direct cross-module import `from app.modules.events import service as events` | Peer coupling | Use Core reference contract |
| D-042 | P1 | `services/platform-api/app/modules/finance/service.py` | No active-approver validation when an approver or delegate is offboarded mid-approval | Pending `ApprovalStep` rows can become permanently stuck if the sole eligible approver is deactivated | Re-evaluate pending approval steps on `core.member_offboarded`, revoke delegations, and escalate/notify `FINANCE_MANAGE_POLICIES` |
| D-043 | P1 | `apps/web/src/pages/finance/Finance.tsx` | Finance policies, categories, and delegations have no admin UI screens (`docs/release-readiness.md:135`) | Backend endpoints implemented without matching frontend management tabs | Build Finance Admin UI for Categories, Approval Policies, Delegations, Tax Jurisdiction, and Variance Reports |
| D-044 | P2 | `services/platform-api/app/modules/finance/service.py:998-1035` | Budget utilization sums `APPROVED` + `COMPLETED` requests without accounting for `PENDING_APPROVAL` encumbered pipeline or multi-currency FX warning | Single-currency hard filter with no soft-commitment visibility | Expose `pending_minor`, `committed_minor`, `actual_minor`, and `adjusted_minor` in budget utilization |

---

## 7. AI, RAG & Local Ollama Runtime (D-045 to D-054)

| ID | Sev | Location (`file:line`) | Summary | Root Cause | Planned Fix |
|---|---|---|---|---|---|
| D-045 | P0 | `services/ai-agent/app/providers/llm.py:48-55` | Qwen3 thinking-mode (`<think>...</think>`) conflicts with Ollama `format="json"` | `ChatOllama` is instantiated with `format="json"` and no `reasoning=False` / think-block stripping; `qwen3:4b-instruct` emits reasoning tags or stalls/malforms JSON | Support `think=False` / `reasoning=False` (configurable), strip `<think>...</think>` defensively before JSON parsing, add structured retry on malformed JSON (ADR-0024) |
| D-046 | P0 | `services/ai-agent/app/config.py:31,40-41` | Default models (`qwen2.5:3b-instruct`, `nomic-embed-text`, dim `768`) do not match available local Ollama models (`qwen3:4b-instruct`, `mxbai-embed-large:latest`, dim `1024`) | Defaults chosen before real Ollama host verification | Update defaults/env templates to `qwen3:4b-instruct` + `mxbai-embed-large:latest` (dim `1024`) and validate embedding dimension against live model on startup/readiness |
| D-047 | P0 | `services/ai-agent/app/evaluations/run.py` | Zero baseline evaluation against a real local LLM | All 19 eval cases and 40 unit tests ran only with `LLM_PROVIDER=fake` | Execute real Ollama evaluation suite (`qwen3:4b-instruct` + `mxbai-embed-large:latest`), tune `min_vector_similarity`, and record real metrics |
| D-048 | P0 | `services/ai-agent/app/checkpoints/saver.py:20-32` | `psycopg_pool.ConnectionPool` is never closed on process shutdown | Module-level singleton pool has no `close()` hook in FastAPI `lifespan` or CLI `finally`, triggering thread shutdown warnings and leaking DB connections | Register pool teardown in FastAPI lifespan and `atexit`/CLI teardown; verify zero warnings |
| D-049 | P1 | `services/ai-agent/app/api/knowledge.py:248` | `DELETE /documents/{id}` performs hard cascade delete of document, versions, and chunks | Destroys citation provenance for historical AI messages and bypasses retention/audit expectations | Support soft-archive (`status='ARCHIVED'`) as default delete (excluded from retrieval immediately) plus explicit purge for compliance |
| D-050 | P1 | `services/ai-agent/app/tools/catalog.py:63-263` | Hardcoded static tool catalog prevents new platform modules from exposing AI tools | Static dict `TOOLS` couples `ai-agent` to 4 fixed platform modules | Fetch module-advertised tool metadata from platform manifest (still allowlisted/validated by schema, never arbitrary URLs) |
| D-051 | P1 | `services/ai-agent/app/retrieval/search.py:113-187` | `min_vector_similarity = 0.35` and `RRF_K` never calibrated on real `mxbai-embed-large` embeddings; no pgvector HNSW/IVFFlat index documentation or latency budget | Thresholds tuned only against `HashingTestEmbeddings` | Benchmark and calibrate similarity threshold on real `mxbai-embed-large` embeddings (Ukrainian + English corpus) |
| D-052 | P1 | `services/ai-agent/app/security/access.py` | AI service caches/forwards caller session per request, but lacks explicit defense against prompt injection embedded inside retrieved knowledge chunks | System prompt warns model, but retrieved chunks are not strictly XML/delimiter-fenced with post-generation PII/tool-argument verification | Add delimiter fencing (`<document_chunk>`), injection eval test cases, and strict Pydantic tool-arg validation |
| D-053 | P2 | `services/ai-agent/pyproject.toml:67-81` | 12 core AI modules have `ignore_errors = true` in `mypy` | Deferred typing debt | Eliminate mypy ignores incrementally across AI modules |
| D-054 | P2 | `services/ai-agent/app/models.py:150` | Untyped `Vector()` column prevents creating a standard pgvector HNSW index without expression cast | Chosen to allow mixed dimensions during re-indexing | Document partial expression index strategy `((embedding::vector(1024))) WHERE embedding_dimension = 1024` for scale beyond 10k chunks |

---

## 8. Automation (n8n) & Webhooks (D-055 to D-059)

| ID | Sev | Location (`file:line`) | Summary | Root Cause | Planned Fix |
|---|---|---|---|---|---|
| D-055 | P0 | `automation/n8n/workflows/event-announcement.json`, `vendor-order-preparation.json` vs `services/platform-api/app/core/config.py:46` | **5s webhook timeout vs 68s n8n sync retry chain** | Both webhook workflows use `responseMode: "responseNode"` placed *after* 2 HTTP/email nodes with `timeout=10s`, `maxTries=3`, `waitBetweenTries=2-5s` (up to 68s). OfficeFlow times out at 5s and retries, causing duplicate announcements/emails! | Respond `202 Accepted` immediately after HMAC verification + idempotency check (async ack), OR decouple downstream execution via n8n sub-workflow/queue; add workflow timing & idempotency tests (ADR-0025) |
| D-056 | P0 | `services/platform-api/app/core/webhooks.py:352-390` | PostgreSQL `FOR UPDATE` row lock held during outbound HTTP call | Worker holds DB transaction open for up to `webhook_timeout_seconds` per delivery, starving DB connection pool under slow receivers | Claim batch with lease timestamp (`locked_until` / `IN_FLIGHT`), commit claim, perform HTTP call outside DB transaction, then persist delivery outcome |
| D-057 | P1 | `automation/n8n/workflows/event-announcement.json` & `vendor-order-preparation.json` | No delivery deduplication (`X-OfficeFlow-Delivery-Id` idempotency check) inside n8n workflows | Repeated webhook delivery on transient network blip causes duplicate chat posts / procurement emails | Enforce idempotency key check (via n8n static data or OfficeFlow ack/idempotency endpoint) before external side effects |
| D-058 | P1 | `services/platform-api/app/core/webhooks.py:202-240` | DNS rebinding TOCTOU window between `check_url()` DNS lookup and `httpx` connection | `socket.getaddrinfo()` runs prior to `httpx` opening a separate socket | Pin resolved IP or use custom transport verifying peer IP after connect |
| D-059 | P2 | `automation/n8n/README.md` | n8n credential provisioning and license boundary require manual setup steps without automated smoke verification | Manual onboarding | Add compose-first n8n smoke script and clear non-blocking fallback when n8n profile is disabled |

---

## 9. Frontend & UX (D-060 to D-063)

| ID | Sev | Location (`file:line`) | Summary | Root Cause | Planned Fix |
|---|---|---|---|---|---|
| D-060 | P1 | `apps/web/src/App.tsx:62-75`, `apps/web/src/layout/AppShell.tsx:15-23` | Hardcoded module routes and sidebar nav items | Frontend does not consume backend module manifest | Drive module navigation and generic module landing routes from `/api/v1/modules/manifest` while preserving rich bespoke views for core modules |
| D-061 | P1 | `apps/web/src/i18n/uk.ts` | Incomplete Ukrainian localization (`docs/release-readiness.md:137`) | Only nav and common strings translated; domain pages fall back to English | Complete Ukrainian translations across all pages and add CI i18n key-parity test (`en.ts` vs `uk.ts`) |
| D-062 | P2 | `apps/web/src/pages/admin/Admin.tsx` | Missing offboarding modal/workflow and module lifecycle detail UI | Backend offboarding endpoint did not exist yet | Add Admin Offboarding wizard (showing impacted sessions/bookings/approvals) and module lifecycle controls |
| D-063 | P2 | `apps/web/src/pages/ai/Assistant.tsx` | No latency/streaming progress indicator during real local Ollama inference (which takes 3–15s on 4B model vs 30ms on fake model) | Built only against instant fake LLM | Add clear in-progress state, elapsed/cancellation UX, and friendly timeout/busy recovery messaging |

---

## 10. Infrastructure, Deployment, Monitoring & CI (D-064 to D-068)

| ID | Sev | Location (`file:line`) | Summary | Root Cause | Planned Fix |
|---|---|---|---|---|---|
| D-064 | P0 | `infrastructure/compose/docker-compose.yml` & `scripts/` | No automated backup/restore drill script or verified Compose-first production/DR profile | Backup/restore was run manually once in slice 16; no repeatable script or RPO/RTO verification | Add repeatable `scripts/backup_restore_drill.py` (or `.sh`) covering both `officeflow` and `officeflow_ai` DBs + checksums + API health check (ADR-0025) |
| D-065 | P1 | `.github/workflows/` | Playwright E2E suite (11 scenarios A–K) is NOT run in GitHub Actions CI | Only unit/lint/OpenAPI/Helm lint workflows exist (`platform.yml`, `ai.yml`, `web.yml`, `deploy-config.yml`) | Add E2E CI workflow spinning up Compose stack + running Playwright suite |
| D-066 | P1 | `infrastructure/kubernetes/helm/officeflow/` | Helm chart never installed or smoke-tested on a live Kubernetes cluster (`docs/release-readiness.md:107,124`) | Only `helm lint`/`template`/`kubeconform` verified | Document Compose-first primary deployment for ~100-employee target and clearly mark Helm as staging-cluster-pending with exact cluster smoke checklist |
| D-067 | P2 | `infrastructure/monitoring/prometheus/alerts.yml` | No Alertmanager configuration or notification routing; missing alert for `SYNC_ERROR` aged bookings and Ollama latency/OOM | Prometheus scrapes metrics and evaluates rules without a receiver | Add Alertmanager config template + alerts for Ollama latency/errors, aged sync errors, and offboarding failures |
| D-068 | P2 | `services/platform-api/` & `services/ai-agent/` | No distributed tracing (OpenTelemetry) across `web -> ai-agent -> platform-api -> worker` | Correlation IDs logged in JSON only (`ADR-0019`) | Propagate W3C `traceparent` alongside `X-Request-ID` / `X-Correlation-ID` for end-to-end log/trace correlation |
