# OfficeFlow

Multi-tenant workplace automation platform for companies of 10–100 people.

This repository currently contains **slice 1** only: the platform backend with
tenancy, identity, scoped RBAC, the module system, the Events module and the
Booking module. Everything else in the master specification (Food, Finance, AI
service, n8n, calendar sync, Telegram, frontend, Kubernetes) is **not built yet**.
See [docs/implementation-status.md](docs/implementation-status.md) for the exact,
verified state.

## Layout

```
services/platform-api/     FastAPI modular monolith (the only service so far)
  app/core/                identity, tenancy, permissions, module registry, audit, idempotency
  app/modules/events/      templates, lifecycle state machine, invitations, RSVP
  app/modules/booking/     resources, collision-safe bookings, availability
  migrations/              Alembic (single initial revision)
  tests/                   65 API-level tests against real PostgreSQL
packages/api-contracts/    openapi.json exported from the running app
infrastructure/compose/    PostgreSQL + migrate job + API
docs/                      ADRs, implementation status, security notes
```

## Run locally

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), PostgreSQL 14+ (16 recommended).

```bash
make install
export OFFICEFLOW_DATABASE_URL=postgresql+psycopg://officeflow:officeflow@localhost:5432/officeflow
make migrate
make run            # http://localhost:8000/api/v1/docs
```

With Docker:

```bash
cp .env.example infrastructure/compose/.env   # set POSTGRES_PASSWORD
make up             # http://localhost:8000/api/v1/docs
```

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
- `Idempotency-Key` on `POST /events` and `POST /bookings`.
- `PATCH /events/{id}` requires `If-Match` with the `ETag` from `GET` (428 / 412).
- Lists: `limit` (≤200) / `offset`, response `{items, total, limit, offset}`.
