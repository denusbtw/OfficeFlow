# ADR-0002: Tenant isolation

Status: accepted, 2026-12-08; row-level security added 2026-12-22 (migration 0017)

## Decision

- Shared schema, `organization_id` on every tenant-owned row.
- The active tenant comes from the `X-Organization-Id` header and is resolved
  against the caller's ACTIVE membership on every request. A non-member,
  a malformed id and a non-existent id all get the same 404.
- Every query in services filters by `ctx.org_id`. Objects invisible to the caller
  return 404, never 403, so ids cannot be enumerated across tenants.
- Defense in depth in the database: tenant-owned children reference parents by a
  composite foreign key `(organization_id, parent_id) → parent(organization_id, id)`.
  A booking cannot point at another tenant's resource or event even if
  application code has a bug. Tested in `test_database_rejects_cross_tenant_rows`.
- Isolation tests in `tests/test_isolation.py` cover reads, writes, references,
  header spoofing and templates.

- PostgreSQL row-level security as the last layer (`app/core/tenancy.py`). Migrations and workers use
  the login role, which owns the tables. An API request that has resolved its organization switches
  to `officeflow_tenant` with `SET LOCAL` in every transaction. That role owns nothing, so the
  policies apply to it, and they fail closed: no organization set, no rows. Migration 0016 had
  enabled policies earlier, but they never took effect: the application connected as the owner,
  whom PostgreSQL exempts, and an unset organization let everything through.
- Row-level security turns a missing filter into an empty result instead of an error, so service code
  keeps its explicit `organization_id` filters. `tests/test_row_level_security.py` fails when a new
  table with `organization_id` has no policy.
- Not covered: background workers, which serve all organizations by design, and identity tables
  without an organization.

## Rejected for now

- Header vs. session-bound tenant: a session-bound active organization breaks
  multi-tab use; the header is stateless and validated each time.
