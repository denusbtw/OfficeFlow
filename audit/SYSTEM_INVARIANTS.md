# OfficeFlow System Invariants Catalog

**Baseline Commit:** `cb59e7813165b5b5b93f422aae2f6a71c83a42c8`

Every invariant below is an unbreakable rule that must hold across all code paths, concurrent requests, background workers, AI tool executions, and failure recoveries.

---

## 1. Ownership & Modularity Invariants

| ID | Invariant Statement | Enforcement Layer | Current Status | Target Verification |
|---|---|---|---|---|
| INV-OWN-01 | Every business table in `officeflow` belongs to exactly one schema (`identity`, `core`, `audit`, `integration`, `events`, `booking`, `food`, `finance`, or `<custom_module>`) and is mutated exclusively by its owning module's service layer. | Architectural lint / import boundary test + DB schema ownership | **VIOLATED** (`food/service.py:896-901` directly locks & mutates `finance.ExpenseRequest`) | `test_module_boundaries.py` AST import check |
| INV-OWN-02 | `app/core/*` must never import from `app/modules/*` nor execute raw SQL referencing domain module tables. | Static import & SQL check | **VIOLATED** (`core/observability.py:112` queries `booking.calendar_sync_issues`; `core/permissions.py` & `core/telegram.py` hardcode module identifiers) | `test_core_independence.py` |
| INV-OWN-03 | `services/ai-agent` (`officeflow_ai` DB role) must never hold `CONNECT` or read/write privileges on the `officeflow` business database; all business reads/writes pass through `platform-api` HTTP endpoints carrying caller credentials. | PostgreSQL role grants (`20-ai-database.sh`) | **VERIFIED** | Compose DB role isolation test |
| INV-OWN-04 | Disabling a module for an organization immediately blocks all API access (`403`/`409 module_disabled`) without deleting historical tenant data; re-enabling restores full access to existing data. | `modules.require_enabled` dependency + `core.module_configurations` | **VERIFIED** (`test_modules.py`, E2E G) | `test_modules.py`, module lifecycle tests |
| INV-OWN-05 | A module cannot be enabled if any of its `depends_on` modules are disabled for that organization, and cannot be disabled while an enabled dependent module requires it. | `core/modules.py:101-119` (`module_dependency_disabled`, `module_has_dependents`) | **VERIFIED** | `test_modules.py` |

---

## 2. Data Integrity & Concurrency Invariants

