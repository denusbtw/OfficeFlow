# OfficeFlow As-Is Architecture

**Baseline Commit:** `cb59e7813165b5b5b93f422aae2f6a71c83a42c8` (`reengineering/v1-production-readiness`)  
**Canonical Filenames:** Maintained identically at `audit/AS_IS_ARCHITECTURE.md` and `audit/ARCHITECTURE_AS_IS.md`.

---

## 1. Architectural Style & Container Boundaries

OfficeFlow is implemented as a **two-service modular monolith + separate AI service** backed by PostgreSQL 16 (with `pgvector`), an optional n8n workflow engine, a React/TypeScript SPA + Telegram Mini App, and Prometheus/Grafana observability.

| Container / Process | Runtime | Exposed Surface | Data Store | Responsibility |
|---|---|---|---|---|
| `platform-api` | FastAPI + Uvicorn (Python >=3.12) | `/api/v1/*`, `/healthz`, `/readyz`, `/metrics` | `officeflow` DB | Auth, RBAC, tenancy, module registry, Events, Booking, Food, Finance, webhooks/Telegram/API token management |
| `platform-worker` | Python loop (`app/worker.py`) | `/metrics` (internal) | `officeflow` DB | Transactional outbox dispatch (`FOR UPDATE SKIP LOCKED`), scheduled jobs (`scheduler.py`), webhook/email/Telegram/calendar sync delivery |
| `ai-agent` | FastAPI + LangGraph (Python >=3.12) | `/ai/v1/*`, `/healthz`, `/readyz`, `/metrics` | `officeflow_ai` DB | Knowledge document ingestion/versioning, hybrid vector+FTS RAG, workplace agent planner with human confirmation |
| `web` | Nginx serving Vite SPA + Mini App | `/` (SPA), `/mini` (Telegram Mini App), proxies `/api/v1`, `/ai/v1` | Stateless | Employee & admin UI, role-aware navigation, AI confirmation UX |
| `n8n` (optional profile) | n8n | Webhook triggers & scheduled polls | `n8n` DB | Externalized workflow glue (5 JSON workflows) |
| `postgres` | `pgvector/pgvector:pg16` | Internal 5432 | Persistent volume | Houses isolated `officeflow`, `officeflow_ai`, and `n8n` databases with separate DB roles |
| `prometheus` & `grafana` (optional) | Prom 3.x / Grafana 13.x | Internal 9090 / 3000 | Local TSDB | Metrics scraping, 8 alert rules, 3 dashboards (no Alertmanager) |

---

## 2. Database & Multi-Tenant Isolation Model

- **Database-level separation:** `infrastructure/compose/postgres-init/10-n8n-database.sh` and `20-ai-database.sh` create dedicated DB roles (`officeflow_ai`, `n8n`) denied `CONNECT` on the main `officeflow` business database.
- **Tenant isolation inside `officeflow`:** Shared schema with mandatory `organization_id` column on every tenant table and composite `(organization_id, id)` unique/foreign-key constraints (`ADR-0002`). **PostgreSQL Row-Level Security (RLS) is NOT enabled**; isolation relies on SQLAlchemy query filters and composite FKs.
- **Schema layout:**
  - `identity` (7 tables): users, sessions, API tokens, Telegram links.
  - `core` (8 tables): organizations, departments, memberships, role assignments, invitations, module configs, idempotency keys, notifications.
  - `audit` (1 table): append-only `audit_events`.
  - `integration` (9 tables): outbox events/deliveries, scheduled jobs, webhook subscriptions/deliveries, email messages, Telegram updates/destinations/messages.
  - `events` (6 tables), `booking` (6 tables), `food` (8 tables), `finance` (8 tables).
  - `officeflow_ai`: `knowledge` (3 tables), `ai` (5 tables), `public` (LangGraph checkpoint tables).

---

## 3. Authentication, RBAC & Secret Management

- **Browser auth (`app/core/api_auth.py`, `app/core/security.py`):** Argon2id password hashing, opaque 256-bit session tokens stored as SHA-256 digests in `identity.sessions`, HttpOnly `of_session` cookie + double-submit `of_csrf` cookie echoed via `X-CSRF-Token`. Account lockout after repeated failed logins (`login_max_failures`).
- **API tokens (`app/core/api_tokens.py`):** Organization-scoped service accounts (`Membership.kind == 'SERVICE'`) with per-minute rate limiting (`api_token_rate_limit_per_minute = 120`) and secret rotation.
- **RBAC (`app/core/permissions.py`, `app/core/context.py`):** 6 fixed roles (`org_admin`, `department_manager`, `event_organizer`, `office_manager`, `finance_approver`, `employee`) mapped to a static `Perm(StrEnum)`. Roles can be organization-wide (`department_id IS NULL`) or department-scoped (`DEPARTMENT_SCOPED_ROLES`).
- **Secret encryption (`app/core/crypto.py`):** AES-256-GCM keyring (`OFFICEFLOW_SECRETS_KEYS`, format `enc:v1:<kid>:<base64>`), with row-bound AAD. Required in non-dev environments (`config.py:90-91`).

