# ADR-0002: Tenant isolation

Status: accepted, 2026-12-08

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

## Rejected for now

- PostgreSQL Row-Level Security. It is a valid next layer, but needs a non-owner
  application role and `SET LOCAL app.org_id` per transaction, and it hides
  mistakes as empty results. Revisit before managed SaaS launch.
- Header vs. session-bound tenant: a session-bound active organization breaks
  multi-tab use; the header is stateless and validated each time.