| ID | Invariant Statement | DB Constraint / Mechanism | Service Check | Verification / Tests |
|---|---|---|---|---|
| INV-DAT-01 | **Zero tenant cross-contamination:** Every tenant-owned row carries a non-null `organization_id`; all intra-tenant FKs use composite `(organization_id, <fk_id>)` constraints so cross-org joins/references are impossible at the DB level. | Composite `UniqueConstraint("organization_id", "id")` + composite `ForeignKeyConstraint` across all schemas | `TenantContext.org_id` filter on every query | `test_isolation.py`, E2E H |
| INV-DAT-02 | **No double-booking of a resource:** No two bookings for the same `resource_id` with status in `('CONFIRMED', 'PENDING_EXTERNAL', 'SYNC_ERROR')` may have overlapping `[starts_at, ends_at)` time ranges. | PostgreSQL GiST `ExcludeConstraint("ex_bookings_no_overlap")` (`booking/models.py:104-110`) | IntegrityError translated to `409 booking_conflict` | `test_booking.py`, E2E D (6 concurrent), `perf_probe.py` (50 concurrent -> 1 winner) |
| INV-DAT-03 | **Event RSVP capacity bound:** Accepted RSVPs for a capacity-limited event never exceed `max_participants`, even under concurrent accept requests. | Row lock (`SELECT ... FOR UPDATE`) on `events.events` row | Checked in `events/service.py` under lock | `test_events.py` concurrency test, E2E A |
| INV-DAT-04 | **Penny-exact money allocation (conservation of minor units):** All money values are integer minor units (`*_minor`); Hamilton largest-remainder allocation guarantees `sum(participant_shares) == total_minor` with deterministic tie-breaking. | `CheckConstraint` (`amount_minor > 0`, `price_minor > 0`, `weight BETWEEN 1 AND 100`) | `food/allocation.py:15-26` | `test_allocation.py`, `test_food.py` |
| INV-DAT-05 | **Immutable financial & food price snapshots:** Once an `OrderLine` is created (or a `FoodSession` is `LOCKED`), subsequent edits to `MenuItem.price_minor` or `Vendor.delivery_fee_minor` must never alter historical session totals or linked finance requests. | `OrderLine.unit_price_minor` snapshot + **NEW** `SessionVendor`/`FulfillmentGroup` frozen delivery fee snapshot | `food/service.py` (**VIOLATED** at baseline L495-498 for delivery fee) | Regression test for C-031 (`test_food.py`) |
| INV-DAT-06 | **No implicit currency conversion:** An `ExpenseRecord` currency must exactly match its parent `ExpenseRequest.currency` (`^[A-Z]{3}$`), and budgets aggregate only matching-currency requests. | `CheckConstraint("currency ~ '^[A-Z]{3}$'")` (`finance/models.py:35`) | `finance/service.py:913-917` (`currency_mismatch`) | `test_finance.py` |
| INV-DAT-07 | **Tax & ledger conservation:** For tax-aware finance records, `gross_amount_minor == net_amount_minor + tax_amount_minor` (`net >= 0`, `tax >= 0`); post-`COMPLETED` corrections are append-only adjustment entries rather than mutating historical records. | `CheckConstraint` on `expense_records` & `expense_adjustments` (target ADR-0023) | `finance/service.py` tax adapter | Target `test_finance_tax.py` |
| INV-DAT-08 | **Approval policy & separation of duties:** A requester may never approve their own `ExpenseRequest` (even via delegation or `ORG_ADMIN` role), and multi-stage approval steps must execute strictly in `position` order. | `UniqueConstraint("request_id", "round", "position")`, `CheckConstraint("delegator_user_id <> delegate_user_id")` (`finance/models.py:225,253`) | `finance/service.py` self-approval & step-order guard | `test_finance.py`, E2E E |
| INV-DAT-09 | **Strict legal state transitions:** Entities with formal lifecycles (`Event`, `Booking`, `FoodSession`, `ExpenseRequest`, `AiRun`, `AiAction`) reject any illegal transition with `409 invalid_state_transition`. | PostgreSQL `CheckConstraint` on status enums | Explicit transition matrices (`events/state.py`, service guards) under `FOR UPDATE` row lock | `test_events.py`, `test_finance.py`, `test_food.py`, `test_agent.py` |

---

## 3. Authorization, Security & AI Safety Invariants

