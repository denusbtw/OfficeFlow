# OfficeFlow

Self-hosted, developer-extensible modular workplace automation platform for organizations of ~10–100 employees.

## OfficeFlow 1.0 candidate scope

- **Core Platform & Module SDK** (`services/platform-api`): Multi-tenant PostgreSQL architecture with Row-Level Security (RLS) across 36 tenant tables, append-only audit trigger, flexible Org Units (`BRANCH|OFFICE|FLOOR|TEAM`), scoped RBAC, atomic employee offboarding, password change & reset, encrypted secret keyring with rotation, W3C `traceparent` + correlation IDs, `GET /api/v1/modules/manifest`, and plug-and-play custom modules (`examples/inventory_module`, `examples/visitor_log_module`) with zero edits to Core.
- **4 Standard Business Modules** (zero cross-module peer Python imports, ADR-0026):
  - **Events & Universal Event Builder**: templates, approval workflow, recurring series with DST stability & `from_date` updates, multi-session agendas, RSVP + waitlists, external guests, QR & manual check-in, `.ics` export, attendance reports, archiving & restoration.
  - **Booking & Resource Management**: rooms, desks, parking, equipment, custom types, interactive SVG floor map + accessible list view, GiST double-booking exclusion, shared-capacity seats, resource approval & priority rules, department quotas, maintenance blocks, waitlists, mock & Google Calendar adapters.
  - **Food & Corporate Catering**: external vendors & corporate canteens, menus + CSV import/export, allergens & per-line dietary notes, personal & shared items, penny-exact delivery split, corporate subsidies, immutable price/fee snapshots, substitutions, partial delivery, refunds.
  - **Finance & Tax Automation**: cost centers, projects, budgets (with `pending_minor` pipeline), multi-stage approval policies & delegations, immutable expense records + signed adjustments/refunds, invoices & reconciliation, historical FX rates (`Decimal` `ROUND_HALF_UP`), CSV import, deterministic tax adapters with persisted snapshots and legal-verification guardrails.
- **AI Assistant & RAG** (`services/ai-agent`): Permission-filtered pgvector hybrid search with partial HNSW cosine index, async document ingestion lifecycle, dynamic custom-module AI tool discovery, confirmation-gated LangGraph planner, genuine token streaming, GPU queue bounds (RTX 3050 4 GB VRAM verified), and 200-scenario evaluation verified on real local Ollama (`qwen3:4b-instruct` + `mxbai-embed-large`).
- **Automation & Integrations** (`automation/n8n`): 6 hardened n8n workflows with bounded SMTP/HTTP timeouts and concurrent-retry in-flight deduplication, signed webhooks, Telegram bot + Mini App, Mailpit/SMTP email delivery.
- **Web Portal & Telegram Mini App** (`apps/web`): Enterprise React + TypeScript design system (light & dark themes), dynamic manifest-driven custom plugin pages (`DynamicModulePage`), full English & Ukrainian localization (1,515/1,515 keys, 100% parity), and automated accessibility checks.
- **Operations & Observability**: Docker Compose stack (PostgreSQL 16 + pgvector, migrations, API, worker, AI agent, nginx web, Mailpit, n8n, Prometheus, Alertmanager, Grafana), automated backup/restore DR drill (`scripts/dr_verify.py`), and Helm chart templates.

> **Operational Readiness Boundaries**: OfficeFlow 1.0 is **under verification**. Before production deployment, external prerequisites remain outside this repository: owner authorization of a root `LICENSE` (see [docs/licensing-decision.md](docs/licensing-decision.md)), legal sign-off on local tax rates, live external credentials (Google Calendar, Telegram Bot, production SMTP), live Kubernetes cluster validation if deploying via Helm, and an external security audit. See [audit/final-release/FINAL_RELEASE_READINESS.md](audit/final-release/FINAL_RELEASE_READINESS.md) and [docs/release-readiness.md](docs/release-readiness.md).

Documentation: [product](docs/product.md), [architecture](docs/architecture.md), [module development](docs/module-development.md), [database](docs/database.md), [security](docs/security.md), [operations](docs/operations.md), [testing](docs/testing.md), [licensing decision](docs/licensing-decision.md), [ten-minute demo](docs/demo.md), [ADRs](docs/adr/), [CONTRIBUTING](CONTRIBUTING.md), [SECURITY](SECURITY.md), [CHANGELOG](CHANGELOG.md).

## Layout

