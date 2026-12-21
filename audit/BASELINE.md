# OfficeFlow Baseline Snapshot (Phase Zero)

**Assessment Date:** 2026-12-21  
**Branch:** `reengineering/v1-production-readiness`  
**Baseline Commit SHA:** `cb59e7813165b5b5b93f422aae2f6a71c83a42c8`  
**Tracked Files:** 336 files (3,797,593 bytes; 85,136 lines; see [`REPOSITORY_INVENTORY.json`](REPOSITORY_INVENTORY.json))  
**Production Readiness Verdict:** **Not production-ready** (feature-complete local/demo prototype with fake-LLM verification, module coupling leaks, missing offboarding/tax/adjustment workflows, unclosed AI connection pools, and unhardened n8n/Helm/DR paths).

---

## 1. Technology Stack & Verification Environment

| Layer | Technology / Version | Location |
|---|---|---|
| Core Platform API & Worker | Python >=3.12 (mypy target 3.13), FastAPI, SQLAlchemy 2, Alembic, Pydantic v2, psycopg 3, Argon2id (`argon2-cffi`), AES-256-GCM (`cryptography`) | `services/platform-api/` |
| AI & RAG Service | Python >=3.12, FastAPI, LangGraph (`PostgresSaver`), LangChain Core / `langchain-ollama`, pgvector, pypdf / `python-docx` | `services/ai-agent/` |
| Web Frontend & Telegram Mini App | React + TypeScript, Vite, TanStack Query, React Router, Vitest + MSW, ESLint | `apps/web/` |
| Workflow Automation | n8n (5 JSON workflows + static/harness pytest validation) | `automation/n8n/` |
| Database | PostgreSQL 16 + `pgvector` (`pgvector/pgvector:pg16`), 2 logical databases (`officeflow`, `officeflow_ai`) + optional `n8n` DB | `infrastructure/compose/` |
| Local LLM Runtime (Verification Host) | Ollama at `http://127.0.0.1:11434` (`qwen3:4b-instruct`, `mxbai-embed-large:latest`) — **unused in baseline tests** | Host runtime |
| Test Database (Verification Host) | `postgresql://<user>:<password>@127.0.0.1:55433/postgres` (`pgvector/pgvector:pg16`) | Host runtime |
| Deployment & Observability | Docker Compose (primary dev stack), Kubernetes Helm chart (linted only), Prometheus + Grafana | `infrastructure/` |
| CI | 4 GitHub Actions workflows (`platform.yml`, `ai.yml`, `web.yml`, `deploy-config.yml`) | `.github/workflows/` |

---

## 2. Repository Component Inventory

| Component | Files | Size (Bytes) | Status at Baseline |
|---|---:|---:|---|
| `platform-api` (`services/platform-api/`) | 108 | 1,236,595 | **Active** — 12 Alembic migrations, 4 domain modules (`events`, `booking`, `food`, `finance`), core auth/tenancy/outbox/webhooks/telegram/email |
| `ai-agent` (`services/ai-agent/`) | 57 | 834,915 | **Active (Fake-LLM only)** — 1 Alembic migration, hybrid vector+FTS RAG, LangGraph planner, 19 eval cases (`fake` provider only) |
| `web-frontend` (`apps/web/`) | 53 | 788,597 | **Active (Partial)** — Hardcoded module routes/nav, partial Ukrainian i18n, missing finance policy/category/delegation admin screens |
| `infra-kubernetes-helm` (`infrastructure/kubernetes/`) | 19 | 37,695 | **Partial / Unverified on Cluster** — `helm lint`/kubeconform pass; never installed on live K8s |
| `tests-e2e` (`tests/`) | 18 | 61,654 | **Partial** — 11 Playwright scenarios (A–K) pass locally; **not executed in CI** |
| `docs-adr` (`docs/adr/`) | 20 | 62,074 | **Active** — ADR-0001 through ADR-0020 |
| `docs` (`docs/`) | 10 | 89,200 | **Active** — Product, architecture, database, security, operations, testing, release-readiness |
| `seed-data` (`data/`) | 13 | 49,073 | **Active** — Idempotent demo data for Atlas Digital & Borealis Logistics |
| `automation-n8n` (`automation/n8n/`) | 11 | 56,519 | **Active (Defect)** — 5 workflows; webhook workflows risk 68s sync retry exceeding 5s API webhook timeout |
| `infra-monitoring` (`infrastructure/monitoring/`) | 8 | 20,719 | **Partial** — Prometheus alerts + 3 Grafana dashboards; no Alertmanager routing, no OpenTelemetry tracing |
| `ci-github-actions` (`.github/`) | 5 | 11,769 | **Partial** — Lints/tests/OpenAPI/Helm pass; E2E and real-LLM evals absent |
| `scripts` (`scripts/`) | 5 | 16,867 | **Active** — `perf_probe.py`, OpenAPI export/check, seed helpers |
| `root` | 4 | 13,775 | **Active** — `Makefile`, `README.md`, `.env.example`, `.gitignore` |
| `infra-compose` (`infrastructure/compose/`) | 3 | 11,342 | **Active** — Compose stack + `postgres-init` role isolation scripts |
| `packages` (`packages/`) | 2 | 506,799 | **Active** — Generated OpenAPI contract artifacts |
| **Total** | **336** | **3,797,593** | |