### Verified Auth/RBAC/Security Weaknesses
1. **No atomic offboarding:** Deactivating a membership (`api_org.py:344-347`) only toggles `Membership.status = 'DEACTIVATED'`; it does not revoke browser sessions, unlink Telegram accounts, transfer/cancel pending approvals, release upcoming bookings, or drop open food orders.
2. **Last-admin guard flaw (`api_org.py:291-297`):** `_admin_count()` omits `RoleAssignment.department_id.is_(None)`, risking false positives if a department-scoped admin assignment exists.
3. **Secret re-encryption omission (`core/jobs.py:92-113`):** `secrets.reencrypt` only processes `WebhookSubscription`, completely ignoring `booking.CalendarConnection.credentials`.
4. **Signup email enumeration:** `api_auth.py` returns a distinct conflict when an email is already registered (acknowledged in `docs/release-readiness.md:138`).
5. **Global member directory visibility:** Any member can list all organization members without privacy filtering.

---

## 4. Transactional Outbox, Jobs & Integrations

- **Outbox (`app/core/outbox.py`):** Business mutations write `OutboxEvent` and per-consumer `OutboxDelivery` rows inside the same PostgreSQL transaction. `platform-worker` claims due deliveries via `SELECT ... FOR UPDATE SKIP LOCKED`, retries with exponential backoff, and transitions exhausted rows to `DEAD` (inspectable and replayable via `/api/v1/outbox`).
- **Outbound Webhooks (`app/core/webhooks.py`):** Signed with HMAC-SHA256, 24h dual-secret rotation grace window, SSRF DNS/IP check blocking non-global/multicast IPs (unless `webhook_allow_private_networks` or explicit `webhook_internal_targets`), `MAX_ATTEMPTS = 8`, HTTP timeout `5.0s` (`config.py:46`).
- **n8n Workflows (`automation/n8n/workflows/*.json`):** 5 JSON workflows (`approval-reminder`, `event-announcement`, `food-deadline-reminder`, `integration-failure-digest`, `vendor-order-preparation`).
- **Calendar Sync (`app/modules/booking/sync.py`, `providers.py`):** Supports `INTERNAL`, `MIRROR`, and `EXTERNAL` modes with mock and Google Calendar providers; creates `CalendarSyncIssue` rows on conflict/failure.

### Verified Integration Weaknesses
1. **5s webhook timeout vs 68s n8n synchronous retry chain:** `event-announcement.json` and `vendor-order-preparation.json` use `responseMode: "responseNode"` after 2 sequential HTTP/email nodes configured with `maxTries=3`, `timeout=10000ms`, `waitBetweenTries=2000-5000ms` (up to 68s). OfficeFlow's 5s timeout triggers retries and duplicate external posts/emails.
2. **Row lock held across outbound HTTP:** `webhooks.py:352-390` holds the PostgreSQL `FOR UPDATE` row lock across the entire HTTP request lifecycle.
3. **Unverified external providers:** Google Calendar, live Telegram Bot API, and production SMTP have never been verified against real external endpoints.

---

## 5. Domain Modules (As-Is)