```
services/platform-api/     FastAPI modular monolith (business core)
  app/core/                identity, tenancy, RLS context, RBAC, module SDK, audit, idempotency
  app/modules/events/      templates, lifecycle, series, QR check-in, ICS, reports, archive
  app/modules/booking/     resources, floor maps, approvals, quotas, GiST exclusion, calendar sync
  app/modules/finance/     cost centers, projects, budgets, approvals, invoices, FX, tax snapshots
  app/modules/food/        vendors, canteens, menus, CSV import, group orders, snapshots, refunds
  examples/                independent custom plugins (inventory_module, visitor_log_module)
  migrations/              Alembic revisions 0001–0016
  tests/                   API, concurrency, RLS, migration, and module independence suites
services/ai-agent/         AI service: RAG + HNSW, LangGraph agent, dynamic tools, 200-scenario evals (migrations 0001–0003)
apps/web/                  React web portal + Telegram Mini App + DynamicModulePage (EN & UK)
packages/api-contracts/    openapi.json (platform) and ai-openapi.json (AI service)
infrastructure/compose/    Docker Compose stack (+ mail, observability, automation profiles)
infrastructure/kubernetes/ Helm chart with local/staging/production values (ADR-0020)
infrastructure/monitoring/ Prometheus, Alertmanager, and Grafana dashboards (ADR-0019)
automation/n8n/            6 hardened n8n workflows + workflow test suite
data/                      synthetic demo companies and API seed script (make seed)
tests/e2e/                 Playwright browser E2E + WCAG 2.2 AA accessibility suite
scripts/                   OpenAPI export, perf probe, backup/restore DR drill, secret rotation
audit/final-release/       canonical release-candidate verification evidence & 200-criterion matrix
```

## Run locally

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), PostgreSQL 14+ (16 recommended).

```bash
make install
export OFFICEFLOW_DATABASE_URL=postgresql+psycopg://officeflow:officeflow@localhost:5432/officeflow
make migrate
make run            # http://localhost:8000/api/v1/docs
# in another shell: outbox delivery + scheduled jobs
cd services/platform-api && uv run python -m app.worker
```

Web app (Node 22): `cd apps/web && npm ci && npm run dev` → http://localhost:5173
(see [apps/web/README.md](apps/web/README.md); start the AI service too for the assistant).

With Docker:

```bash
test -f infrastructure/compose/.env || cp .env.example infrastructure/compose/.env
# Configure passwords and OFFICEFLOW_SECRETS_KEYS before starting.
# Set PLATFORM_API_PORT=8001 if 8000 is occupied. Leave the Telegram Mini App URL empty unless HTTPS.
docker compose -p officeflow -f infrastructure/compose/docker-compose.yml --profile "*" up -d --build --wait
```

Demo data: `make seed` (platform and AI service running) loads two synthetic companies;
logins in [data/README.md](data/README.md). Monitoring: `make obs-up`
([infrastructure/monitoring](infrastructure/monitoring/README.md)).

## Tests

```bash
OFFICEFLOW_TEST_ADMIN_URL=postgresql://postgres@localhost:5432/postgres make test
```

The suite creates and drops a database named `officeflow_test`; it builds the
schema through the Alembic migration, so migrations are tested on every run.

Other suites: `make test-ai`, `make eval-ai`, `make test-n8n`, `make test-web`. With the stack
running: `make e2e` (browser scenarios, [tests/e2e/README.md](tests/e2e/README.md)) and
`make perf` (latency probe). Strategy and recorded results: [docs/testing.md](docs/testing.md).

## API conventions

- Prefix `/api/v1`; OpenAPI at `/api/v1/openapi.json`.
- Auth: `POST /auth/login` sets an HttpOnly session cookie and returns a CSRF token.
  Every non-GET request must send `X-CSRF-Token`.
- Tenant: every tenant-scoped request sends `X-Organization-Id`. It only selects
  among the caller's active memberships; a non-member gets 404.
- Errors: `{"error": {"code", "message", "details", "correlation_id"}}`.
- `X-Request-ID` is accepted or generated and echoed back.
- `Idempotency-Key` on `POST /events`, `POST /bookings`, `POST /food/sessions`,
  `POST /finance/requests` and `POST /finance/requests/{id}/expenses`.
- `PATCH /events/{id}` and `PATCH /finance/requests/{id}` require `If-Match` with
  the `ETag` from `GET` (428 / 412).
- Money: integer minor units (`*_amount_minor`) plus ISO 4217 `currency`.
- Lists: `limit` (≤200) / `offset`, response `{items, total, limit, offset}`.

## End-to-end smoke (local processes)

```bash
export OFFICEFLOW_COOKIE_SECURE=false OFFICEFLOW_WEBHOOK_ALLOW_HTTP=true \
       OFFICEFLOW_WEBHOOK_ALLOW_PRIVATE_NETWORKS=true   # local receiver only
python scripts/webhook_receiver.py &              # 127.0.0.1:9911, logs to /tmp/smoke
uv run uvicorn app.main:app --port 8800 &          # from services/platform-api
uv run python -m app.worker &
python scripts/smoke_setup.py                      # expects the API on :8800
```
Then watch `/tmp/smoke/received.jsonl` and the event/food statuses for 2–3 minutes.