---

## 3. Active vs. Partial / Missing Capabilities

### Active (Verified at Baseline)
- Multi-tenant data model with composite `(organization_id, id)` keys across 7 business schemas (`identity`, `core`, `audit`, `integration`, `events`, `booking`, `food`, `finance`) and 2 AI schemas (`knowledge`, `ai`).
- Argon2id password auth, HttpOnly session cookie + double-submit CSRF cookie (`of_session`, `of_csrf`), API tokens with rate limiting and rotation, AES-256-GCM secret encryption (`core/crypto.py`).
- Transactional outbox (`integration.outbox_events` / `integration.outbox_deliveries`) with `FOR UPDATE SKIP LOCKED` worker, exponential backoff, dead-letter inspection/replay, and SSRF-checked outbound webhooks.
- Core domain flows: Events (templates, lifecycle, RSVP concurrency, recurring series, attendance, agenda), Booking (GiST exclusion constraint preventing double booking, mock calendar sync), Food (multi-vendor sessions, Hamilton largest-remainder allocation, shared items, deadline locking), Finance (multi-step approval policies, delegation, budgets, expense recording).

### Partial or Defective at Baseline
- **Module Extensibility SDK:** Static `ModuleSpec` in `app/core/modules.py` has no lifecycle hooks (`on_enable`/`on_disable`/`on_uninstall`), no health/metrics contribution hook, no AI tool registration hook, no web manifest endpoint, and hidden cross-module ORM/SQL coupling (`food -> finance`, `core/observability -> booking`).
- **Employee Offboarding & RBAC Guards:** No atomic offboarding workflow (deactivating a membership leaves active browser sessions, Telegram links, pending approvals, upcoming bookings, and food selections dangling); `_admin_count` in `api_org.py:291-297` fails to filter `department_id IS NULL`.
- **Secret Rotation:** `secrets.reencrypt` job (`core/jobs.py:92-113`) only re-encrypts `WebhookSubscription` rows, silently skipping `booking.CalendarConnection.credentials`.
- **Food Delivery Fee Snapshot:** `food/service.py:495-498` reads live `Vendor.delivery_fee_minor` on recompute instead of snapshotting fees per session/fulfillment group.
- **Finance Tax & Post-Approval Adjustments:** No VAT/tax adapter or jurisdiction breakdown; no credit note / refund / adjustment record after `COMPLETED`; no estimated-vs-actual variance report; no admin UI for policies/categories/delegations.
- **Real Local LLM & RAG Lifecycle:** AI service defaults to `qwen2.5:3b-instruct` + `nomic-embed-text` (768d) instead of host Ollama `qwen3:4b-instruct` + `mxbai-embed-large` (1024d); Qwen3 thinking tags conflict with `format="json"`; LangGraph `ConnectionPool` never closes cleanly; no soft-delete/archive retention semantics vs hard cascade delete.
- **Automation & DR:** n8n sync webhook workflows can stall up to 68s vs 5s platform webhook timeout; no automated backup/restore drill script or compose-first DR runbook; 36 Python modules masked via `mypy` `ignore_errors = true`.

---

## 4. Baseline Test Summary (2026-12-21)

Full structured record in [`BASELINE_TEST_RESULTS.json`](BASELINE_TEST_RESULTS.json).

| Suite / Check | Result | Exit Code | Key Caveats |
|---|---|---:|---|
| `services/platform-api` pytest | **221 passed, 0 failed** | 0 | Mock calendar/Telegram/SMTP; tested on PG 16 + pgvector |
| `services/platform-api` ruff / mypy / OpenAPI | **PASS / PASS / PASS** | 0 | **24 modules** have `ignore_errors = true` in `pyproject.toml` |
| `services/ai-agent` pytest | **40 passed, 0 failed** | 0 | `LLM_PROVIDER=fake`, `EMBEDDING_PROVIDER=fake` |
| `services/ai-agent` eval harness | **19/19 passed (1.00)** | 0 | `LLM_PROVIDER=fake`; `psycopg_pool` thread warning on exit |
| `services/ai-agent` ruff / mypy / OpenAPI | **PASS / PASS / PASS** | 0 | **12 modules** have `ignore_errors = true` in `pyproject.toml` |
| `automation/n8n` pytest | **23 passed, 0 failed** | 0 | Static + mock harness only; 5s vs 68s timeout defect untested |
| `apps/web` vitest / eslint / `tsc --noEmit` | **35 passed (3 files) / PASS / PASS** | 0 | MSW mocks; E2E Playwright (11 scenarios) not in CI |
