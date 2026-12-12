# OfficeFlow

Multi-tenant workplace automation platform for companies of 10–100 people.

Built so far (slices 1–13): the platform backend with tenancy, identity, scoped
RBAC, the module system, Events, Booking, Finance & Approvals, Food orders, a
transactional outbox with a worker, background jobs (deadlines, event lifecycle,
reminders, retention), signed outbound webhooks, organization API tokens for integrations,
booking calendar sync (mock provider + Google adapter, ICS), the Telegram bot
backend (verified linking, Mini App sign-in, direct and group notifications),
e-mail delivery over SMTP, n8n integration workflows (`automation/n8n`), and
in-app notifications, and the AI service (`services/ai-agent`: knowledge
assistant with permission-filtered RAG on pgvector, and a LangGraph agent that
prepares events/bookings/food/expenses and executes them only after the user's
confirmation). The frontend (incl. Mini App UI) and Kubernetes are **not built
yet**. No real LLM has been run yet: the AI tests and evals use a labelled
deterministic test implementation; Ollama is supported but unverified here.
See [docs/implementation-status.md](docs/implementation-status.md) for the exact,
verified state.

## Layout

```
services/platform-api/     FastAPI modular monolith (business core)
  app/core/                identity, tenancy, permissions, module registry, audit, idempotency
  app/modules/events/      templates, lifecycle state machine, invitations, RSVP
  app/modules/booking/     resources, collision-safe bookings, availability
  app/modules/finance/     expense requests, approval policies, budgets, reports
  app/modules/food/        vendors, menus, group orders, shared items, fulfillment groups
  app/core/outbox.py       transactional outbox + dispatcher (app/worker.py runs it)
  app/core/scheduler.py    periodic jobs, run by the same worker
  app/core/webhooks.py     outbound webhooks (fan-out consumer + sender in the worker)
  migrations/              Alembic revisions 0001–0012
  tests/                   221 tests (API-level + allocation property test) against real PostgreSQL
services/ai-agent/         AI service: RAG, LangGraph agent, evals (own DB, pgvector)
apps/web/                  React web app + Telegram Mini App (one origin via proxy)
packages/api-contracts/    openapi.json (platform) and ai-openapi.json (AI service)
infrastructure/compose/    PostgreSQL (pgvector image) + migrate jobs + API + worker + AI service + web (+ n8n, observability profiles)
infrastructure/kubernetes/ Helm chart with local/staging/production values (ADR-0020)
infrastructure/monitoring/ Prometheus config + alerts, Grafana dashboards (ADR-0019)
data/                      synthetic demo companies and the API seed script (make seed)
.github/workflows/         CI per component (lint, types, tests, audits, contracts, Helm)
docs/                      ADRs, implementation status, security notes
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
cp .env.example infrastructure/compose/.env   # set POSTGRES_PASSWORD, AI_DB_PASSWORD (and OFFICEFLOW_SECRETS_KEYS)
make up             # web: http://localhost:5173, API docs: http://localhost:8000/api/v1/docs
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
