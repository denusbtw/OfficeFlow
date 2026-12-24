# Database

PostgreSQL 16 (14+ works). Two databases: the platform database (`officeflow`) and the AI
database (`officeflow_ai`, with the `vector` extension). Separate roles in Compose and Helm; the
AI service cannot reach the platform database.

## Migration heads and retrieval

The platform (head 0025) and the AI service (head 0005) have independent Alembic histories.
AI 0004 removed the HNSW index. Retrieval filters by organization, visibility,
active version, model and dimension, then combines exact cosine and full-text ranks.
AI 0005 persists background ingestion claims and the approval policy for activation.
Use the service management command to initialize LangGraph storage too.

## Entity relationships (platform, main tables)

Every tenant-owned table carries `organization_id`; child tables reference their parent through a
composite foreign key `(organization_id, parent_id)`, so a row cannot point into another tenant
even if application code is wrong.

```mermaid
erDiagram
  ORGANIZATIONS ||--o{ DEPARTMENTS : has
  ORGANIZATIONS ||--o{ MEMBERSHIPS : has
  USERS ||--o{ MEMBERSHIPS : "belongs via"
  MEMBERSHIPS ||--o{ ROLE_ASSIGNMENTS : has
  DEPARTMENTS |o--o{ ROLE_ASSIGNMENTS : "scopes"
  ORGANIZATIONS ||--o{ MODULE_CONFIGURATIONS : configures
  ORGANIZATIONS ||--o{ EVENT_TEMPLATES : has
  EVENT_TEMPLATES |o--o{ EVENTS : "instantiated as"
  EVENT_SERIES |o--o{ EVENTS : "occurrences"
  EVENTS ||--o{ EVENT_PARTICIPANTS : invites
  RESOURCES ||--o{ BOOKINGS : "booked as"
  EVENTS |o--o{ BOOKINGS : "may hold"
  VENDORS ||--o{ MENU_ITEMS : offers
  FOOD_SESSIONS }o--|{ VENDORS : "session_vendors"
  EVENTS |o--o{ FOOD_SESSIONS : "may have"
  FOOD_SESSIONS ||--o{ ORDER_LINES : collects
  FOOD_SESSIONS ||--o{ SHARED_ITEMS : collects
  SHARED_ITEMS ||--o{ SHARED_ITEM_SHARES : "split into"
  CATEGORIES ||--o{ EXPENSE_REQUESTS : classifies
  APPROVAL_POLICIES ||--o{ APPROVAL_POLICY_STEPS : defines
  EXPENSE_REQUESTS ||--o{ APPROVAL_STEPS : "routed through"
  EXPENSE_REQUESTS ||--o{ EXPENSE_RECORDS : "spent as"
  BUDGETS }o--|| CATEGORIES : limits
  EVENTS |o--o{ EXPENSE_REQUESTS : "may fund"
  OUTBOX_EVENTS ||--o{ OUTBOX_DELIVERIES : "one per consumer"
```

The full list of tables by schema is in `docs/architecture.md` ("data ownership"); columns are
in the models (`app/core/models.py`, `app/modules/*/models.py`) and the migrations
(`services/platform-api/migrations/versions`).

AI database: `knowledge.documents -> document_versions -> chunks (embedding vector, model,
dimension)`, `ai.conversations -> messages`, `ai.runs -> tool_calls`, `ai.actions` (proposals
with hash, status, expiry), plus LangGraph checkpoint tables.

## Schema rules

- Identifiers are UUIDs; timestamps are `timestamptz`; the API rejects naive datetimes.
- Money is integer minor units with an ISO 4217 currency; no floats.
- Statuses are text with CHECK constraints; state transitions are enforced in code
  (`app/modules/events/state.py` and equivalents) and guarded by row locks where they race.
- Concurrency in the database, not in application code: a GiST exclusion constraint prevents
  overlapping confirmed bookings; `SELECT ... FOR UPDATE` serialises RSVP capacity and budget
  checks; advisory locks serialise idempotency keys; `ETag`/`If-Match` on edits (ADR-0005).
- Secrets stored in tables (webhook secrets, calendar credentials, Telegram tokens) are
  AES-256-GCM encrypted with the row as associated data (ADR-0012).
- Audit events are append-only and carry the actor, the organization and the correlation id.

## Migrations

Alembic, one linear history per service. Run them before starting a new version:

```bash
make migrate                                          # platform, uses OFFICEFLOW_DATABASE_URL
cd services/ai-agent && uv run python -m app.manage migrate   # AI, uses AI_DATABASE_URL
```

Compose runs both as one-shot `migrate` and `ai-migrate` services; Helm runs the platform
migration as a pre-install/pre-upgrade Job. Rules for new migrations:

- additive first (new nullable column, backfill, then constraint) so the old version keeps
  running during a rolling update;
- never require the encryption key (0008 only widened columns for this reason);
- every migration has a working `downgrade`; the platform tests build their schema by
  running the migrations, compare it with the models, and `test_migration_round_trip.py` goes down to
  the base and up again.

## Tenant isolation strategy (ADR-0002)

Shared schema with `organization_id` on every tenant-owned row:

1. The active organization comes from the `X-Organization-Id` header and is resolved against the
   caller's active membership on every request; anything else is 404.
2. Every query filters by the resolved organization. Objects outside it are 404, never 403, so
   ids cannot be probed.
3. Composite foreign keys make cross-tenant references impossible in the database.
4. Outbox consumers re-filter recipients to active members of the event's organization.
5. The AI database filters every retrieval by organization and by the caller's roles and
   departments as reported by the platform.

Row-level security backs this up (migration 0017, ADR-0002): API requests run as the role
`officeflow_tenant`, which sees only the organization set for the transaction and nothing without
one. The login role needs `CREATEROLE` for that migration, or an administrator runs beforehand:

```sql
CREATE ROLE officeflow_tenant NOLOGIN;
GRANT officeflow_tenant TO <login role>;
```

Evidence: `services/platform-api/tests/test_isolation.py`, `test_row_level_security.py`, `test_database_rejects_cross_tenant_rows`,
and E2E scenario H.