| ID | Invariant Statement | Enforcement Mechanism | Current Status | Verification / Tests |
|---|---|---|---|---|
| INV-SEC-01 | **At least one active org-wide `ORG_ADMIN`:** Every `ACTIVE` organization must retain at least one `ACTIVE` membership holding `(Role.ORG_ADMIN, department_id=NULL)`. | Per-org `SELECT ... FOR UPDATE` lock on `core.organizations` (`api_org.py:308`) | **DEFECTIVE at baseline** (`api_org.py:291-297` missing `department_id IS NULL`) | `test_tenancy.py` + regression test for C-033 |
| INV-SEC-02 | **Atomic offboarding revocation:** Once a member is offboarded/deactivated, their browser sessions, API tokens (for service accounts), Telegram links, and pending approval authority are revoked immediately and cannot execute further state mutations. | Core auth middleware (`Membership.status == 'ACTIVE'`, `UserSession.revoked_at IS NULL`) + atomic offboard service | **PARTIAL at baseline** (sessions/Telegram/approvals not cascaded on deactivate) | Target `test_offboarding.py` (ADR-0022) |
| INV-SEC-03 | **Encryption at rest with complete rotation:** All stored third-party secrets (`WebhookSubscription.secret`, `previous_secret`, `CalendarConnection.credentials`) are encrypted with AES-256-GCM + row-bound AAD in non-dev environments, and `secrets.reencrypt` covers 100% of encrypted columns. | `core/crypto.py` + `core/config.py:88-91` + re-encryption registry | **VIOLATED at baseline** (`core/jobs.py:92-113` misses `CalendarConnection.credentials`) | Regression test for C-032 |
| INV-SEC-04 | **SSRF protection on outbound webhooks:** No webhook subscription may target loopback, link-local, RFC1918 private, or multicast addresses unless explicitly allowlisted by operator config; redirects are disabled (`follow_redirects=False`). | `core/webhooks.py:202-240, 318` | **VERIFIED** (TOCTOU hardening planned in D-058) | `test_webhooks.py` |
| INV-SEC-05 | **Pre-filter RAG ACL enforcement:** Unauthorized knowledge documents/chunks must never enter the LLM prompt context; ACL filtering (`ORGANIZATION` / `ROLES` / `DEPARTMENTS`) happens inside PostgreSQL `WHERE` clauses before vector/FTS ranking. | `ai-agent/app/retrieval/search.py:90-133` (`visible_documents`) | **VERIFIED** | `test_knowledge.py`, AI evals, E2E H |
| INV-SEC-06 | **Grounded citations & abstention:** Every citation returned by the AI knowledge assistant must reference a chunk actually supplied to the model in that turn; when evidence falls below lexical/vector thresholds, the assistant must abstain rather than hallucinate. | `ai-agent/app/rag.py` citation validator + `search.py:165-167` evidence gate | **VERIFIED (fake)**; **PENDING (real Ollama)** | `test_rag.py`, real Ollama evals |
| INV-SEC-07 | **Human-in-the-loop bound write execution:** The AI agent has no generic HTTP/SQL/shell tool and never executes a mutating platform tool without an explicit user confirmation matching the SHA-256 `proposal_hash` of an unexpired `PENDING` `Action`, executed strictly with the confirming user's permissions. | `ai-agent/app/tools/catalog.py`, `ai-agent/app/models.py:216-238`, `agents/service.py` | **VERIFIED** | `test_agent.py`, E2E F |

---

## 4. Reliability, Durability & Operational Invariants

| ID | Invariant Statement | Enforcement Mechanism | Current Status | Verification / Tests |
|---|---|---|---|---|
| INV-REL-01 | **Atomic state + outbox emission:** Domain mutations and their `integration.outbox_events` / `outbox_deliveries` rows commit or roll back in the exact same PostgreSQL transaction. | `core/outbox.py` shared SQLAlchemy `Session` | **VERIFIED** | `test_outbox.py` |
| INV-REL-02 | **Idempotent delivery & dead-letter visibility:** Each `(event_id, consumer)` and `(subscription_id, message_id)` is unique; concurrent workers claim via `FOR UPDATE SKIP LOCKED`; exhausted retries transition to `DEAD` (never silently dropped) and can be replayed. | `uq_outbox_deliveries_event_consumer`, `uq_webhook_deliveries_message`, `outbox.py:177-206` | **VERIFIED** | `test_outbox.py`, `test_webhooks.py`, E2E I |
| INV-REL-03 | **AI degradation isolation:** Unavailability, timeout, or malformed output from Ollama or `ai-agent` must never impair core `platform-api` availability or mutate platform state. | Separate service & DB, `BoundedSemaphore`, explicit `LLMError` handling | **VERIFIED** (fake); hardening for Qwen3 thinking mode in progress | E2E J, `test_agent.py` |
| INV-REL-04 | **No unbounded DB locks across external I/O:** Worker processes must not hold PostgreSQL row locks open across long external HTTP/SMTP calls or trigger duplicate deliveries due to webhook timeout mismatches. | Lease-based claim + async n8n ack (`202`) | **VIOLATED at baseline** (`webhooks.py:352`, n8n 68s sync retry vs 5s timeout) | Regression tests for C-034, D-056 |
| INV-REL-05 | **Clean resource lifecycle & backup recoverability:** Connection pools (`psycopg_pool`, SQLAlchemy) close cleanly on shutdown; both `officeflow` and `officeflow_ai` databases pass automated `pg_dump`/`pg_restore` roundtrip checks with identical row counts and Alembic heads. | FastAPI `lifespan` pool close + automated DR drill script | **DEFECTIVE at baseline** (`checkpoints/saver.py` unclosed pool; manual DR only) | Pool teardown test + DR drill script (ADR-0025) |