- **Events (`app/modules/events/`):** Templates, 8-state lifecycle (`DRAFT -> PENDING_APPROVAL -> APPROVED/REJECTED -> SCHEDULED -> ACTIVE -> COMPLETED/CANCELLED`), capacity-checked RSVP, recurring series + exceptions, attendance tracking, agenda sessions. Limitations: cannot change recurrence frequency in place; no "this and following" series edit.
- **Booking (`app/modules/booking/`):** Resources (`ROOM`, `EQUIPMENT`, `OTHER`), PostgreSQL GiST `ExcludeConstraint` (`ex_bookings_no_overlap`) over `(resource_id, period)` for active statuses (`CONFIRMED`, `PENDING_EXTERNAL`, `SYNC_ERROR`), calendar sync. Limitations: no recurring booking series; calendar credentials skipped by key rotation.
- **Food (`app/modules/food/`):** Vendors, menu items (snapshotted price on order line), group sessions (`OPEN -> LOCKED -> PENDING_APPROVAL -> READY_FOR_SUBMISSION -> SUBMITTED -> COMPLETED/CANCELLED`), shared items with Hamilton largest-remainder allocation (`allocation.py`), fulfillment groups. **Defects:** live `Vendor.delivery_fee_minor` queried on recompute (`food/service.py:495-498`) instead of frozen per session; direct ORM/private import into `finance` (`food/service.py:247, 799-800, 896-897`).
- **Finance (`app/modules/finance/`):** Categories, multi-step approval policies, delegations, budgets, expense requests (`DRAFT -> PENDING_APPROVAL -> PARTIALLY_APPROVED -> APPROVED -> COMPLETED/REJECTED/CANCELLED`), expense records with overspend tolerance. **Defects:** no tax/VAT breakdown or jurisdiction adapters; no post-`COMPLETED` refund/credit/adjustment entries; no estimated-vs-actual variance report; no admin UI for policies/categories/delegations.

---

## 6. AI & RAG Subsystem (As-Is)

- **Knowledge & RAG (`services/ai-agent/app/ingestion/`, `retrieval/search.py`, `rag.py`):** Upload (PDF/DOCX/MD/TXT, max 2 MB) -> extract -> paragraph chunk (`1200` chars, `150` overlap) -> embed -> store in `knowledge.chunks` with `pgvector` untyped `Vector()` + `simple` PostgreSQL `TSVECTOR`. Retrieval enforces pre-filter ACL (`visible_documents`) across `ORGANIZATION`, `ROLES`, `DEPARTMENTS`, fuses vector cosine distance + FTS via RRF (`RRF_K`), and requires lexical coverage or `min_vector_similarity >= 0.35`.
- **Agent (`services/ai-agent/app/agents/`, `graphs/planner.py`, `tools/catalog.py`):** LangGraph state machine backed by `PostgresSaver`, bounded by a process-wide `BoundedSemaphore` (`llm_max_concurrent_requests=1`). Explicit allowlisted tools forward the caller's `of_session` cookie to `platform-api`; write tools require a reviewable `Action` proposal bound by SHA-256 `proposal_hash` and human confirmation before execution.

### Verified AI/RAG Weaknesses
1. **Zero real-LLM verification:** All 40 tests and 19 evals run on `LLM_PROVIDER=fake` + `EMBEDDING_PROVIDER=fake`.
2. **Model/dimension mismatch with local Ollama:** `config.py:31,40-41` defaults to `qwen2.5:3b-instruct` and `nomic-embed-text` (768d), while the verification host runs `qwen3:4b-instruct` and `mxbai-embed-large:latest` (1024d).
3. **Qwen3 thinking-mode vs JSON-mode conflict:** `providers/llm.py:48-55` passes `format="json"` to `ChatOllama` without disabling reasoning/thinking tokens or stripping `<think>...</think>`, causing `LLMMalformedOutput` or empty JSON responses on Qwen3 models.
4. **Unclosed psycopg connection pool (`checkpoints/saver.py:20-32`):** `get_pool()` creates a singleton `ConnectionPool` never closed on FastAPI lifespan shutdown or CLI exit (triggers pool thread warning in `eval-ai`).
5. **No vector index (IVFFlat/HNSW):** `knowledge.chunks.embedding` is untyped `Vector()` with no ANN index (fine at ~100 employees / small corpus, but lacks scaling documentation and benchmark telemetry).
6. **Hard delete vs retention:** `DELETE /documents/{id}` (`api/knowledge.py:248`) hard-deletes document, versions, and chunks immediately with no soft-archive audit trail or citation preservation for past AI messages.

---

## 7. Frontend, Deployment & Quality Debt (As-Is)

- **Frontend (`apps/web/`):** Hardcoded routes/nav (`App.tsx:62-75`, `AppShell.tsx:15-23`); incomplete Ukrainian localization (`uk.ts` covers navigation/common strings only); missing admin screens for finance policies/categories/delegations; offset pagination only.
- **Deployment & Ops:** Docker Compose is proven locally, but lacks automated backup/restore drill scripts and compose-first production hardening; Helm chart (`infrastructure/kubernetes/helm/officeflow/`) has never been installed on a real cluster; Prometheus has no Alertmanager routing and services emit no OpenTelemetry traces.
- **Type-Safety & CI Debt:** 36 Python modules (24 in `platform-api`, 12 in `ai-agent`) have `ignore_errors = true` in `pyproject.toml`; Playwright E2E suite (11 scenarios) is absent from `.github/workflows/`.
