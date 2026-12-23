# OfficeFlow

Self-hosted, developer-extensible modular workplace automation platform for organizations of ~10–100 employees.

## OfficeFlow 1.0 candidate

OfficeFlow coordinates events, resource bookings, food orders and expenses. The FastAPI
platform owns permissions, approvals and transactions. A PostgreSQL outbox drives
asynchronous delivery. Each organization can enable individual modules. Inventory and
Visitor Log illustrate the [module SDK](docs/module-development.md).

The React portal and Telegram Mini App use the same API. Optional services add
automation with n8n and an assistant with LangGraph, Ollama and permission-filtered
pgvector retrieval. AI proposals require user confirmation and platform authorization.

[Release status](docs/release-readiness.md) · [Verification evidence](audit/final-release/) ·
[Licensing decision](docs/licensing-decision.md)

## Layout

```
services/platform-api/     FastAPI modular monolith (business core)
  app/core/                identity, tenancy, RLS context, RBAC, module SDK, audit, idempotency
  app/modules/events/      templates, lifecycle, series, QR check-in, ICS, reports, archive
  app/modules/booking/     resources, floor maps, approvals, quotas, GiST exclusion, calendar sync
  app/modules/finance/     cost centers, projects, budgets, approvals, invoices, FX, tax snapshots
  app/modules/food/        vendors, canteens, menus, CSV import, group orders, snapshots, refunds
  examples/                independent custom plugins (inventory_module, visitor_log_module)
  migrations/              Alembic revisions 0001–0020
  tests/                   API, concurrency, RLS, migration, and module independence suites
services/ai-agent/         AI service: exact hybrid RAG, LangGraph agent, dynamic tools, 200-scenario evals (migrations 0001–0005)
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

### Docker Compose

Use Docker Compose v2 or later. From the repository root, prepare the environment file,
replace sample passwords and configure the encryption key as described in the file.
Keep local ports bound to loopback. The minimal deployment needs no model server.

```bash
test -f infrastructure/compose/.env || cp .env.example infrastructure/compose/.env
# Configure passwords and OFFICEFLOW_SECRETS_KEYS before starting.
# Set PLATFORM_API_PORT=8001 if 8000 is occupied. Leave the Telegram Mini App URL empty unless HTTPS.
export COMPOSE_FILE=infrastructure/compose/docker-compose.yml
docker compose --env-file infrastructure/compose/.env up -d --build --wait
docker compose ps
curl -fsS http://127.0.0.1:8000/readyz
```

Open [the portal](http://localhost:5173), register and create an organization.
Change WEB_PORT and PLATFORM_API_PORT in the Compose environment file if needed.
Run these commands in the same shell to add optional services.

| Deployment | Command |
|---|---|
| Assistant | `docker compose --profile ai up -d --build --wait` |
| Automation | `docker compose --profile automation up -d --build --wait` |
| Full stack with monitoring and Mailpit | `docker compose --profile "*" up -d --build --wait` |
| Development with test mail | `docker compose --profile mail up -d --build --wait` |

Configure AI_DB_PASSWORD, N8N_DB_PASSWORD and N8N_ENCRYPTION_KEY **before the
first database startup** if those profiles will be used. Initialization scripts run
only on empty volumes. See [operations](docs/operations.md) for existing installations.
The example uses labelled fake providers for local tests. For real inference,
set both LLM_PROVIDER and EMBEDDING_PROVIDER to ollama and install
`qwen3:4b-instruct` and `mxbai-embed-large` in the configured Ollama runtime.
Production rejects fake providers. OFFICEFLOW_AI_DISABLED=true explicitly disables
proxy access and shows a disabled message. An unreachable service is reported separately.

With the AI profile running, `make seed` creates two synthetic companies. See the
[demo accounts](data/README.md) and [demonstration](docs/demo.md).
For a full shutdown without deleting data, use `docker compose --profile "*" down`.

## Development references

[Architecture](docs/architecture.md) · [Product](docs/product.md) ·
[Database](docs/database.md) · [ADRs](docs/adr/) · [Contributing](CONTRIBUTING.md) ·
[Security](SECURITY.md) · [Changelog](CHANGELOG.md)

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
