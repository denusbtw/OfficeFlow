# OfficeFlow 1.0 — Canonical System Invariants

These are design requirements. Enforcement differs by domain. See the [quality matrix](QUALITY_MATRIX_200.csv) for the scope of verification and unresolved checks.

## 1. Multi-Tenancy & Data Isolation
1. **Row-scoped tenant isolation**: Every business table carries `organization_id NOT NULL` and composite tenant-aware foreign keys `(organization_id, <fk>)`. Cross-tenant `X-Organization-Id` headers return `404 Not Found` (zero org-ID enumeration).
2. **PostgreSQL Row-Level Security (RLS) defense-in-depth (Migrations `0016` and `0017`)**: `ENABLE ROW LEVEL SECURITY` + `tenant_isolation` policy (`organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid`) active on all 36 tenant-scoped tables, populated per request in `app/core/context.py::get_tenant()` via `set_config('app.current_org_id', ..., true)`.
3. **Database role separation**: `platform-api`, `ai-agent`, and `n8n` use dedicated databases/roles; `ai` and `n8n` roles cannot connect to the core business database.

## 2. Identity, RBAC & Offboarding
4. **Last-admin invariant**: Every active organization must retain at least one active org-wide `ORG_ADMIN` (`department_id IS NULL`). Checked under row lock on `core.organizations` (`code="last_admin"`).
5. **No privilege escalation**: An actor cannot grant a role containing permissions they do not hold org-wide (`code="privilege_escalation"`).
6. **Atomic employee offboarding**: Deactivating a member immediately revokes all active browser/API sessions, suppresses pending Telegram DMs, cancels future `CONFIRMED` / `PENDING_EXTERNAL` bookings (and promotes waitlists), removes active `OPEN` food order lines, hands over open food sessions/events to an active `ORG_ADMIN`, revokes finance delegations, and flags deadlocked approval steps.
7. **Append-only audit log (Migration `0016`)**: PostgreSQL `BEFORE UPDATE OR DELETE` trigger `trg_audit_events_append_only` rejects any mutation or deletion of `audit.audit_events`.

## 3. Module Boundaries & Extensibility (ADR-0026)
8. **Zero cross-module peer Python imports**: Business modules (`events`, `booking`, `food`, `finance`) never import peer `service.py` or `models.py`. Cross-module operations use `app/core/contracts.py` and synchronous `app/core/domain_events.py`. Enforced by AST check in `tests/test_module_boundaries.py`.
9. **Zero hardcoded module event names in Core**: Modules declare `default_group_events`, `permissions`, `frontend_routes`, `ai_tools`, `backlog_queries`, `secret_reencryptors`, and `health_check` via `ModuleSpec`.
10. **Runtime disable preserves historical data**: Disabling or archiving a module blocks active HTTP endpoints (`403 module_disabled`) and skips module background jobs while preserving all historical rows; re-enabling restores access cleanly. Destructive `DROP TABLE` uninstallation is intentionally unsupported (ADR-0026).

## 4. Booking & Resource Integrity
11. **Zero exclusive double-bookings**: PostgreSQL GiST exclusion constraint `excl_bookings_exclusive` on `(resource_id WITH =, period WITH &&)` where `status IN ('CONFIRMED','PENDING_EXTERNAL','SYNC_ERROR') AND NOT is_shared_capacity` prevents concurrent races atomically at the DB engine level.
12. **Shared-capacity & quota enforcement**: Shared-capacity bookings serialize on `SELECT ... FOR UPDATE` on `booking.resources` and validate peak overlap <= `capacity`; department weekly hours & active booking quotas (`booking.department_quotas`) serialize per department.
13. **Booking approval separation of duties**: Resources with `requires_approval=True` create `PENDING_APPROVAL` bookings; requesters cannot self-approve, and approval re-verifies slot availability atomically before transitioning to `CONFIRMED`.

## 5. Events & Catering Integrity
14. **Synchronous event cancellation cascade**: Cancelling an event atomically cancels linked bookings (promoting waitlists), cancels open food sessions (or emits `food.event_cancelled_after_order` for already-submitted vendor groups requiring manual cancellation), and cancels unspent finance requests.
15. **Immutable catering price & fee snapshots**: Menu item price edits or vendor delivery-fee changes never alter already-selected `OrderLine.unit_price_minor` or locked `FulfillmentGroup.delivery_fee_minor`.
16. **Controlled QR attendance check-in**: QR tokens are stored hashed (`events.event_check_in_tokens`), support TTL expiration and immediate revocation on rotation, enforce visibility/RSVP/capacity rules, and are idempotent on duplicate scans (`already_checked_in=true`).

## 6. Finance & Tax Correctness
17. **Exact minor-unit & Decimal arithmetic**: All monetary amounts are stored as exact integers in minor units (`*_minor`), and FX/tax conversions use `Decimal` with explicit `ROUND_HALF_UP`. AI-generated text is never the source of truth for financial numbers.
18. **Separation of duties**: Requesters cannot approve their own `ExpenseRequest` (unless explicitly enabled via org policy `allow_self_approval`, default `false`) or record corrective adjustments on their own request.
19. **Immutable closed ledger + explicit adjustments**: Recorded `ExpenseRecord` rows are never edited/deleted; corrections and refunds are recorded as signed `ExpenseAdjustment` rows, never pushing net actual spend below zero.
20. **Tax rule legal boundary**: Tax rules carry `is_verified_legal`; unverified rules are blocked (`403`) from `official_filing=True` and persisted on `ExpenseRequest` with explicit `tax_is_verified_legal=False` and immutable `tax_snapshot` JSON.

## 7. AI, RAG & Automation Safety
21. **Zero-trust RAG & tool execution**: AI Assistant executes every read and write through the caller's authenticated Platform session, obeying identical RBAC, module-enabled, and tenant checks. All mutating actions require explicit user confirmation (`proposal_hash` check).
22. **Prompt-injection fencing**: Retrieved document chunks are fenced as untrusted data (`document_data`) and cannot override authorization or business policies.
23. **Honest AI outcome & streaming reporting**: `ai-agent` never claims unverified execution succeeded, exposes partial multi-step failures accurately, enforces GPU concurrency & queue bounds (`503 llm_busy`), and honestly reports `token_stream` vs `buffered` streaming mode.
24. **Webhook & n8n safety**: Outbound webhooks release DB locks before HTTP I/O, pin DNS-resolved non-private IPs (anti-SSRF/rebinding), enforce 5s timeouts, and n8n workflows enforce bounded node timeouts (`<= 5s` total in sync webhook handlers) plus `inFlight` + `seenWebhookIds` deduplication.

## Release checks

The default finance policy enforces limits at final approval. An organization can
reserve pending estimates at submission under ADR-0007. Both modes use integer
minor units. The availability calculation is shared by the dashboard and finance report.

An ingestion claim survives service restarts. Authorization filters precede exact
vector ranking. Indexing failure leaves the previous successful version active.
See ADR-0017 and ADR-0024 for recovery and evidence boundaries.
