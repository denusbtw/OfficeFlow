# OfficeFlow Critical Self-Questioning Audit (208 Domain Questions)

**Baseline Commit:** `cb59e7813165b5b5b93f422aae2f6a71c83a42c8` (`reengineering/v1-production-readiness`)  
**Total Questions:** 208 structured, codebase-grounded questions (`Q-001` through `Q-208`) across all 12 engineering dimensions.

## Section Distribution

| Section | Question Range | Count |
|---|---|---:|
| 4.1 Product & Scope | `Q-001`–`Q-016` | 16 |
| 4.2 Architecture & Modularity | `Q-017`–`Q-036` | 20 |
| 4.3 Data Integrity & Concurrency | `Q-037`–`Q-056` | 20 |
| 4.4 Organization & Identity | `Q-057`–`Q-076` | 20 |
| 4.5 Events | `Q-077`–`Q-094` | 18 |
| 4.6 Booking | `Q-095`–`Q-110` | 16 |
| 4.7 Food | `Q-111`–`Q-126` | 16 |
| 4.8 Finance & Tax | `Q-127`–`Q-144` | 18 |
| 4.9 AI & RAG | `Q-145`–`Q-166` | 22 |
| 4.10 Automation & Integrations | `Q-167`–`Q-180` | 14 |
| 4.11 Frontend & UX | `Q-181`–`Q-194` | 14 |
| 4.12 Reliability, Deployment & Maintenance | `Q-195`–`Q-208` | 14 |
| **Total** | **`Q-001`–`Q-208`** | **208** |

---

## 4.1 Product & Scope

### Q-001: Does OfficeFlow target a ~100-employee single-company self-hosted deployment or multi-tenant SaaS, and where do those scopes diverge?

- **ID:** `Q-001`
- **Question:** Does OfficeFlow target a ~100-employee single-company self-hosted deployment or multi-tenant SaaS, and where do those scopes diverge?
- **Current Behavior:** The codebase implements multi-org tenancy (core.organizations, X-Organization-Id) in platform-api while docs/release-readiness.md defers PostgreSQL RLS before managed SaaS.
- **Expected Behavior:** Optimize v1 production defaults for a ~100-employee self-hosted company (Compose-first, local Ollama) while preserving strict composite-key tenant boundaries for multi-org expansion.
- **Requirement Source:** docs/product.md; ADR-0002; ADR-0025
- **Related Components:** core/models.py; infrastructure/compose/docker-compose.yml
- **Alternatives:** A) Drop multi-org completely; B) Build full multi-tenant SaaS with RLS/billing now; C) Keep multi-org data model with Compose-first self-hosted defaults.
- **Selected Decision:** Option C: Compose-first primary ops with multi-org composite isolation intact.
- **Rationale:** Eliminates premature SaaS complexity while avoiding costly schema rewrites if multiple subsidiaries or tenants are hosted later.
- **Required Changes:** Document Compose-first primary deployment in ADR-0025 and retain test_isolation.py coverage across all modules.
- **Acceptance Criteria:** Single-host Compose boots cleanly for 100 employees and cross-org isolation tests pass 100%.
- **Verification Method:** Compose smoke test + pytest services/platform-api/tests/test_isolation.py.
- **Potential Regressions:** Forgetting X-Organization-Id defaults in single-org UX; mitigated by auto-selecting single org in apps/web/src/app/session.tsx.

### Q-002: Which features are strictly required for v1 production readiness versus explicitly deferred to v2?

- **ID:** `Q-002`
- **Question:** Which features are strictly required for v1 production readiness versus explicitly deferred to v2?
- **Current Behavior:** docs/release-readiness.md lists 6 production blockers and 7 product limitations without distinguishing v1 hard gates from v2 roadmap.
- **Expected Behavior:** Define unambiguous v1 release gates: Module SDK, atomic offboarding, finance tax/adjustments/variance, real Ollama evals, n8n 202 ack, DR drill, EN/UK i18n, and CI E2E.
- **Requirement Source:** docs/release-readiness.md; audit/BASELINE.md
- **Related Components:** audit/REQUIREMENTS_TRACEABILITY_MATRIX.csv; docs/release-readiness.md
- **Alternatives:** A) Ship baseline prototype with caveats; B) Implement every nice-to-have (SSO/SAML, FX accounting, OpenTelemetry); C) Close all P0/P1 production blockers and explicitly defer SAML/FX/OTel.
- **Selected Decision:** Option C: Close all P0/P1 blockers and document explicit v2 deferrals.
- **Rationale:** Focuses engineering effort on real data-integrity, security, and runtime blockers without scope creep.
- **Required Changes:** Track every requirement in audit/REQUIREMENTS_TRACEABILITY_MATRIX.csv and verify before release sign-off.
- **Acceptance Criteria:** Zero open P0 defects and 100% pass across backend, AI real-Ollama, n8n, web, and DR checks.
- **Verification Method:** Full verification gate execution + defect register audit.
- **Potential Regressions:** Misaligned stakeholder expectations if deferred items (SAML/OIDC, live FX rates) are not clearly labeled.

### Q-003: Should all four built-in modules (Events, Booking, Food, Finance) be optional per organization?

- **ID:** `Q-003`
- **Question:** Should all four built-in modules (Events, Booking, Food, Finance) be optional per organization?
- **Current Behavior:** core/modules.py supports per-org enable/disable, and E2E G verifies hiding a disabled module, but cross-module dependencies (food->finance, booking->events) have hidden code imports.
- **Expected Behavior:** Every domain module can be independently enabled or disabled per org with data retained and zero broken UI/API flows in remaining modules.
- **Requirement Source:** ADR-0001; ADR-0021
- **Related Components:** services/platform-api/app/core/modules.py; apps/web/src/App.tsx
- **Alternatives:** A) Make all 4 modules mandatory; B) Keep independent toggleability with clean optional-peer degradation.
- **Selected Decision:** Option B: Independent enable/disable with guarded optional peer interactions.
- **Rationale:** Small companies often adopt Booking+Events first and enable Food or Finance later.
- **Required Changes:** Decouple food->finance via facade, remove core->booking raw SQL, and guard optional peer lookups cleanly.
- **Acceptance Criteria:** Disabling Finance keeps Food usable (employee-funded); disabling Booking keeps /metrics and Events operational.
- **Verification Method:** pytest tests/test_modules.py + E2E scenario G.
- **Potential Regressions:** Orphaned links when re-enabling a module; prevented by preserving underlying rows on disable.

### Q-004: Is a custom module proof (e.g., office Inventory) necessary to validate plug-and-play extensibility?

- **ID:** `Q-004`
- **Question:** Is a custom module proof (e.g., office Inventory) necessary to validate plug-and-play extensibility?
- **Current Behavior:** Only the 4 built-in modules exist, and all 4 are hardcoded into core/permissions.py, db_models.py, apps/web/src/App.tsx, and ai-agent/app/tools/catalog.py.
- **Expected Behavior:** A fifth module (inventory) must register permissions, routes, metrics, offboarding hook, UI manifest, and AI read tool without editing app/core/*.
- **Requirement Source:** ADR-0021
- **Related Components:** services/platform-api/app/core/modules.py; services/platform-api/app/modules/inventory/
- **Alternatives:** A) Only write theoretical SDK docs; B) Build a real reference module (inventory) exercised by automated tests.
- **Selected Decision:** Option B: Implement a lean, production-grade inventory module proving zero Core edits.
- **Rationale:** An untested SDK abstraction almost always misses hidden coupling points.
- **Required Changes:** Build app/modules/inventory with schema, CRUD, assign/return, offboard hook, manifest, and AI tool.
- **Acceptance Criteria:** Inventory registers cleanly, passes tenant isolation & offboarding tests, and appears in /modules/manifest.
- **Verification Method:** pytest tests/test_inventory.py + test_module_boundaries.py.
- **Potential Regressions:** Extra migration table to maintain; minimized by keeping inventory schema compact and isolated.

### Q-005: How should OfficeFlow behave when an organization runs completely offline from external SaaS (no Google Calendar, no Telegram, no SMTP, no n8n)?

- **ID:** `Q-005`
- **Question:** How should OfficeFlow behave when an organization runs completely offline from external SaaS (no Google Calendar, no Telegram, no SMTP, no n8n)?
- **Current Behavior:** Compose runs with TELEGRAM_MODE=off, EMAIL_MODE=off, internal calendar mode, and n8n as an optional profile, using in-app notifications.
- **Expected Behavior:** 100% of core workplace workflows (Events, Booking, Food, Finance, Inventory, Local Ollama AI) must function smoothly with zero external internet dependency.
- **Requirement Source:** ADR-0014; ADR-0015; ADR-0016; ADR-0025
- **Related Components:** services/platform-api/app/core/config.py; infrastructure/compose/docker-compose.yml
- **Alternatives:** A) Require SMTP/Telegram for invites and reminders; B) Make all external channels strictly optional with in-app notifications and copyable invite links.
- **Selected Decision:** Option B: Fully functional air-gapped / intranet mode.
- **Rationale:** Many ~100-employee companies self-host on internal VPNs before approving external bot/SMTP credentials.
- **Required Changes:** Verify invite links, in-app notifications, internal booking mode, and local Ollama operate with all external integrations off.
- **Acceptance Criteria:** All core E2E journeys succeed with TELEGRAM_MODE=off, EMAIL_MODE=off, and n8n disabled.
- **Verification Method:** Compose baseline stack smoke test without optional profiles.
- **Potential Regressions:** Admins missing invite delivery if SMTP is off; mitigated by returning/copying invite link in Admin UI.

### Q-006: What languages must v1 support across the web SPA, Telegram Mini App, and AI assistant?

- **ID:** `Q-006`
- **Question:** What languages must v1 support across the web SPA, Telegram Mini App, and AI assistant?
- **Current Behavior:** apps/web/src/i18n/en.ts is complete while uk.ts only translates navigation and common labels (docs/release-readiness.md:137); AI retrieval uses PostgreSQL 'simple' tsvector for mixed EN/UK.
- **Expected Behavior:** 100% UI string parity between English (en) and Ukrainian (uk), and verified bilingual EN/UK retrieval on real mxbai-embed-large + qwen3:4b-instruct.
- **Requirement Source:** docs/product.md; docs/release-readiness.md:137
- **Related Components:** apps/web/src/i18n/en.ts; apps/web/src/i18n/uk.ts; services/ai-agent/app/retrieval/search.py
- **Alternatives:** A) English only; B) Partial Ukrainian fallback; C) Complete EN+UK parity enforced by Vitest.
- **Selected Decision:** Option C: Complete EN+UK translation with automated key-parity test.
- **Rationale:** Bilingual teams experience jarring half-translated finance and event forms under partial localization.
- **Required Changes:** Complete all missing keys in uk.ts and add Vitest assertion verifying identical key sets.
- **Acceptance Criteria:** Zero missing keys in uk.ts; Ukrainian queries pass real-Ollama RAG evals.
- **Verification Method:** npm test (Vitest i18n parity test) + real-Ollama eval run.
- **Potential Regressions:** Longer Ukrainian labels overflowing 390px mobile buttons; verify with mobile layout tests.

### Q-007: How should OfficeFlow handle demo/seed data versus clean production initialization?

- **ID:** `Q-007`
- **Question:** How should OfficeFlow handle demo/seed data versus clean production initialization?
- **Current Behavior:** make seed creates Atlas Digital (30 users) and Borealis Logistics idempotently (data/), suitable for demos but dangerous if accidentally run in production.
- **Expected Behavior:** Keep idempotent seed strictly gated to development/demo environments with explicit production guard refusing to seed when OFFICEFLOW_ENVIRONMENT=production.
- **Requirement Source:** docs/demo.md; docs/implementation-status.md
- **Related Components:** data/; scripts/; services/platform-api/app/core/config.py
- **Alternatives:** A) Allow make seed anywhere; B) Refuse seed in production unless explicit override flag is passed.
- **Selected Decision:** Option B: Environment guard preventing accidental production demo seeding.
- **Rationale:** Prevents leaking known demo passwords into a live company database.
- **Required Changes:** Check OFFICEFLOW_ENVIRONMENT in seed entry point and fail fast if production.
- **Acceptance Criteria:** Running seed with OFFICEFLOW_ENVIRONMENT=production exits non-zero without inserting rows.
- **Verification Method:** Unit test for seed environment guard.
- **Potential Regressions:** Staging demos forgetting to set environment=development; document clearly in docs/demo.md.

### Q-008: Are finance policies, categories, and delegations usable without calling raw API endpoints?

- **ID:** `Q-008`
- **Question:** Are finance policies, categories, and delegations usable without calling raw API endpoints?
- **Current Behavior:** docs/release-readiness.md:135 explicitly notes that finance policies, categories, and delegations have no admin UI screens (API only).
- **Expected Behavior:** Org admins and finance policy managers must be able to create/edit categories, multi-step approval policies, delegations, and inspect variance reports directly in the web UI.
- **Requirement Source:** docs/release-readiness.md:135; ADR-0023
- **Related Components:** apps/web/src/pages/finance/Finance.tsx; services/platform-api/app/modules/finance/router.py
- **Alternatives:** A) Leave API-only for v1; B) Add focused Finance Admin tabs in Finance.tsx.
- **Selected Decision:** Option B: Deliver complete Finance Admin UI screens.
- **Rationale:** An office finance manager cannot configure approval thresholds or vacation delegations via curl in production.
- **Required Changes:** Add Categories, Policies, Delegations, and Variance Report panels guarded by FINANCE_MANAGE_POLICIES / FINANCE_VIEW_REPORTS.
- **Acceptance Criteria:** Finance admin configures policy + delegation + category entirely through browser UI.
- **Verification Method:** Vitest component tests in apps/web/src/test/features.test.tsx.
- **Potential Regressions:** Cluttering regular employee Finance view; mitigated by role-gated Admin tab.

### Q-009: How should Telegram Mini App scope compare to the full desktop web application?

- **ID:** `Q-009`
- **Question:** How should Telegram Mini App scope compare to the full desktop web application?
- **Current Behavior:** apps/web/src/mini/Mini.tsx provides focused employee quick actions (RSVP, food order, bookings) while admin workflows live in desktop SPA.
- **Expected Behavior:** Keep Mini App laser-focused on high-frequency employee actions (events RSVP, food ordering, room booking, personal approvals) while keeping heavy admin config in web SPA.
- **Requirement Source:** ADR-0015; ADR-0018
- **Related Components:** apps/web/src/mini/Mini.tsx; services/platform-api/app/core/api_telegram.py
- **Alternatives:** A) Duplicate entire Admin console in Mini App; B) Maintain lean employee-first Mini App.
- **Selected Decision:** Option B: Employee-first Mini App.
- **Rationale:** Admin policy/RBAC/offboarding operations need desktop review clarity and audit visibility.
- **Required Changes:** Ensure Mini App respects module enablement and offboarded session invalidation.
- **Acceptance Criteria:** mini.test.tsx passes and offboarded user Mini App token is immediately rejected.
- **Verification Method:** npm test (apps/web/src/test/mini.test.tsx) + backend Telegram auth tests.
- **Potential Regressions:** Missing admin actions on mobile browser; responsive web SPA at 390px covers emergency mobile admin access.

### Q-010: What is the product contract for AI Assistant vs. AI Workplace Agent?

- **ID:** `Q-010`
- **Question:** What is the product contract for AI Assistant vs. AI Workplace Agent?
- **Current Behavior:** ai-agent splits runs into ASSISTANT (read-only RAG knowledge Q&A with citations) and AGENT (LangGraph multi-step planner creating human-confirmed Action proposals).
- **Expected Behavior:** Preserve strict separation: ASSISTANT answers strictly from authorized grounded docs (or abstains); AGENT may plan multi-step drafts but NEVER executes writes without explicit user confirmation.
- **Requirement Source:** ADR-0017; ADR-0024
- **Related Components:** services/ai-agent/app/rag.py; services/ai-agent/app/agents/service.py
- **Alternatives:** A) Auto-execute low-risk writes without confirmation; B) Mandatory human confirmation bound to proposal_hash for every write tool.
- **Selected Decision:** Option B: Mandatory human confirmation for all mutating agent actions.
- **Rationale:** Small local 4B models can misinterpret dates, room names, or budgets; human confirmation eliminates silent side effects.
- **Required Changes:** Preserve proposal_hash binding and verify both modes against real qwen3:4b-instruct.
- **Acceptance Criteria:** Zero unconfirmed platform mutations in both fake and real-Ollama eval runs.
- **Verification Method:** pytest services/ai-agent/tests/test_agent.py + real Ollama evaluation.
- **Potential Regressions:** Extra click for users; acceptable safety trade-off for trustworthy workplace automation.

### Q-011: Should OfficeFlow support direct bank/payroll payout execution inside Finance?

- **ID:** `Q-011`
- **Question:** Should OfficeFlow support direct bank/payroll payout execution inside Finance?
- **Current Behavior:** Finance models ExpenseRequest, ApprovalSteps, Budgets, and ExpenseRecords (actual spend capture), without payment rails or bank APIs.
- **Expected Behavior:** Explicitly scope Finance v1 as internal spend approval, tax-aware expense capture, adjustments, and variance reporting — NOT a bank payment processor.
- **Requirement Source:** ADR-0007; ADR-0023
- **Related Components:** services/platform-api/app/modules/finance/
- **Alternatives:** A) Integrate banking/ERP APIs in v1; B) Keep Finance focused on pre-spend approval, receipt/tax ledger, and CSV/JSON export for external accounting.
- **Selected Decision:** Option B: Spend governance + tax-aware ledger + export.
- **Rationale:** Banking compliance (PCI/PSD2) is out of scope for an internal office operations platform.
- **Required Changes:** Document explicit boundary in docs/product.md and provide clean tax/variance report outputs.
- **Acceptance Criteria:** Accountants can export net/tax/gross + adjustment totals per currency/period.
- **Verification Method:** Finance report endpoint tests.
- **Potential Regressions:** Users expecting automated bank wire transfers; set expectations clearly in UI labels.

### Q-012: How should historical records behave when an organization disables a module or offboards an employee?

- **ID:** `Q-012`
- **Question:** How should historical records behave when an organization disables a module or offboards an employee?
- **Current Behavior:** Module disable preserves data (core/modules.py:6), whereas knowledge DELETE hard-deletes chunks (api/knowledge.py:248) and offboarding does not exist.
- **Expected Behavior:** Adopt a universal non-destructive history policy: disabling modules, offboarding members, or retiring documents never destroys historical audit/financial/citation provenance.
- **Requirement Source:** ADR-0021; ADR-0022; ADR-0024
- **Related Components:** core/modules.py; core/api_org.py; ai-agent/app/api/knowledge.py
- **Alternatives:** A) Cascade hard-delete on offboard/delete; B) Soft-deactivate/soft-archive with explicit audited purge only for compliance.
- **Selected Decision:** Option B: Soft-deactivate/soft-archive default across all domains.
- **Rationale:** Financial audits, incident forensics, and AI citation links break irreparably under hard cascade deletes.
- **Required Changes:** Implement soft-archive for Knowledge Documents and non-destructive atomic offboarding for Memberships.
- **Acceptance Criteria:** Re-enabling module or inspecting past finance/AI records after offboarding/archiving succeeds with intact attribution.
- **Verification Method:** test_offboarding.py + test_knowledge.py::test_soft_archive_and_explicit_purge.
- **Potential Regressions:** Storage growth over years; mitigated by explicit retention cleanup jobs for ephemeral sessions/outbox rows.

### Q-013: What performance SLOs must OfficeFlow sustain for its ~100-employee target?

- **ID:** `Q-013`
- **Question:** What performance SLOs must OfficeFlow sustain for its ~100-employee target?
- **Current Behavior:** scripts/perf_probe.py measured p95 4.8-8.8ms sequential and 72-121ms at 10 concurrent clients (95-166 req/s) on 1 API process, but AI latency was only measured with fake LLM (33ms).
- **Expected Behavior:** Target p95 < 150ms for platform CRUD at 10 concurrent users, zero double-bookings under 50 concurrent attempts, and bounded < 20s p95 real-Ollama latency per turn with zero core API degradation.
- **Requirement Source:** docs/implementation-status.md; ADR-0024
- **Related Components:** scripts/perf_probe.py; services/ai-agent/app/providers/llm.py
- **Alternatives:** A) Unbounded latency; B) Documented SLOs verified via perf_probe + real Ollama latency measurements.
- **Selected Decision:** Option B: Measure and publish both platform CRUD and real local Ollama latency budgets.
- **Rationale:** Sets realistic timeout budgets (ingress proxy timeout, frontend UX, worker leases).
- **Required Changes:** Record real Ollama qwen3:4b-instruct + mxbai-embed-large latency during evaluation and verify proxy/client timeouts accommodate it.
- **Acceptance Criteria:** Platform CRUD p95 < 150ms; real Ollama eval completes cleanly within llm_timeout.
- **Verification Method:** scripts/perf_probe.py + timed real Ollama eval run.
- **Potential Regressions:** Default nginx/ingress 60s timeout clipping slow CPU-only inference; document AI timeout tuning.

### Q-014: Should OfficeFlow enforce strict API versioning and OpenAPI contract stability?

- **ID:** `Q-014`
- **Question:** Should OfficeFlow enforce strict API versioning and OpenAPI contract stability?
- **Current Behavior:** Both platform-api and ai-agent commit generated OpenAPI schemas and enforce contract checks in CI, generating apps/web/src/api/platform.d.ts and ai.d.ts.
- **Expected Behavior:** Maintain strict /api/v1 and /ai/v1 backwards compatibility for all v1 reengineering additions (additive optional fields, default tax_jurisdiction='NONE') and regenerate OpenAPI + TS types.
- **Requirement Source:** ADR-0018; .github/workflows/
- **Related Components:** packages/; apps/web/src/api/platform.d.ts; apps/web/src/api/ai.d.ts
- **Alternatives:** A) Break existing v1 response shapes; B) Strictly additive v1 schema evolution with automated OpenAPI/TS regeneration.
- **Selected Decision:** Option B: Additive v1 evolution verified by OpenAPI contract checks.
- **Rationale:** Prevents breaking n8n workflows, external webhook/API-token consumers, and typed web clients.
- **Required Changes:** Update OpenAPI snapshots and TS generated types whenever new endpoints (offboard, manifest, tax/adjustments) are added.
- **Acceptance Criteria:** OpenAPI check and tsc --noEmit pass with exit code 0.
- **Verification Method:** CI OpenAPI diff check + npm run typecheck.
- **Potential Regressions:** Forgetting to regenerate platform.d.ts after backend schema change; caught automatically by CI.

### Q-015: How are legal licensing constraints around n8n handled for commercial self-hosted customers?

- **ID:** `Q-015`
- **Question:** How are legal licensing constraints around n8n handled for commercial self-hosted customers?
- **Current Behavior:** docs/n8n-licensing.md documents n8n's Sustainable Use License; n8n is already an optional Compose profile.
- **Expected Behavior:** Keep n8n strictly optional (zero core platform dependency) so organizations with internal use comply with SUL and SaaS/white-label operators can disable n8n completely.
- **Requirement Source:** docs/n8n-licensing.md; ADR-0016; ADR-0025
- **Related Components:** infrastructure/compose/docker-compose.yml; automation/n8n/
- **Alternatives:** A) Embed n8n inside core runtime; B) Keep n8n isolated as an optional integration profile communicating solely via public API/webhooks.
- **Selected Decision:** Option B: Optional externalized n8n profile.
- **Rationale:** Eliminates licensing entanglement while giving self-hosted companies low-code customization.
- **Required Changes:** Verify every core workflow works identically with n8n stopped.
- **Acceptance Criteria:** Platform pytest + E2E run cleanly with n8n profile disabled.
- **Verification Method:** Compose run without --profile automation.
- **Potential Regressions:** Users assuming n8n is required for email/Telegram; clarify in docs/operations.md.

### Q-016: What audit trail guarantees are required across all business domains for enterprise compliance?

- **ID:** `Q-016`
- **Question:** What audit trail guarantees are required across all business domains for enterprise compliance?
- **Current Behavior:** audit.audit_events records append-only events via core/audit.py, but some operations (offboarding cascades, finance adjustments, knowledge soft-archive/purge, secret rotation) are missing or un-audited.
- **Expected Behavior:** Every security-sensitive, financial, RBAC, lifecycle, and destructive/archival mutation must append an immutable audit_events row with actor_user_id, organization_id, correlation_id, entity_type/id, and structured delta.
- **Requirement Source:** ADR-0001; ADR-0022; ADR-0023
- **Related Components:** services/platform-api/app/core/audit.py; services/platform-api/app/core/models.py
- **Alternatives:** A) Best-effort logging only; B) Mandatory transactional DB audit_events row on all sensitive mutations.
- **Selected Decision:** Option B: Transactional append-only audit_events inside the mutating DB transaction.
- **Rationale:** Guarantees an audit record can never be lost if the mutation commits, nor forged if it rolls back.
- **Required Changes:** Emit audit events for offboarding, finance adjustments, tax changes, module lifecycle transitions, and inventory custody transfers.
- **Acceptance Criteria:** Every new P0/P1 mutation test asserts the corresponding audit_events row exists.
- **Verification Method:** Backend pytest audit assertions across all modules.
- **Potential Regressions:** Audit table growth over time; mitigated by composite (organization_id, created_at) index and partition-ready schema.

---

## 4.2 Architecture & Modularity

### Q-017: Why keep a Modular Monolith (platform-api) + separate ai-agent instead of splitting into 6 microservices?

- **ID:** `Q-017`
- **Question:** Why keep a Modular Monolith (platform-api) + separate ai-agent instead of splitting into 6 microservices?
- **Current Behavior:** Baseline uses 2 services (platform-api + ai-agent) sharing 1 PostgreSQL cluster with isolated DB roles.
- **Expected Behavior:** Retain Modular Monolith + separate AI service while enforcing strict internal module boundaries via SDK and AST tests.
- **Requirement Source:** ADR-0001; ADR-0017; audit/ARCHITECTURE_TO_BE.md
- **Related Components:** services/platform-api/; services/ai-agent/
- **Alternatives:** A) Split into 6 microservices; B) Merge ai-agent into platform-api; C) Keep modular monolith + separate ai-agent.
- **Selected Decision:** Option C: Modular monolith + separate AI service.
- **Rationale:** Preserves single-transaction outbox/audit consistency inside platform-api while isolating GPU/LangGraph/pgvector dependencies and blast radius in ai-agent.
- **Required Changes:** Enforce internal module boundaries with AST lint tests instead of network hops.
- **Acceptance Criteria:** Zero cross-module ORM imports; ai-agent DB role remains denied CONNECT on officeflow DB.
- **Verification Method:** test_module_boundaries.py + DB role isolation test.
- **Potential Regressions:** Gradual re-coupling inside the monolith if CI boundary checks are bypassed; prevent by running AST check in platform.yml.

### Q-018: How do we eliminate the raw SQL leak from core/observability.py into booking.calendar_sync_issues?

- **ID:** `Q-018`
- **Question:** How do we eliminate the raw SQL leak from core/observability.py into booking.calendar_sync_issues?
- **Current Behavior:** services/platform-api/app/core/observability.py:112 hardcodes SELECT count(*) FROM booking.calendar_sync_issues WHERE status = 'OPEN'.
- **Expected Behavior:** Core observability must never reference any domain module schema; modules register metric providers via ModuleSpec.
- **Requirement Source:** ADR-0019; ADR-0021; C-001
- **Related Components:** services/platform-api/app/core/observability.py; app/core/modules.py; app/modules/booking/__init__.py
- **Alternatives:** A) Guard hardcoded SQL with try/except; B) Add metric_providers callback registry on ModuleSpec.
- **Selected Decision:** Option B: Metric provider registry on ModuleSpec.
- **Rationale:** Allows booking, inventory, and any future module to expose Prometheus gauges without Core knowing they exist.
- **Required Changes:** Add metric_providers to ModuleSpec, move calendar_sync_issues query into booking module registration, and loop registered providers in observability.py.
- **Acceptance Criteria:** core/observability.py contains zero references to 'booking.' and /metrics still exports calendar sync open count.
- **Verification Method:** test_module_boundaries.py + /metrics endpoint test.
- **Potential Regressions:** Slow custom module SQL stalling /metrics scrape; mitigated by keeping existing SET LOCAL statement_timeout = 2000.

### Q-019: How do we break the illegal private/ORM coupling from Food into Finance?

- **ID:** `Q-019`
- **Question:** How do we break the illegal private/ORM coupling from Food into Finance?
- **Current Behavior:** food/service.py:247,799-800,896-897 imports finance._category, finance._cancel, ExpenseRequest, and calls db.get(ExpenseRequest, ..., with_for_update=True).
- **Expected Behavior:** Food must never import Finance private functions or ORM models; all Food->Finance calls go through a clean public Finance facade / Core service registry.
- **Requirement Source:** ADR-0021; C-002; D-033
- **Related Components:** services/platform-api/app/modules/food/service.py; app/modules/finance/
- **Alternatives:** A) Replace with async outbox only (leaves race window on cancel); B) Register a typed FinanceFacade in Core service registry exposing verify_category, create_request, cancel_request.
- **Selected Decision:** Option B: Public typed FinanceFacade registered in Core.
- **Rationale:** Preserves transactional atomicity when cancelling a FoodSession while completely encapsulating Finance ORM tables.
- **Required Changes:** Create FinanceFacade public interface, register it from finance module, update food/service.py to call the facade, and add AST import test.
- **Acceptance Criteria:** Zero imports of app.modules.finance.models or underscore-prefixed symbols from food/service.py.
- **Verification Method:** test_module_boundaries.py + test_food.py.
- **Potential Regressions:** None-facade lookup when finance is disabled; facade explicitly checks modules.is_enabled('finance').

### Q-020: How should peer modules (Booking, Food, Finance) validate event_id references without directly importing events.service?

- **ID:** `Q-020`
- **Question:** How should peer modules (Booking, Food, Finance) validate event_id references without directly importing events.service?
- **Current Behavior:** booking/service.py:156, finance/service.py:559, and food/service.py:275 import app.modules.events.service directly inside function bodies.
- **Expected Behavior:** Core provides a lightweight domain-reference resolver registry (e.g., resolve_reference('event', db, ctx, event_id)) implemented by Events on registration.
- **Requirement Source:** ADR-0021; V-04; D-027
- **Related Components:** app/core/modules.py; app/modules/events/; booking/service.py; finance/service.py; food/service.py
- **Alternatives:** A) Keep direct peer service imports; B) Core reference resolver registry.
- **Selected Decision:** Option B: Core reference resolver registry.
- **Rationale:** Eliminates direct Python imports between peer domain packages and handles disabled Events cleanly.
- **Required Changes:** Add register_reference_validator in Core and switch booking/food/finance event validation to it.
- **Acceptance Criteria:** AST boundary test confirms zero direct app.modules.<other> imports across all peer modules.
- **Verification Method:** test_module_boundaries.py + existing booking/food/finance/events test suites.
- **Potential Regressions:** Slight indirection during IDE jump-to-definition; mitigated by clean typed protocol.

### Q-021: Should cross-schema domain Foreign Keys (booking->events, food->finance) be removed now or staged?

- **ID:** `Q-021`
- **Question:** Should cross-schema domain Foreign Keys (booking->events, food->finance) be removed now or staged?
- **Current Behavior:** booking.bookings has FK to events.events; food.sessions has FK to finance.expense_requests (and events.events); finance.expense_requests has FK to events.events.
- **Expected Behavior:** Keep existing composite FKs inside the single officeflow DB for referential integrity today, while prohibiting cross-module ORM queries and ensuring new custom modules (inventory) hold zero FKs into peer domain schemas.
- **Requirement Source:** ADR-0002; ADR-0021; V-03
- **Related Components:** booking/models.py:88-92; food/models.py:149; finance/models.py
- **Alternatives:** A) Drop all cross-schema FKs immediately (risks dangling IDs if migration bugs occur); B) Keep existing FKs in single DB, ban new peer-domain FKs, and enforce service-layer encapsulation.
- **Selected Decision:** Option B: Pragmatic single-DB referential integrity for existing 4 modules; zero peer FKs for new SDK modules.
- **Rationale:** Dropping existing DB FKs adds migration risk with little benefit inside a modular monolith, whereas forbidding new peer FKs keeps custom modules 100% detachable.
- **Required Changes:** Document FK policy in ADR-0021 and ensure inventory module only references core.organizations/identity.users.
- **Acceptance Criteria:** inventory module has zero FKs to events/booking/food/finance; all existing FK tests stay green.
- **Verification Method:** Schema inspection test + Alembic upgrade/downgrade roundtrip.
- **Potential Regressions:** Deleting an event row physically would fail FK; prevented because events are never hard-deleted (CANCELLED only).

### Q-022: How do custom modules declare RBAC permissions without modifying core/permissions.py?

- **ID:** `Q-022`
- **Question:** How do custom modules declare RBAC permissions without modifying core/permissions.py?
- **Current Behavior:** core/permissions.py:16-106 defines a closed Perm(StrEnum) and static ROLE_PERMISSIONS dict.
- **Expected Behavior:** Core supports registering string-typed module permissions + default role bindings via ModuleSpec.permissions while preserving Perm enum backwards compatibility.
- **Requirement Source:** ADR-0021; C-003; D-003
- **Related Components:** services/platform-api/app/core/permissions.py; app/core/modules.py; app/core/context.py
- **Alternatives:** A) Require editing core/permissions.py; B) Dynamic permission registry merged into effective role permissions at module registration.
- **Selected Decision:** Option B: Dynamic permission registry in Core.
- **Rationale:** Enables plug-and-play modules like inventory (inventory.view, inventory.manage) with zero Core file edits.
- **Required Changes:** Add register_permissions() in core/permissions.py invoked by modules.register(spec) and include dynamic perms in TenantContext.can() and /organizations/current/me.
- **Acceptance Criteria:** inventory permissions enforce 403/200 accurately and appear in /me without touching core/permissions.py.
- **Verification Method:** test_modules.py + test_inventory.py.
- **Potential Regressions:** Permission name collisions across modules; prevent by enforcing '<module_id>.' prefix validation on register().

### Q-023: How should Core Telegram default group events avoid hardcoding events.* names?

- **ID:** `Q-023`
- **Question:** How should Core Telegram default group events avoid hardcoding events.* names?
- **Current Behavior:** core/telegram.py:627 hardcodes DEFAULT_GROUP_EVENTS = frozenset({'events.event_published', 'events.event_cancelled'}).
- **Expected Behavior:** Read default group notification event names dynamically from registered ModuleSpec.default_group_events.
- **Requirement Source:** ADR-0021; D-004; V-06
- **Related Components:** services/platform-api/app/core/telegram.py; app/core/modules.py; app/modules/events/__init__.py
- **Alternatives:** A) Leave hardcoded in core/telegram.py; B) Compute dynamically from registered ModuleSpec declarations.
- **Selected Decision:** Option B: Compute dynamically from ModuleSpec.
- **Rationale:** Removes another Core-to-Events leak and lets new modules opt into Telegram group notifications cleanly.
- **Required Changes:** Add default_group_events to ModuleSpec; declare events.event_published/cancelled in events module; query modules registry in telegram.py.
- **Acceptance Criteria:** core/telegram.py contains no hardcoded 'events.' strings; existing Telegram tests pass unchanged.
- **Verification Method:** test_telegram.py + test_module_boundaries.py.
- **Potential Regressions:** Calling telegram helper before modules are registered in unit tests; handle empty set gracefully.

### Q-024: How should Alembic and SQLAlchemy discover module ORM models cleanly?

- **ID:** `Q-024`
- **Question:** How should Alembic and SQLAlchemy discover module ORM models cleanly?
- **Current Behavior:** services/platform-api/app/db_models.py:11-14 statically imports booking, events, finance, and food models.
- **Expected Behavior:** Auto-discover module models via registered modules package loader so adding a module package under app/modules/ automatically registers its metadata.
- **Requirement Source:** ADR-0021; D-005; V-10
- **Related Components:** services/platform-api/app/db_models.py; app/modules/__init__.py
- **Alternatives:** A) Keep manual list in db_models.py; B) Dynamic pkgutil discovery of app.modules.*.models.
- **Selected Decision:** Option B: Dynamic module discovery with deterministic ordering.
- **Rationale:** Reduces boilerplate and prevents forgetting a module's models during Alembic autogenerate.
- **Required Changes:** Load module specs and models deterministically via app/modules registry.
- **Acceptance Criteria:** Adding app/modules/inventory/models.py is picked up automatically by Base.metadata.
- **Verification Method:** Alembic migration check + pytest.
- **Potential Regressions:** Import order cycle if a module imports core before core finishes init; prevent by lazy router_factory.

### Q-025: What formal lifecycle states should a module configuration support per organization?

- **ID:** `Q-025`
- **Question:** What formal lifecycle states should a module configuration support per organization?
- **Current Behavior:** core.module_configurations only stores enabled: bool and settings: JSONB (core/models.py:224-239).
- **Expected Behavior:** Support explicit lifecycle state INSTALLED -> ENABLED <-> DISABLED -> ARCHIVED with lifecycle hooks on_enable/on_disable and audit trails.
- **Requirement Source:** ADR-0021; D-007
- **Related Components:** services/platform-api/app/core/models.py; app/core/modules.py
- **Alternatives:** A) Boolean flag only; B) Add lifecycle_state column synchronized with enabled boolean for backwards compatibility.
- **Selected Decision:** Option B: Explicit lifecycle_state synchronized with enabled flag.
- **Rationale:** Supports archival/off-ramping cleanly without breaking existing API clients reading 'enabled'.
- **Required Changes:** Add lifecycle_state + updated_at columns (with Alembic migration), lifecycle hook invocation, and transition guards.
- **Acceptance Criteria:** Illegal transitions (e.g. ENABLED -> ARCHIVED directly) return 409; existing enabled=true/false API remains backwards compatible.
- **Verification Method:** test_modules.py lifecycle transition tests.
- **Potential Regressions:** Hook raising an exception mid-enable leaving partial state; run on_enable inside the same DB transaction so rollback is atomic.

### Q-026: How should platform-api advertise enabled modules, UI navigation, and AI tools to clients?

- **ID:** `Q-026`
- **Question:** How should platform-api advertise enabled modules, UI navigation, and AI tools to clients?
- **Current Behavior:** Frontend (App.tsx, AppShell.tsx) and AI Agent (tools/catalog.py) hardcode the 4 modules.
- **Expected Behavior:** Expose GET /api/v1/modules/manifest returning each enabled module's id, version, lifecycle_state, ui_manifest (route, label_key, icon, permissions), and ai_tools metadata.
- **Requirement Source:** ADR-0021; D-006; D-050; D-060
- **Related Components:** services/platform-api/app/core/api_platform.py; apps/web/src/layout/AppShell.tsx; services/ai-agent/app/tools/catalog.py
- **Alternatives:** A) Hardcode in 3 repos; B) Tenant-scoped /api/v1/modules/manifest endpoint.
- **Selected Decision:** Option B: Backend-driven module manifest.
- **Rationale:** Single source of truth for enabled modules across web SPA, Mini App, and AI service.
- **Required Changes:** Add ui_manifest and ai_tools descriptors to ModuleSpec and serve them via GET /api/v1/modules/manifest filtered by org enablement and caller permissions.
- **Acceptance Criteria:** Enabling inventory immediately surfaces it in /api/v1/modules/manifest for authorized users.
- **Verification Method:** test_modules.py + apps/web Vitest nav tests.
- **Potential Regressions:** Leaking admin-only module metadata to regular employees; filter manifest entries by caller permissions.

### Q-027: How do we guarantee secret rotation covers EVERY module-owned encrypted column automatically?

- **ID:** `Q-027`
- **Question:** How do we guarantee secret rotation covers EVERY module-owned encrypted column automatically?
- **Current Behavior:** core/jobs.py:92-113 hardcodes WebhookSubscription only, silently skipping booking.CalendarConnection.credentials (booking/calendar_admin.py:98).
- **Expected Behavior:** Core provides a secret_rotators registry invoked by secrets.reencrypt; every module storing AES-GCM ciphertext registers its rotator in ModuleSpec.
- **Requirement Source:** ADR-0012; ADR-0021; ADR-0022; C-032
- **Related Components:** services/platform-api/app/core/jobs.py; app/core/modules.py; app/modules/booking/calendar_admin.py
- **Alternatives:** A) Hardcode booking table in core/jobs.py; B) Register secret_rotators callbacks in ModuleSpec/Core.
- **Selected Decision:** Option B: Extensible secret_rotators registry.
- **Rationale:** Fixes C-032 cleanly without violating Core->Booking isolation and prevents future modules from repeating the same bug.
- **Required Changes:** Register WebhookSubscription rotator in Core and CalendarConnection rotator from booking module; return per-target counts from reencrypt_secrets.
- **Acceptance Criteria:** Rotating OFFICEFLOW_SECRETS_KEYS re-encrypts both WebhookSubscription and CalendarConnection rows; removing old key still decrypts cleanly.
- **Verification Method:** test_booking.py::test_secret_rotation_reencrypts_calendar_credentials.
- **Potential Regressions:** Batch size starvation if one table has many rows; process each registered rotator with bounded batch limit.

### Q-028: Should platform-worker remain a separate process from platform-api?

- **ID:** `Q-028`
- **Question:** Should platform-worker remain a separate process from platform-api?
- **Current Behavior:** platform-worker runs app/worker.py in its own container/process polling outbox deliveries, webhooks, emails, Telegram, and scheduled jobs.
- **Expected Behavior:** Keep platform-worker as a separate process/container so long-running jobs and retries never compete with FastAPI request threads or duplicate schedulers across API replicas.
- **Requirement Source:** ADR-0006; ADR-0009
- **Related Components:** services/platform-api/app/worker.py; infrastructure/compose/docker-compose.yml
- **Alternatives:** A) Run background loops inside FastAPI lifespan; B) Dedicated platform-worker process.
- **Selected Decision:** Option B: Dedicated platform-worker process.
- **Rationale:** Prevents scheduler contention and isolates webhook/SMTP latency from user-facing API latency.
- **Required Changes:** Keep worker container in Compose and Helm, adding clean shutdown signal handling and lease-based webhook dispatch.
- **Acceptance Criteria:** Scaling platform-api to 2+ replicas does not duplicate worker loops; worker handles SIGTERM cleanly.
- **Verification Method:** Worker unit tests + Compose multi-container check.
- **Potential Regressions:** Forgetting to start worker in local dev causes outbox lag; documented clearly in README and monitored via outbox_pending gauge.

### Q-029: How should core/api_platform.py and /readyz verify full dependency health without false positives?

- **ID:** `Q-029`
- **Question:** How should core/api_platform.py and /readyz verify full dependency health without false positives?
- **Current Behavior:** platform-api /readyz checks PostgreSQL connectivity; ai-agent /readyz checks officeflow_ai DB, without verifying Ollama model/embedding dimension compatibility.
- **Expected Behavior:** platform-api /readyz verifies PostgreSQL; ai-agent /readyz verifies PostgreSQL and reports Ollama reachability/status (degraded vs ready) without crashing core platform.
- **Requirement Source:** ADR-0019; ADR-0024
- **Related Components:** services/platform-api/app/main.py; services/ai-agent/app/main.py
- **Alternatives:** A) Fail platform-api readyz if Ollama is down (violates INV-REL-03); B) Keep platform-api independent and expose Ollama status on ai-agent /readyz.
- **Selected Decision:** Option B: Independent readiness probes with explicit Ollama diagnostics on ai-agent.
- **Rationale:** Ensures Ollama downtime never takes down platform-api while surfacing model misconfiguration immediately.
- **Required Changes:** Add lightweight Ollama model check on ai-agent diagnostics/readiness endpoint.
- **Acceptance Criteria:** Stopping Ollama leaves platform-api /readyz 200 OK while ai-agent clearly reports LLM unavailable.
- **Verification Method:** E2E scenario J + ai-agent readiness test.
- **Potential Regressions:** Slow Ollama probe blocking /readyz; cap probe timeout at 2s and cache briefly.

### Q-030: How do we enforce architectural boundary rules permanently in CI so coupling regressions cannot sneak back in?

- **ID:** `Q-030`
- **Question:** How do we enforce architectural boundary rules permanently in CI so coupling regressions cannot sneak back in?
- **Current Behavior:** No automated architectural import check exists in services/platform-api/tests/.
- **Expected Behavior:** Add a fast AST-based test_module_boundaries.py asserting: (1) core never imports app.modules.* or embeds domain schema SQL; (2) no module imports another module's models or private helpers.
- **Requirement Source:** ADR-0021; INV-OWN-01; INV-OWN-02
- **Related Components:** services/platform-api/tests/test_module_boundaries.py
- **Alternatives:** A) Rely on code review; B) Automated AST boundary test executed in every pytest & CI run.
- **Selected Decision:** Option B: Automated AST boundary test.
- **Rationale:** Turns architectural invariants into hard red/green CI gates running in <50ms.
- **Required Changes:** Write AST scanner checking all files under services/platform-api/app/.
- **Acceptance Criteria:** Intentionally adding a forbidden cross-module ORM import fails pytest immediately.
- **Verification Method:** pytest services/platform-api/tests/test_module_boundaries.py.
- **Potential Regressions:** False positives on db_models.py or module registration bootstrap; explicitly allowlist only the bootstrap registry file.

### Q-031: How should services/ai-agent discover new platform module tools without breaking the strict tool allowlist invariant?

- **ID:** `Q-031`
- **Question:** How should services/ai-agent discover new platform module tools without breaking the strict tool allowlist invariant?
- **Current Behavior:** services/ai-agent/app/tools/catalog.py:63-263 hardcodes a static TOOLS dict.
- **Expected Behavior:** Keep a strict schema-validated allowlist engine (never arbitrary URLs/SQL/shell), and support safe read-only manifest tool descriptors verified against pinned path patterns and UUID validators.
- **Requirement Source:** ADR-0017; ADR-0021; D-050
- **Related Components:** services/ai-agent/app/tools/catalog.py; services/platform-api/app/core/api_platform.py
- **Alternatives:** A) Allow LLM to call arbitrary URLs (SSRF/RCE disaster); B) Static tools only; C) Allowlisted core tools + validated read-only manifest tool bindings.
- **Selected Decision:** Option C: Validated manifest tool bindings with strict path/UUID allowlisting.
- **Rationale:** Lets custom modules like inventory expose read tools (e.g. list_inventory) safely without reintroducing generic HTTP tools.
- **Required Changes:** Add manifest tool loader validating path prefix /api/v1/<module_id>/ and read-only method GET unless explicitly registered.
- **Acceptance Criteria:** AI agent can query inventory via allowlisted manifest tool while rejecting arbitrary paths.
- **Verification Method:** services/ai-agent/tests/test_tools.py.
- **Potential Regressions:** Stale manifest cache if module is disabled; respect short TTL and platform-api's own 403 module_disabled enforcement.

### Q-032: How do we manage the 36 mypy-ignored Python modules without halting feature delivery?

- **ID:** `Q-032`
- **Question:** How do we manage the 36 mypy-ignored Python modules without halting feature delivery?
- **Current Behavior:** 24 platform-api modules (pyproject.toml:61-87) and 12 ai-agent modules (pyproject.toml:67-81) have ignore_errors = true.
- **Expected Behavior:** Eliminate ignore_errors on high-risk modules (auth, org, finance, food, llm, retrieval, saver) during v1 reengineering and enforce a strict CI ratchet preventing any new module from being ignored.
- **Requirement Source:** ADR-0020; C-029; D-008; D-053
- **Related Components:** services/platform-api/pyproject.toml; services/ai-agent/pyproject.toml
- **Alternatives:** A) Leave all 36 ignored forever; B) Fix high-risk modules now and burn down the ignore list measurably.
- **Selected Decision:** Option B: Targeted burn-down of critical modules + strict ratchet.
- **Rationale:** Catches real Optional/None and SQLAlchemy typing bugs in security/money/LLM code paths.
- **Required Changes:** Fix typing issues in touched & critical modules and delete them from ignore_errors lists.
- **Acceptance Criteria:** mypy exits 0 with a materially smaller (or zero) ignore_errors list.
- **Verification Method:** mypy in services/platform-api and services/ai-agent.
- **Potential Regressions:** Over-annotating SQLAlchemy dynamic queries causing verbose casts; use SQLAlchemy 2 Mapped[] idioms cleanly.

### Q-033: Why keep PostgreSQL 16 + pgvector instead of introducing Redis, Kafka, or Elasticsearch?

- **ID:** `Q-033`
- **Question:** Why keep PostgreSQL 16 + pgvector instead of introducing Redis, Kafka, or Elasticsearch?
- **Current Behavior:** Baseline already uses PostgreSQL 16 + pgvector for OLTP, outbox queue, scheduler, rate limiting, FTS, and vector search.
- **Expected Behavior:** Keep single-engine PostgreSQL 16 + pgvector; do NOT add Redis, Kafka, or Elasticsearch for ~100-employee target scale.
- **Requirement Source:** audit/ARCHITECTURE_TO_BE.md; ADR-0006; ADR-0017
- **Related Components:** infrastructure/compose/docker-compose.yml; services/ai-agent/app/retrieval/search.py
- **Alternatives:** A) Add Redis + Kafka + Elasticsearch; B) Standardize on PostgreSQL 16 + pgvector.
- **Selected Decision:** Option B: Single-engine PostgreSQL 16 + pgvector.
- **Rationale:** Guarantees transactional outbox + transactional RAG ACL pre-filtering and single-tool DR backups with minimal RAM and ops overhead.
- **Required Changes:** Document scaling thresholds (e.g. partial HNSW vector index beyond 10k chunks) in ADR-0024.
- **Acceptance Criteria:** Full production stack runs with PostgreSQL as the sole stateful store.
- **Verification Method:** Compose stack verification + DR drill script.
- **Potential Regressions:** DB connection exhaustion if long HTTP calls hold transactions; fixed directly by lease-based webhook dispatch (D-056).

### Q-034: How should platform-api handle module settings schema evolution when a module adds new settings fields?

- **ID:** `Q-034`
- **Question:** How should platform-api handle module settings schema evolution when a module adds new settings fields?
- **Current Behavior:** core/modules.py:82-85 validates stored ModuleConfiguration.settings JSONB against spec.settings_model via Pydantic model_validate().
- **Expected Behavior:** Every new setting added to a module's settings_model MUST have a safe backwards-compatible default so existing JSONB rows validate without downtime.
- **Requirement Source:** ADR-0001; ADR-0021
- **Related Components:** services/platform-api/app/core/modules.py; app/modules/*/schemas.py
- **Alternatives:** A) Require data migration on every settings tweak; B) Enforce defaulted Pydantic fields + extra='forbid' validation on writes.
- **Selected Decision:** Option B: Defaulted Pydantic fields on read, strict validation on write.
- **Rationale:** Prevents rolling-upgrade crashes when older ModuleConfiguration JSONB lacks a newly added optional key.
- **Required Changes:** Add test validating empty {} settings against every registered ModuleSpec.settings_model.
- **Acceptance Criteria:** All registered modules pass spec.settings_model.model_validate({}).
- **Verification Method:** test_modules.py::test_all_module_settings_have_safe_defaults.
- **Potential Regressions:** Unknown legacy keys in JSONB breaking extra='forbid' on read; strip or migrate deprecated keys explicitly.

### Q-035: Should services/platform-api expose a single unified /api/v1/openapi.json including custom modules?

- **ID:** `Q-035`
- **Question:** Should services/platform-api expose a single unified /api/v1/openapi.json including custom modules?
- **Current Behavior:** FastAPI mounts all registered module routers under /api/v1 and exports one unified OpenAPI spec checked in CI.
- **Expected Behavior:** Keep unified /api/v1 OpenAPI generation automatically including every registered ModuleSpec router (including inventory).
- **Requirement Source:** ADR-0001; ADR-0018
- **Related Components:** services/platform-api/app/main.py; scripts/
- **Alternatives:** A) Separate OpenAPI per module; B) Unified /api/v1 OpenAPI schema.
- **Selected Decision:** Option B: Unified OpenAPI schema.
- **Rationale:** Simplifies frontend TypeScript type generation (openapi-typescript) and Swagger exploration.
- **Required Changes:** Regenerate OpenAPI snapshot and platform.d.ts after adding SDK/offboarding/tax/inventory endpoints.
- **Acceptance Criteria:** OpenAPI contract check passes with exit 0.
- **Verification Method:** Platform OpenAPI check script + web typecheck.
- **Potential Regressions:** Large OpenAPI diff noise; keep Pydantic schema names stable and clean.

### Q-036: How should cross-service correlation IDs propagate across Web -> AI Agent -> Platform API -> Worker -> n8n?

- **ID:** `Q-036`
- **Question:** How should cross-service correlation IDs propagate across Web -> AI Agent -> Platform API -> Worker -> n8n?
- **Current Behavior:** core/middleware.py and ai-agent/app/observability.py log correlation/request IDs in JSON, and ai-agent forwards request_id on platform calls.
- **Expected Behavior:** Standardize propagation of X-Request-ID / X-Correlation-ID (and optional W3C traceparent) end-to-end across Web, AI Agent, Platform API, Outbox, Webhooks, and n8n logs.
- **Requirement Source:** ADR-0019; D-068
- **Related Components:** services/platform-api/app/core/middleware.py; services/ai-agent/app/platform/client.py
- **Alternatives:** A) Full OpenTelemetry Collector deployment in v1; B) Lightweight header propagation in JSON logs now, OTel collector optional in v2.
- **Selected Decision:** Option B: End-to-end correlation ID + traceparent header propagation in structured JSON logs.
- **Rationale:** Delivers 90% of incident debugging value with zero extra infrastructure containers.
- **Required Changes:** Verify X-Request-ID is echoed in responses, forwarded by ai-agent platform client, and attached to OutboxEvent/WebhookDelivery headers.
- **Acceptance Criteria:** Single user request can be traced across ai-agent, platform-api, outbox, and webhook logs by one ID.
- **Verification Method:** Integration tests verifying header propagation.
- **Potential Regressions:** Malformed user-supplied X-Request-ID causing log injection; sanitize/cap length (<=64 alphanumeric/hyphen chars).

---

## 4.3 Data Integrity & Concurrency

### Q-037: How does OfficeFlow guarantee zero double-bookings under high concurrency?

- **ID:** `Q-037`
- **Question:** How does OfficeFlow guarantee zero double-bookings under high concurrency?
- **Current Behavior:** booking.bookings enforces PostgreSQL GiST ExcludeConstraint ex_bookings_no_overlap over (resource_id, period) WHERE status IN ('CONFIRMED','PENDING_EXTERNAL','SYNC_ERROR') (booking/models.py:104-110).
- **Expected Behavior:** Keep the GiST exclusion constraint as the absolute DB-level authority and translate IntegrityError cleanly to HTTP 409 booking_conflict.
- **Requirement Source:** ADR-0005; INV-DAT-02
- **Related Components:** services/platform-api/app/modules/booking/models.py; booking/service.py
- **Alternatives:** A) Application-level SELECT-then-INSERT check (race-prone); B) PostgreSQL GiST ExcludeConstraint.
- **Selected Decision:** Option B: Keep PostgreSQL GiST ExcludeConstraint.
- **Rationale:** Already proven under 50 concurrent clients yielding exactly 1 winner and 49 clean 409 conflicts.
- **Required Changes:** Preserve exclusion constraint across any booking schema updates and include SYNC_ERROR/PENDING_EXTERNAL.
- **Acceptance Criteria:** 50 concurrent booking attempts on identical slot produce 1 CONFIRMED and 49 409s.
- **Verification Method:** test_booking.py concurrency test + perf_probe.py.
- **Potential Regressions:** Half-open vs closed range edge case (back-to-back 10:00-11:00 and 11:00-12:00); TSTZRANGE '[)' correctly allows adjacent bookings.

### Q-038: How are race conditions prevented on capacity-limited Event RSVPs?

- **ID:** `Q-038`
- **Question:** How are race conditions prevented on capacity-limited Event RSVPs?
- **Current Behavior:** events/service.py acquires SELECT ... FOR UPDATE on the parent events.events row before counting ACCEPTED participants and inserting/updating RSVP.
- **Expected Behavior:** Maintain parent-row FOR UPDATE locking on all RSVP capacity transitions and verify capacity is freed immediately on DECLINED/CANCELLED or member offboarding.
- **Requirement Source:** ADR-0005; INV-DAT-03
- **Related Components:** services/platform-api/app/modules/events/service.py
- **Alternatives:** A) Optimistic version counter with retries; B) Pessimistic parent Event row lock.
- **Selected Decision:** Option B: Pessimistic parent Event row lock.
- **Rationale:** Lock duration is <5ms for ~100 employees and eliminates retry storms when a popular event opens.
- **Required Changes:** Ensure offboarding RSVP cancellation also acquires the parent Event lock cleanly.
- **Acceptance Criteria:** Concurrent RSVPs for last seat yield exactly 1 ACCEPTED and remaining 409 capacity_reached.
- **Verification Method:** test_events.py concurrent RSVP test.
- **Potential Regressions:** Deadlock if locking multiple events out of order during offboarding; always lock events ordered by event.id ASC.

### Q-039: How do we fix the race/mutation bug where changing Vendor.delivery_fee_minor alters already-open or locked FoodSessions?

- **ID:** `Q-039`
- **Question:** How do we fix the race/mutation bug where changing Vendor.delivery_fee_minor alters already-open or locked FoodSessions?
- **Current Behavior:** food/service.py:495-498 _fees() queries live Vendor.delivery_fee_minor on every compute(), contradicting MenuItem price snapshotting (food/service.py:159-160).
- **Expected Behavior:** Snapshot delivery_fee_minor and min_order_minor onto SessionVendor when the session is created (and store frozen values on FulfillmentGroup on lock) so vendor catalog edits only affect future sessions.
- **Requirement Source:** ADR-0008; C-031; D-032; INV-DAT-05
- **Related Components:** services/platform-api/app/modules/food/models.py; food/service.py
- **Alternatives:** A) Block vendor edits while any session is open; B) Snapshot delivery_fee_minor and min_order_minor onto SessionVendor.
- **Selected Decision:** Option B: Per-session snapshot on SessionVendor.
- **Rationale:** Consistent with MenuItem price snapshotting and lets office managers update vendor catalogs anytime without corrupting active/historical orders.
- **Required Changes:** Add delivery_fee_minor and min_order_minor columns to food.session_vendors (migration), populate from Vendor at link time, and read exclusively from snapshot in _fees() and eligibility checks.
- **Acceptance Criteria:** Updating Vendor.delivery_fee_minor from 100 to 500 after session creation/lock leaves session totals and linked finance request unchanged.
- **Verification Method:** test_food.py::test_vendor_delivery_fee_change_does_not_mutate_locked_session.
- **Potential Regressions:** Existing rows before migration lacking snapshot values; backfill from current Vendor values in Alembic migration.

### Q-040: Can concurrent order edits and deadline auto-locking corrupt a FoodSession?

- **ID:** `Q-040`
- **Question:** Can concurrent order edits and deadline auto-locking corrupt a FoodSession?
- **Current Behavior:** food/service.py locks the parent FoodSession row with FOR UPDATE during order mutations and lock() transitions.
- **Expected Behavior:** Every OrderLine/SharedItem mutation and deadline lock job must acquire FOR UPDATE on FoodSession and verify status == 'OPEN' under lock.
- **Requirement Source:** ADR-0005; ADR-0008
- **Related Components:** services/platform-api/app/modules/food/service.py; food/jobs.py
- **Alternatives:** A) Check deadline timestamp without lock; B) Lock FoodSession row FOR UPDATE on both order writes and lock job.
- **Selected Decision:** Option B: Row-level FOR UPDATE lock on FoodSession.
- **Rationale:** Guarantees strict serialization: either the order lands before LOCKED (and is included in totals) or receives 409 session_locked.
- **Required Changes:** Audit all order/shared-item endpoints and food/jobs.py to confirm FOR UPDATE lock precedes status check.
- **Acceptance Criteria:** Concurrent order placement vs lock() never produces an OrderLine omitted from FulfillmentGroup subtotal.
- **Verification Method:** test_food.py deadline lock & concurrency tests.
- **Potential Regressions:** Deadline job blocking if many sessions expire simultaneously; use SKIP LOCKED in batch query.

### Q-041: How are concurrent finance approval decisions and expense recordings serialized?

- **ID:** `Q-041`
- **Question:** How are concurrent finance approval decisions and expense recordings serialized?
- **Current Behavior:** finance/service.py acquires FOR UPDATE on the ExpenseRequest row before approving, rejecting, cancelling, or recording expenses.
- **Expected Behavior:** Maintain ExpenseRequest FOR UPDATE serialization across approvals, expense records, AND new post-completion ExpenseAdjustments.
- **Requirement Source:** ADR-0005; ADR-0007; ADR-0023
- **Related Components:** services/platform-api/app/modules/finance/service.py
- **Alternatives:** A) Lock ApprovalStep only; B) Always lock parent ExpenseRequest row first.
- **Selected Decision:** Option B: Always lock parent ExpenseRequest row first.
- **Rationale:** Provides a single total lock ordering per request, preventing deadlocks between concurrent approvers, cancellation, and expense recording.
- **Required Changes:** Apply FOR UPDATE on ExpenseRequest inside record_adjustment() as well.
- **Acceptance Criteria:** Two concurrent approvers on the same step result in 1 APPROVED and 1 clean 409 invalid_state.
- **Verification Method:** test_finance.py + test_finance_tax.py.
- **Potential Regressions:** None if single-request lock order is preserved consistently.

### Q-042: Does holding PostgreSQL FOR UPDATE locks during outbound webhook HTTP calls threaten DB stability?

- **ID:** `Q-042`
- **Question:** Does holding PostgreSQL FOR UPDATE locks during outbound webhook HTTP calls threaten DB stability?
- **Current Behavior:** core/webhooks.py:352-390 explicitly holds the row lock open across the entire outbound httpx POST call (up to 5s per delivery).
- **Expected Behavior:** Never hold a PostgreSQL transaction/lock open during network I/O; claim due webhook rows with a short lease transaction, release DB connection, perform HTTP, then persist result.
- **Requirement Source:** ADR-0025; C-025; D-056; INV-REL-04
- **Related Components:** services/platform-api/app/core/webhooks.py; core/models.py (migration)
- **Alternatives:** A) Keep lock across HTTP; B) Lease-based claiming (locked_until column) with two short transactions.
- **Selected Decision:** Option B: Lease-based webhook claiming.
- **Rationale:** Prevents a slow or hanging external webhook endpoint from exhausting PostgreSQL connections across workers.
- **Required Changes:** Add locked_until (or claim timestamp) on integration.webhook_deliveries, claim with SKIP LOCKED + commit, send HTTP, update status + commit.
- **Acceptance Criteria:** Slow webhook endpoint does not hold open PostgreSQL locks/transactions during HTTP wait; parallel workers never double-send within lease.
- **Verification Method:** test_webhooks.py::test_webhook_http_runs_outside_db_lock.
- **Potential Regressions:** Worker crash mid-HTTP leaves row leased until locked_until expires (e.g. 60s), after which another worker safely retries; acceptable at-least-once semantics with X-OfficeFlow-Delivery-Id.

### Q-043: How does OfficeFlow prevent duplicate HTTP mutations from retried client/AI requests?

- **ID:** `Q-043`
- **Question:** How does OfficeFlow prevent duplicate HTTP mutations from retried client/AI requests?
- **Current Behavior:** core/idempotency.py stores Idempotency-Key records per (organization_id, scope, key) in core.idempotency_keys; AI agent sends deterministic step idempotency keys.
- **Expected Behavior:** Ensure idempotency keys hash the canonical request payload (returning 409 if the same key is reused with different parameters) and cover all critical write endpoints including offboarding and adjustments.
- **Requirement Source:** ADR-0005; D-009
- **Related Components:** services/platform-api/app/core/idempotency.py; services/ai-agent/app/agents/service.py
- **Alternatives:** A) Best-effort client deduplication; B) Server-side Idempotency-Key storage with request hash verification and Prometheus conflict metrics.
- **Selected Decision:** Option B: Server-side payload-hashed idempotency with telemetry.
- **Rationale:** Protects financial requests, bookings, food orders, and AI confirmations against double-clicks and network retries.
- **Required Changes:** Emit idempotency hit/conflict counters and wire Idempotency-Key support on new write endpoints (adjustments, offboarding).
- **Acceptance Criteria:** Replaying identical Idempotency-Key returns original response; reusing key with altered body returns 409.
- **Verification Method:** platform-api idempotency tests + AI confirmation replay test.
- **Potential Regressions:** Concurrent identical requests racing before first commit; unique constraint on (org_id, scope, key) catches race cleanly.

### Q-044: Can concurrent role edits or offboarding race to remove the last active ORG_ADMIN?

- **ID:** `Q-044`
- **Question:** Can concurrent role edits or offboarding race to remove the last active ORG_ADMIN?
- **Current Behavior:** api_org.py:308 locks the core.organizations row with FOR UPDATE before checking _admin_count(), but _admin_count() misses department_id IS NULL (api_org.py:291-297).
- **Expected Behavior:** Lock core.organizations row FOR UPDATE on replace_roles, member deactivation, AND offboarding, and check _admin_count() strictly for (role=ORG_ADMIN, department_id IS NULL, status=ACTIVE).
- **Requirement Source:** ADR-0022; C-033; INV-SEC-01
- **Related Components:** services/platform-api/app/core/api_org.py
- **Alternatives:** A) Check without lock (races under 2 concurrent admin demotions); B) Serialize on Organization FOR UPDATE + strict org-wide admin predicate.
- **Selected Decision:** Option B: Org-row lock + strict org-wide admin filter.
- **Rationale:** Mathematically eliminates both the concurrency race and the department-scoped admin bypass.
- **Required Changes:** Add RoleAssignment.department_id.is_(None) to _admin_count(), forbid dept-scoped ORG_ADMIN, and acquire org lock in offboard().
- **Acceptance Criteria:** Two concurrent requests demoting the last 2 admins leave at least 1 active org-wide ORG_ADMIN (second gets 409 last_admin).
- **Verification Method:** test_tenancy.py::test_last_admin_guard_requires_org_wide_admin + offboarding test.
- **Potential Regressions:** Org-row lock serializing role updates; negligible contention since admin role changes are rare.

### Q-045: How is integer money conservation guaranteed across Food splits and Finance tax calculations?

- **ID:** `Q-045`
- **Question:** How is integer money conservation guaranteed across Food splits and Finance tax calculations?
- **Current Behavior:** food/allocation.py implements Hamilton largest-remainder integer splitting; finance/models.py uses integer minor units without tax breakdown yet.
- **Expected Behavior:** All monetary fields stay integer minor units (no floats/Decimals in DB); Food splits satisfy sum(parts)==total and Finance tax records satisfy DB check gross == net + tax.
- **Requirement Source:** ADR-0008; ADR-0023; INV-DAT-04; INV-DAT-07
- **Related Components:** modules/food/allocation.py; modules/finance/tax.py; modules/finance/models.py
- **Alternatives:** A) Use floating point NUMERIC with rounding drift; B) Pure integer minor units + DB check constraints + property tests.
- **Selected Decision:** Option B: Pure integer minor units + DB conservation checks.
- **Rationale:** Guarantees zero lost or invented kopecks/cents across every ledger aggregation.
- **Required Changes:** Add DB CheckConstraint amount_minor == net_amount_minor + tax_amount_minor on finance.expense_records and test edge-case remainders.
- **Acceptance Criteria:** Property tests across 1..10000 minor units show zero conservation errors.
- **Verification Method:** test_allocation.py + test_finance_tax.py.
- **Potential Regressions:** Currencies with 0 or 3 minor digits (JPY, KWD); document minor-unit scaling per ISO-4217 currency in UI formatter.

### Q-046: How do Alembic migrations guarantee zero-downtime backwards compatibility and clean rollback?

- **ID:** `Q-046`
- **Question:** How do Alembic migrations guarantee zero-downtime backwards compatibility and clean rollback?
- **Current Behavior:** 12 migrations in platform-api and 1 in ai-agent pass migration roundtrip tests in CI.
- **Expected Behavior:** All new v1 migrations (module lifecycle, session_vendor fee snapshots, finance tax & adjustments, webhook lease, knowledge ARCHIVED status, inventory schema) must pass full upgrade-head -> downgrade -> upgrade-head roundtrip.
- **Requirement Source:** ADR-0020
- **Related Components:** services/platform-api/migrations/versions/; services/ai-agent/migrations/versions/
- **Alternatives:** A) Forward-only untested migrations; B) Reversible migrations verified by CI roundtrip tests with safe defaults for existing rows.
- **Selected Decision:** Option B: Reversible migrations with safe defaults and backfill.
- **Rationale:** Ensures existing staging/production databases upgrade smoothly without manual SQL fixes.
- **Required Changes:** Write clean downgrade() paths and backfill existing rows (e.g. net_amount_minor = amount_minor, tax_amount_minor = 0) in every new migration.
- **Acceptance Criteria:** alembic upgrade head && alembic downgrade base && alembic upgrade head exits 0 on both services.
- **Verification Method:** CI migration roundtrip job.
- **Potential Regressions:** Enum/check constraint alteration syntax differences in PostgreSQL; use explicit op.drop_constraint + op.create_check_constraint.

### Q-047: How does outbox delivery prevent duplicate execution when multiple platform-worker instances run concurrently?

- **ID:** `Q-047`
- **Question:** How does outbox delivery prevent duplicate execution when multiple platform-worker instances run concurrently?
- **Current Behavior:** core/outbox.py:177-181 claims pending deliveries via SELECT ... FOR UPDATE SKIP LOCKED and enforces uq_outbox_deliveries_event_consumer.
- **Expected Behavior:** Keep SKIP LOCKED + unique (event_id, consumer) and ensure every internal consumer (notifications, booking cancel, finance cancel, offboard cleanup) is idempotent on replay.
- **Requirement Source:** ADR-0006; INV-REL-02
- **Related Components:** services/platform-api/app/core/outbox.py; all outbox consumer handlers
- **Alternatives:** A) Single-worker assumption; B) Multi-worker SKIP LOCKED + idempotent consumers.
- **Selected Decision:** Option B: Multi-worker safe SKIP LOCKED + idempotent handlers.
- **Rationale:** Handles worker restarts, crashes, and manual DLQ replay cleanly without corrupting domain state.
- **Required Changes:** Verify new offboarding and event consumers are 100% idempotent when invoked twice with the same payload.
- **Acceptance Criteria:** Replaying a delivered/dead event twice produces identical final DB state without duplicate rows.
- **Verification Method:** test_outbox.py + consumer idempotency tests.
- **Potential Regressions:** Long-running consumer holding outbox transaction too long; keep internal DB consumers fast (<100ms) and offload external HTTP to webhook lease dispatcher.

### Q-048: What happens if an AI DocumentVersion upload fails mid-extraction or mid-embedding?

- **ID:** `Q-048`
- **Question:** What happens if an AI DocumentVersion upload fails mid-extraction or mid-embedding?
- **Current Behavior:** ingestion/pipeline.py creates DocumentVersion(status='PROCESSING'), runs extract/chunk/embed, and updates Document.active_version_id ONLY after status becomes 'READY'.
- **Expected Behavior:** Preserve atomic version swap so a failed v2 upload (e.g. corrupt PDF or Ollama timeout) never disrupts active v1 search results.
- **Requirement Source:** ADR-0017; State Machine #10
- **Related Components:** services/ai-agent/app/ingestion/pipeline.py; app/models.py
- **Alternatives:** A) Delete old chunks before embedding new version; B) Write new version chunks under new version_id and swap active_version_id atomically at commit.
- **Selected Decision:** Option B: Copy-on-write version swap.
- **Rationale:** Eliminates search blackouts during re-indexing or failed uploads.
- **Required Changes:** Verify failed real-Ollama embedding leaves previous READY version searchable and records clear error on FAILED version.
- **Acceptance Criteria:** Failed v2 upload keeps v1 active and searchable; v2 status='FAILED' with error message.
- **Verification Method:** services/ai-agent/tests/test_knowledge.py.
- **Potential Regressions:** Orphaned chunks from older superseded versions consuming disk; prune non-active READY version chunks on retention policy if desired.

### Q-049: Can vectors from different embedding models (e.g. nomic-embed-text 768d vs mxbai-embed-large 1024d) ever mix in a similarity query?

- **ID:** `Q-049`
- **Question:** Can vectors from different embedding models (e.g. nomic-embed-text 768d vs mxbai-embed-large 1024d) ever mix in a similarity query?
- **Current Behavior:** knowledge.chunks stores embedding_model and embedding_dimension per row, and retrieval/search.py:129-130 strictly filters on both columns.
- **Expected Behavior:** Preserve strict (embedding_model, embedding_dimension) filtering AND surface stale-model document count so admins know when to run POST /ai/v1/knowledge/reindex after switching models.
- **Requirement Source:** ADR-0017; ADR-0024
- **Related Components:** services/ai-agent/app/retrieval/search.py; app/api/knowledge.py
- **Alternatives:** A) Drop vectors on model change; B) Keep per-row model/dimension filter + expose stale count & bulk /reindex.
- **Selected Decision:** Option B: Per-row metadata filter + stale diagnostics + /reindex.
- **Rationale:** Prevents PostgreSQL pgvector dimension-mismatch crashes when migrating from 768d to 1024d.
- **Required Changes:** Verify /ai/v1/knowledge/reindex re-embeds existing documents cleanly onto mxbai-embed-large (1024d).
- **Acceptance Criteria:** Mixed 768d and 1024d chunks in DB never raise pgvector errors; /reindex upgrades all active docs cleanly.
- **Verification Method:** services/ai-agent/tests/test_knowledge.py.
- **Potential Regressions:** Cosine distance against zero-length or wrong-dim query vector; embeddings.py:67 explicitly validates len(v) == configured dim.

### Q-050: How are partial multi-step AI Agent executions protected against half-applied duplicate side effects?

- **ID:** `Q-050`
- **Question:** How are partial multi-step AI Agent executions protected against half-applied duplicate side effects?
- **Current Behavior:** ai.actions locks the Action row FOR UPDATE on confirm, validates proposal_hash and expires_at, records step results in results JSONB, and passes deterministic Idempotency-Key per step to platform-api.
- **Expected Behavior:** Preserve Action FOR UPDATE + proposal_hash + deterministic per-step Idempotency-Key so confirming twice or retrying a partially completed step never duplicates events/bookings/expenses.
- **Requirement Source:** ADR-0017; INV-SEC-07
- **Related Components:** services/ai-agent/app/agents/service.py; app/models.py:216-239
- **Alternatives:** A) Rely on UI disabling Confirm button; B) Server-side row lock + hash check + step idempotency keys.
- **Selected Decision:** Option B: Server-side locking + idempotent step keys.
- **Rationale:** UI button disabling cannot stop double-taps, network retries, or parallel browser tabs.
- **Required Changes:** Verify concurrent confirm requests result in exactly one execution and one 409 already_decided.
- **Acceptance Criteria:** Double confirmation executes platform tools exactly once.
- **Verification Method:** services/ai-agent/tests/test_agent.py.
- **Potential Regressions:** Step 2 failing after Step 1 succeeded (e.g. booking conflict after event created); UI displays clear per-step results so user sees exact state.

### Q-051: How does OfficeFlow prevent cross-tenant foreign-key spoofing on composite references?

- **ID:** `Q-051`
- **Question:** How does OfficeFlow prevent cross-tenant foreign-key spoofing on composite references?
- **Current Behavior:** All intra-tenant FKs across core, events, booking, food, and finance use composite (organization_id, <fk_id>) ForeignKeyConstraints.
- **Expected Behavior:** Require composite (organization_id, <fk_id>) constraints on EVERY new table (finance.expense_adjustments, inventory.items) so even a buggy service cannot link org A's row to org B's parent.
- **Requirement Source:** ADR-0002; INV-DAT-01
- **Related Components:** All models.py files + new migrations
- **Alternatives:** A) Single-column UUID FKs; B) Composite (organization_id, id) FKs everywhere.
- **Selected Decision:** Option B: Composite (organization_id, id) FKs everywhere.
- **Rationale:** Defense-in-depth enforced directly by PostgreSQL even if application code has a bug.
- **Required Changes:** Enforce composite FKs in finance.expense_adjustments and inventory.items migrations.
- **Acceptance Criteria:** Direct SQL attempt to insert an adjustment linking org A to org B's request fails PostgreSQL FK constraint.
- **Verification Method:** test_isolation.py + migration schema review.
- **Potential Regressions:** Slightly wider indexes; completely negligible at target scale.

### Q-052: Are Invitation acceptance races protected against creating duplicate memberships or accepting an expired/revoked invite?

- **ID:** `Q-052`
- **Question:** Are Invitation acceptance races protected against creating duplicate memberships or accepting an expired/revoked invite?
- **Current Behavior:** core.invitations has partial unique index on (organization_id, lower(email)) WHERE status='PENDING', and Membership has uq_memberships_org_user.
- **Expected Behavior:** Acquire FOR UPDATE on the Invitation row during accept(), verify status=='PENDING' and expires_at > now, transition to ACCEPTED, and upsert/create Membership atomically.
- **Requirement Source:** ADR-0003; D-019; State Machine #7
- **Related Components:** services/platform-api/app/core/api_org.py; core/models.py:189-215
- **Alternatives:** A) Check expiry only in UI; B) Lock Invitation row FOR UPDATE and validate expiry & status server-side.
- **Selected Decision:** Option B: Server-side locked validation + cleanup sweep for expired invitations.
- **Rationale:** Prevents race where an admin revokes an invitation at the exact instant the invitee clicks Accept.
- **Required Changes:** Add expired invitation sweep/marking in core.cleanup and verify FOR UPDATE in accept_invitation.
- **Acceptance Criteria:** Expired or revoked invitations always return 409/410; concurrent accept yields 1 success and 1 conflict.
- **Verification Method:** test_tenancy.py invitation tests.
- **Potential Regressions:** Re-inviting a previously deactivated member; ensure re-invite reactivates or guides admin cleanly without uq_memberships_org_user crash.

### Q-053: How are ScheduledJobs protected from running simultaneously across multiple worker processes?

- **ID:** `Q-053`
- **Question:** How are ScheduledJobs protected from running simultaneously across multiple worker processes?
- **Current Behavior:** core/scheduler.py uses integration.scheduled_jobs rows claimed with FOR UPDATE SKIP LOCKED and updates last_run_at / last_status.
- **Expected Behavior:** Maintain PostgreSQL-coordinated SKIP LOCKED scheduling with bounded job execution time and visible failure status in /metrics.
- **Requirement Source:** ADR-0009
- **Related Components:** services/platform-api/app/core/scheduler.py; core/observability.py
- **Alternatives:** A) In-memory cron per container (duplicates on scale-out); B) PostgreSQL scheduled_jobs coordination.
- **Selected Decision:** Option B: Keep PostgreSQL scheduled_jobs coordination.
- **Rationale:** Zero external broker needed and safe across multiple worker replicas.
- **Required Changes:** Verify secrets.reencrypt, food.lock_due_sessions, and core.cleanup all run safely under concurrent workers.
- **Acceptance Criteria:** Two workers polling simultaneously execute each due job exactly once.
- **Verification Method:** test_scheduler.py.
- **Potential Regressions:** Stuck job if worker crashes mid-run; PostgreSQL automatically releases row lock when crashed TCP session closes.

### Q-054: How is calendar sync conflict state reconciled without silently overwriting human reservations?

- **ID:** `Q-054`
- **Question:** How is calendar sync conflict state reconciled without silently overwriting human reservations?
- **Current Behavior:** booking/sync.py creates CalendarSyncIssue(status='OPEN') on external conflicts and sets booking status to REJECTED or SYNC_ERROR depending on certainty.
- **Expected Behavior:** Never silently delete or overwrite a CONFIRMED local booking when an external Google Calendar event conflicts; always record an OPEN CalendarSyncIssue and alert operators.
- **Requirement Source:** ADR-0014; D-030
- **Related Components:** services/platform-api/app/modules/booking/sync.py; booking/models.py
- **Alternatives:** A) External calendar blindly wins and cancels local bookings; B) Surface explicit OPEN CalendarSyncIssue + operator resolution.
- **Selected Decision:** Option B: Explicit conflict visibility with operator resolution.
- **Rationale:** Prevents silent room eviction before executive meetings.
- **Required Changes:** Add Prometheus alert for aged OPEN CalendarSyncIssue / SYNC_ERROR bookings (>24h).
- **Acceptance Criteria:** External conflict creates OPEN issue visible in Integrations UI and increments Prometheus gauge.
- **Verification Method:** test_booking.py + E2E I.
- **Potential Regressions:** Unmonitored open issues piling up; mitigated by Prometheus alert and n8n integration-failure-digest.

### Q-055: How does OfficeFlow handle database timezones and timestamps consistently across all services?

- **ID:** `Q-055`
- **Question:** How does OfficeFlow handle database timezones and timestamps consistently across all services?
- **Current Behavior:** All SQLAlchemy timestamp columns use DateTime(timezone=True) (TIMESTAMPTZ) populated with datetime.now(UTC); frontend formats in local/org timezone (apps/web/src/app/time.ts).
- **Expected Behavior:** Enforce TIMESTAMPTZ + UTC storage on every table (including new inventory/adjustment tables) and explicit IANA timezone strings on recurring event series and organizations.
- **Requirement Source:** ADR-0013
- **Related Components:** services/platform-api/app/core/db.py; modules/events/recurrence.py; apps/web/src/app/time.ts
- **Alternatives:** A) Naive local timestamps; B) Strict UTC TIMESTAMPTZ + explicit IANA timezone metadata where wall-clock rules apply.
- **Selected Decision:** Option B: UTC TIMESTAMPTZ + explicit IANA zoneinfo.
- **Rationale:** Prevents ambiguous timestamps across DST shifts and distributed clients.
- **Required Changes:** Verify all new columns use TIMESTAMPTZ and test Europe/Kyiv DST boundaries.
- **Acceptance Criteria:** Zero naive datetime columns in Alembic migrations.
- **Verification Method:** Migration review + test_recurrence.py DST tests.
- **Potential Regressions:** Windows test hosts lacking tzdata package; ensure tzdata is in Python dependencies.

### Q-056: How is CSV formula injection prevented across all tabular data exports?

- **ID:** `Q-056`
- **Question:** How is CSV formula injection prevented across all tabular data exports?
- **Current Behavior:** food/service.py:930-933 prepends a single quote to item names starting with dangerous characters, but only in one ad-hoc spot.
- **Expected Behavior:** Centralize an RFC 4180 CSV cell sanitizer escaping leading '=', '+', '-', '@', '\t', '\r' across Food vendor CSV exports and any Finance/Inventory CSV exports.
- **Requirement Source:** D-036
- **Related Components:** services/platform-api/app/core/; modules/food/service.py; modules/finance/
- **Alternatives:** A) Ad-hoc checks per export; B) Shared core CSV sanitizer helper used by all exports.
- **Selected Decision:** Option B: Shared Core CSV cell sanitizer.
- **Rationale:** Protects finance/procurement staff opening exported CSVs in Excel/LibreOffice from formula execution.
- **Required Changes:** Extract sanitize_csv_cell() helper and apply to every string cell in Food and Finance exports.
- **Acceptance Criteria:** Item or vendor named '=cmd|...' exports safely escaped.
- **Verification Method:** Unit test for CSV formula injection sanitization.
- **Potential Regressions:** Negative numbers formatted as strings getting prefixed with quote; apply sanitizer only to non-numeric string cells.

---

## 4.4 Organization & Identity

### Q-057: What happens across every subsystem when an employee leaves the company and is offboarded?

- **ID:** `Q-057`
- **Question:** What happens across every subsystem when an employee leaves the company and is offboarded?
- **Current Behavior:** api_org.py:344-347 only sets Membership.status='DEACTIVATED'; active sessions, Telegram links, delegations, future bookings, RSVPs, and open food orders remain untouched.
- **Expected Behavior:** Provide atomic POST /api/v1/organizations/current/members/{id}/offboard revoking credentials immediately and cascading safe domain cleanup via Module SDK offboard hooks/events while preserving history.
- **Requirement Source:** ADR-0022; C-005; D-010
- **Related Components:** services/platform-api/app/core/api_org.py; core/modules.py; modules/*/service.py
- **Alternatives:** A) Manual admin checklist across 5 screens; B) Atomic offboard endpoint with synchronous credential revocation + domain cleanup hooks.
- **Selected Decision:** Option B: Atomic offboarding endpoint + Admin UI wizard.
- **Rationale:** Eliminates dangling access and stuck approvals when staff depart.
- **Required Changes:** Implement offboard endpoint, revoke sessions/tokens/Telegram, call module on_offboard hooks (Finance delegations/approvals, Booking future cancellations, Food OPEN lines, Events future RSVPs, Inventory unassign), emit audit + summary.
- **Acceptance Criteria:** Departed user receives 401 immediately; future bookings/open food/delegations cleaned; historical finance/audit/locked food intact.
- **Verification Method:** services/platform-api/tests/test_offboarding.py.
- **Potential Regressions:** Multi-org user losing sessions in Org B when offboarded from Org A; revoke global UserSession only when zero ACTIVE memberships remain, and always enforce Membership.status=='ACTIVE' in TenantContext.

### Q-058: How could the baseline last-admin guard be bypassed by a department-scoped ORG_ADMIN row?

- **ID:** `Q-058`
- **Question:** How could the baseline last-admin guard be bypassed by a department-scoped ORG_ADMIN row?
- **Current Behavior:** api_org.py:291-297 _admin_count() queries RoleAssignment.role == Role.ORG_ADMIN without checking RoleAssignment.department_id.is_(None).
- **Expected Behavior:** Filter RoleAssignment.department_id.is_(None) in _admin_count() AND forbid assigning Role.ORG_ADMIN with a non-null department_id in _validate_assignments().
- **Requirement Source:** ADR-0022; C-033; D-011; INV-SEC-01
- **Related Components:** services/platform-api/app/core/api_org.py:291-348
- **Alternatives:** A) Fix validation only (fails on legacy rows); B) Fix both _admin_count() AND _validate_assignments().
- **Selected Decision:** Option B: Defense-in-depth in both query and validator.
- **Rationale:** Guarantees an active organization can never lock itself out of org-wide administration.
- **Required Changes:** Update _admin_count() and _validate_assignments(), and add regression test inserting a dept-scoped admin row.
- **Acceptance Criteria:** Attempting to demote or offboard the sole org-wide ORG_ADMIN always returns 409 last_admin.
- **Verification Method:** test_tenancy.py::test_last_admin_guard_requires_org_wide_admin.
- **Potential Regressions:** None; ORG_ADMIN is defined as organization-wide in ADR-0004.

### Q-059: Are SERVICE membership API tokens revoked automatically when their service account is deactivated or offboarded?

- **ID:** `Q-059`
- **Question:** Are SERVICE membership API tokens revoked automatically when their service account is deactivated or offboarded?
- **Current Behavior:** core/api_tokens.py checks token validity, but deactivating the owning Membership in api_org.py does not explicitly revoke its identity.api_tokens rows.
- **Expected Behavior:** Deactivating or offboarding a SERVICE membership immediately marks all its active ApiToken rows revoked_at=now and audits api_token.revoked.
- **Requirement Source:** ADR-0011; ADR-0022; D-015
- **Related Components:** services/platform-api/app/core/api_org.py; core/api_tokens.py
- **Alternatives:** A) Rely solely on membership status check at request time; B) Explicitly revoke ApiToken rows + check membership status.
- **Selected Decision:** Option B: Explicit token revocation + membership check.
- **Rationale:** Ensures token audit logs and admin UI accurately show tokens as revoked immediately upon service-account offboarding.
- **Required Changes:** Cascade ApiToken revocation inside member deactivation/offboard transaction.
- **Acceptance Criteria:** Revoked service account's API tokens return 401 and show revoked_at != NULL in admin listing.
- **Verification Method:** test_offboarding.py::test_service_account_offboard_revokes_api_tokens.
- **Potential Regressions:** Accidentally breaking n8n if admin deactivates wrong service account; confirm in Admin UI modal.

### Q-060: How should password hashing and session tokens be protected against brute-force and theft?

- **ID:** `Q-060`
- **Question:** How should password hashing and session tokens be protected against brute-force and theft?
- **Current Behavior:** core/security.py uses Argon2id (RFC 9106) with constant-time dummy hash on missing user, 256-bit opaque session tokens stored as SHA-256 digests, HttpOnly cookies, and per-user lockout.
- **Expected Behavior:** Retain Argon2id + opaque SHA-256 sessions + HttpOnly/SameSite cookies, and add route-level auth rate limiting against IP-based credential stuffing.
- **Requirement Source:** ADR-0003; D-017
- **Related Components:** services/platform-api/app/core/security.py; core/api_auth.py; core/middleware.py
- **Alternatives:** A) Switch to JWT in localStorage (XSS-vulnerable, hard to revoke); B) Keep server-side HttpOnly sessions + add rate limiting.
- **Selected Decision:** Option B: Server-side HttpOnly sessions + auth rate limiting.
- **Rationale:** Server-side sessions enable instant offboarding revocation and zero XSS token exfiltration.
- **Required Changes:** Add configurable sliding-window rate limiter on /auth/login and /auth/signup.
- **Acceptance Criteria:** Excessive login attempts from one IP return 429 Too Many Requests with Retry-After.
- **Verification Method:** test_auth.py::test_login_and_signup_rate_limit.
- **Potential Regressions:** NATed office IP triggering false positives; set generous per-IP burst (e.g. 30/min) alongside per-account lockout.

### Q-061: How should CSRF protection work for browser requests versus API token requests?

- **ID:** `Q-061`
- **Question:** How should CSRF protection work for browser requests versus API token requests?
- **Current Behavior:** api_auth.py sets of_session (HttpOnly) and of_csrf (JS-readable) echoed in X-CSRF-Token on state-changing cookie requests; Bearer API tokens skip CSRF.
- **Expected Behavior:** Keep double-submit CSRF tied to session csrf_hash in DB for all cookie-authenticated mutations; never relax CSRF on POST/PUT/PATCH/DELETE.
- **Requirement Source:** ADR-0003; ADR-0011
- **Related Components:** services/platform-api/app/core/api_auth.py; core/context.py; apps/web/src/api/client.ts
- **Alternatives:** A) Rely on SameSite=Lax alone; B) Keep DB-bound double-submit X-CSRF-Token + SameSite=Lax.
- **Selected Decision:** Option B: DB-bound CSRF token + SameSite.
- **Rationale:** Protects against subdomain cookie-tossing and legacy browser edge cases.
- **Required Changes:** Ensure all new mutating endpoints (offboard, adjustments, inventory) go through standard cookie+CSRF auth dependency.
- **Acceptance Criteria:** Cookie-authenticated POST without valid X-CSRF-Token returns 403 csrf_failed.
- **Verification Method:** test_auth.py + apps/web client tests.
- **Potential Regressions:** Swagger UI manual testing needing X-CSRF-Token header; document clearly in README.

### Q-062: Should public signup remain open in production deployments?

- **ID:** `Q-062`
- **Question:** Should public signup remain open in production deployments?
- **Current Behavior:** POST /api/v1/auth/signup is publicly open and returns 409 on existing email (email enumeration, docs/release-readiness.md:138).
- **Expected Behavior:** Support OFFICEFLOW_ALLOW_PUBLIC_SIGNUP (default true in dev, configurable false in production invite-only mode) and normalize enumeration responses.
- **Requirement Source:** C-006; D-013
- **Related Components:** services/platform-api/app/core/api_auth.py; core/config.py
- **Alternatives:** A) Always open signup; B) Configurable public-signup gate (invite-only for self-hosted company) + rate limiting.
- **Selected Decision:** Option B: Configurable invite-only mode + rate limiting.
- **Rationale:** A ~100-employee internal company rarely wants arbitrary internet users creating rogue organizations.
- **Required Changes:** Add allow_public_signup setting (still allowing invite acceptance signup) and verify tests.
- **Acceptance Criteria:** When allow_public_signup=false, unsolicited /auth/signup returns 403 while valid invitation token signup succeeds.
- **Verification Method:** test_auth.py.
- **Potential Regressions:** Breaking E2E tests that call /auth/signup; keep default true in test/development environments.

### Q-063: What data should regular employees see in the organization member directory?

- **ID:** `Q-063`
- **Question:** What data should regular employees see in the organization member directory?
- **Current Behavior:** GET /api/v1/organizations/current/members returns full MemberOut (emails, roles, statuses, service accounts) to every member.
- **Expected Behavior:** Return minimal active member directory (id, full_name, department_id, active member only) to non-admin callers while retaining full MemberOut for USERS_MANAGE / ORG_ADMIN.
- **Requirement Source:** C-007; D-014
- **Related Components:** services/platform-api/app/core/api_org.py; core/schemas.py; apps/web/src/
- **Alternatives:** A) Hide member list completely from employees (breaks event invites & food sharing); B) Scope-aware minimal directory projection for non-admins.
- **Selected Decision:** Option B: Role-aware projection hiding admin roles, service accounts, and deactivated members from non-admins.
- **Rationale:** Balances usability for peer collaboration with least-privilege privacy.
- **Required Changes:** Project minimal directory fields for callers lacking USERS_MANAGE/USERS_ASSIGN_ROLES and filter out DEACTIVATED/SERVICE memberships for non-admins.
- **Acceptance Criteria:** Regular employee sees active colleagues' names/departments only; ORG_ADMIN sees full roles/statuses/service accounts.
- **Verification Method:** test_tenancy.py::test_member_directory_privacy_projection.
- **Potential Regressions:** Frontend event/food pickers expecting email field; verify pickers render full_name and degrade gracefully if email is omitted.

### Q-064: How are department-scoped roles (e.g. DEPARTMENT_MANAGER) prevented from escalating across departments?

- **ID:** `Q-064`
- **Question:** How are department-scoped roles (e.g. DEPARTMENT_MANAGER) prevented from escalating across departments?
- **Current Behavior:** core/permissions.py defines DEPARTMENT_SCOPED_ROLES and TenantContext.require(perm, department_id=...) checks either org-wide grant or matching department scope.
- **Expected Behavior:** Verify every department-scoped endpoint (Events, Finance approval, Food sessions, Inventory) passes the target entity's department_id into ctx.require() and rejects mismatched departments with 403.
- **Requirement Source:** ADR-0004
- **Related Components:** services/platform-api/app/core/context.py; core/permissions.py; modules/*/service.py
- **Alternatives:** A) Org-wide roles only; B) Keep org-wide + department-scoped RBAC with exhaustive cross-dept tests.
- **Selected Decision:** Option B: Keep scoped RBAC and audit every new endpoint for department_id enforcement.
- **Rationale:** Essential so Engineering Manager cannot approve Marketing expenses or cancel HR events.
- **Required Changes:** Verify department_id check on finance adjustments, offboarding (org-wide only), and inventory management.
- **Acceptance Criteria:** Dept A manager attempting to approve/manage Dept B resource receives 403 permission_denied.
- **Verification Method:** test_tenancy.py + test_finance.py.
- **Potential Regressions:** Entity with department_id=NULL (org-wide); ensure dept-scoped role CANNOT mutate org-wide entities.

### Q-065: How is multi-organization switching protected against stale UI context or cross-org token misuse?

- **ID:** `Q-065`
- **Question:** How is multi-organization switching protected against stale UI context or cross-org token misuse?
- **Current Behavior:** Frontend sends X-Organization-Id header from session state; TenantContext verifies active Membership for (ctx.user_id, org_id).
- **Expected Behavior:** Keep strict server-side Membership check on every request and invalidate TanStack Query cache completely on org switch in apps/web.
- **Requirement Source:** ADR-0002; ADR-0018
- **Related Components:** services/platform-api/app/core/context.py; apps/web/src/app/session.tsx
- **Alternatives:** A) Store active org inside session cookie only (breaks multi-tab); B) Explicit X-Organization-Id verified server-side + client cache clear on switch.
- **Selected Decision:** Option B: Explicit header + server verification + queryClient.clear() on switch.
- **Rationale:** Prevents cross-tab org confusion and stale cached org data in the SPA.
- **Required Changes:** Confirm queryClient.clear() executes on org switch and sign-out in session.tsx.
- **Acceptance Criteria:** Switching from Org A to Org B immediately clears Org A cached data; forged X-Organization-Id returns 403/404.
- **Verification Method:** test_isolation.py + apps/web/src/test/app.test.tsx.
- **Potential Regressions:** Pending in-flight request from Org A completing after switch; AbortController / query key org prefix prevents pollution.

### Q-066: How should Telegram account linking and Mini App initData authentication prevent replay attacks?

- **ID:** `Q-066`
- **Question:** How should Telegram account linking and Mini App initData authentication prevent replay attacks?
- **Current Behavior:** identity.telegram_auth_replays stores consumed initData hashes (core/telegram.py:111); link codes are short-lived single-use in telegram_link_codes.
- **Expected Behavior:** Preserve HMAC validation, freshness window, replay table, and ensure offboarding immediately unlinks or blocks the user's Telegram access for that organization.
- **Requirement Source:** ADR-0015; ADR-0022
- **Related Components:** services/platform-api/app/core/telegram.py; core/api_telegram.py
- **Alternatives:** A) Stateless initData without replay check; B) Keep replay table + offboarding revocation.
- **Selected Decision:** Option B: Replay table + offboarding revocation.
- **Rationale:** Prevents stolen Telegram initData reuse and stops departed employees from triggering bot actions.
- **Required Changes:** Check active Membership on every Telegram webhook/Mini App command and unlink/revoke org access during offboard.
- **Acceptance Criteria:** Replayed initData returns 401; offboarded user's Telegram command is rejected.
- **Verification Method:** test_telegram.py + test_offboarding.py.
- **Potential Regressions:** Growing telegram_auth_replays table; core.cleanup already prunes expired replay rows.

### Q-067: Should PostgreSQL Row-Level Security (RLS) be enabled now or kept as a documented SaaS gate?

- **ID:** `Q-067`
- **Question:** Should PostgreSQL Row-Level Security (RLS) be enabled now or kept as a documented SaaS gate?
- **Current Behavior:** ADR-0002 explicitly chose composite keys + application filters and deferred RLS until managed multi-tenant SaaS.
- **Expected Behavior:** Set app.current_org_id PostgreSQL session GUC inside TenantContext DB sessions (zero-cost RLS readiness) while keeping composite FKs + exhaustive isolation tests as v1 enforcement.
- **Requirement Source:** ADR-0002; C-008; D-016
- **Related Components:** services/platform-api/app/core/db.py; core/context.py
- **Alternatives:** A) Full RLS policies on 40+ tables now (requires separate non-bypass DB role + worker bypass); B) Set local GUC now + keep composite FKs + document RLS migration script.
- **Selected Decision:** Option B: Local tenant GUC + composite FKs + documented RLS enablement path.
- **Rationale:** Zero operational risk for ~100-employee single-company v1 while cutting future SaaS RLS enablement effort in half.
- **Required Changes:** Set `SET LOCAL app.current_organization_id` when TenantContext resolves an org and verify no transaction leakage across pooled connections.
- **Acceptance Criteria:** Pooled connections never carry stale org GUC across requests (`SET LOCAL` scopes to current transaction).
- **Verification Method:** test_isolation.py.
- **Potential Regressions:** Worker jobs running across orgs; SET LOCAL is only executed in tenant-scoped HTTP sessions, never in cross-org worker loops.

### Q-068: What happens if a user belongs to two organizations and is deactivated in Org A only?

- **ID:** `Q-068`
- **Question:** What happens if a user belongs to two organizations and is deactivated in Org A only?
- **Current Behavior:** User is global in identity.users; Membership is per-org in core.memberships.
- **Expected Behavior:** Offboarding from Org A must ONLY deactivate Membership(Org A) and clean up Org A domain records — leaving Membership(Org B), Org B sessions, and Org B data 100% intact.
- **Requirement Source:** ADR-0002; ADR-0022
- **Related Components:** services/platform-api/app/core/api_org.py
- **Alternatives:** A) Suspend global identity.users row (breaks Org B); B) Deactivate Org A membership only, revoking global UserSession ONLY if user has zero remaining ACTIVE memberships.
- **Selected Decision:** Option B: Org-scoped offboarding preserving sibling-org access.
- **Rationale:** Respects the multi-tenant identity model.
- **Required Changes:** Check remaining ACTIVE memberships count in offboard() before revoking global UserSession; TenantContext always blocks Org A immediately.
- **Acceptance Criteria:** User offboarded from Org A gets 403 on Org A immediately while continuing to access Org B seamlessly.
- **Verification Method:** test_offboarding.py::test_offboard_in_org_a_preserves_org_b.
- **Potential Regressions:** Telegram link shared globally across orgs; revoke org-scoped Telegram routing while keeping user link if Org B is still active.

### Q-069: How are API token rate limits enforced and can a compromised service token DoS the API?

- **ID:** `Q-069`
- **Question:** How are API token rate limits enforced and can a compromised service token DoS the API?
- **Current Behavior:** core/api_tokens.py tracks per-minute usage in identity.api_token_usage with configurable api_token_rate_limit_per_minute = 120 (config.py:54).
- **Expected Behavior:** Keep DB-backed per-token rate limit, return 429 with Retry-After, support zero-downtime token rotation, and ensure service accounts cannot hold ORG_ADMIN unless explicitly intended.
- **Requirement Source:** ADR-0011
- **Related Components:** services/platform-api/app/core/api_tokens.py; core/config.py
- **Alternatives:** A) Unlimited service tokens; B) Per-minute rate limit + scoped service roles + instant revocation.
- **Selected Decision:** Option B: Scoped least-privilege service accounts + rate limit.
- **Rationale:** Limits blast radius of a leaked n8n or script token.
- **Required Changes:** Verify service-account permissions remain strictly least-privilege in seed/docs and test rate-limit 429.
- **Acceptance Criteria:** Exceeding 120 req/min on an API token returns 429.
- **Verification Method:** test_api_tokens.py.
- **Potential Regressions:** High-volume n8n bursts; make limit configurable per env and document recommended value.

### Q-070: How are secrets prevented from leaking into structured JSON logs, audit payloads, or AI ToolCall traces?

- **ID:** `Q-070`
- **Question:** How are secrets prevented from leaking into structured JSON logs, audit payloads, or AI ToolCall traces?
- **Current Behavior:** config.py uses SecretStr with repr=False; ai-agent ToolCall summarizes args; webhooks redact secrets on read.
- **Expected Behavior:** Verify zero raw passwords, session tokens, CSRF tokens, webhook secrets, Google service-account JSON keys, or SMTP passwords appear in logs, audit_events, error responses, or AI traces.
- **Requirement Source:** ADR-0012; ADR-0019
- **Related Components:** core/config.py; core/crypto.py; core/audit.py; ai-agent/app/tools/catalog.py
- **Alternatives:** A) Rely on developers remembering not to log secrets; B) SecretStr types + explicit redaction tests.
- **Selected Decision:** Option B: SecretStr + automated secret-leak assertion tests.
- **Rationale:** Structured JSON logs shipped to aggregators are a classic credential leak vector.
- **Required Changes:** Audit all new offboarding/tax/LLM error logs to ensure no Cookie/Authorization headers or keys are logged.
- **Acceptance Criteria:** Log capture test confirms session cookie, API token, and calendar credentials never appear in log output.
- **Verification Method:** pytest log-redaction test.
- **Potential Regressions:** Traceback locals printing secret variables on unhandled 500; keep production uvicorn/FastAPI debug=False.

### Q-071: What happens when a department with active members, events, or budgets is deleted or archived?

- **ID:** `Q-071`
- **Question:** What happens when a department with active members, events, or budgets is deleted or archived?
- **Current Behavior:** core.departments has composite FKs from memberships, events, food sessions, and finance budgets/requests.
- **Expected Behavior:** Never hard-delete departments referenced by historical data; support archiving/renaming with clear conflict messages if active members remain.
- **Requirement Source:** ADR-0002
- **Related Components:** services/platform-api/app/core/api_org.py; core/models.py
- **Alternatives:** A) Hard delete with CASCADE (destroys budgets/events); B) Soft-archive / guarded removal only.
- **Selected Decision:** Option B: Non-destructive department lifecycle.
- **Rationale:** Preserves historical department budget and variance reports.
- **Required Changes:** Verify department deletion/archival never cascades financial or event history.
- **Acceptance Criteria:** Historical finance variance report still displays archived department totals accurately.
- **Verification Method:** test_tenancy.py + test_finance.py.
- **Potential Regressions:** Archived department showing up in new-member dropdown; filter active departments in creation selectors.

### Q-072: How should password changes or account compromises invalidate existing sessions?

- **ID:** `Q-072`
- **Question:** How should password changes or account compromises invalidate existing sessions?
- **Current Behavior:** api_auth.py provides /logout and /logout-all (revoking all UserSession rows).
- **Expected Behavior:** Ensure password changes (or admin-triggered security reset) automatically revoke all other active UserSessions for that user and emit an audit_events record.
- **Requirement Source:** ADR-0003
- **Related Components:** services/platform-api/app/core/api_auth.py
- **Alternatives:** A) Keep old sessions alive after password change; B) Revoke all other sessions on password change / logout-all.
- **Selected Decision:** Option B: Automatic session revocation on credential change.
- **Rationale:** Stops a hijacked session from persisting after the victim resets their password.
- **Required Changes:** Verify logout-all and credential updates revoke active sessions immediately.
- **Acceptance Criteria:** Old session token returns 401 immediately after logout-all or password change.
- **Verification Method:** test_auth.py.
- **Potential Regressions:** None; current device retains its freshly issued session if desired.

### Q-073: Can a user with expired or revoked Membership still access the AI service via cached session?

- **ID:** `Q-073`
- **Question:** Can a user with expired or revoked Membership still access the AI service via cached session?
- **Current Behavior:** ai-agent/app/security/access.py resolves caller permissions by calling platform-api /api/v1/organizations/current/me with the forwarded of_session cookie on each request.
- **Expected Behavior:** Maintain live per-request verification against platform-api (no long-lived stale permission cache in ai-agent) so offboarding revokes AI access instantaneously.
- **Requirement Source:** ADR-0017; ADR-0022; INV-SEC-02
- **Related Components:** services/ai-agent/app/security/access.py; services/platform-api/app/core/api_org.py
- **Alternatives:** A) Cache /me in ai-agent for 15 minutes (15-min post-offboarding AI leak window); B) Live /me verification per request (<5ms over local network).
- **Selected Decision:** Option B: Live per-request /me check.
- **Rationale:** At ~100 employees, local /me takes <5ms and guarantees zero offboarding/RBAC revocation lag in RAG and Agent tools.
- **Required Changes:** Verify offboarded user immediately receives 401/403 from ai-agent /ai/v1/assistant and /ai/v1/agent.
- **Acceptance Criteria:** Offboarded user's AI call fails immediately with 401/403 and retrieves zero chunks.
- **Verification Method:** Cross-service offboarding / access test.
- **Potential Regressions:** Extra internal HTTP call per AI turn; negligible compared to 2-10s LLM inference.

### Q-074: What happens if OFFICEFLOW_SECRETS_KEYS is accidentally omitted in staging or production?

- **ID:** `Q-074`
- **Question:** What happens if OFFICEFLOW_SECRETS_KEYS is accidentally omitted in staging or production?
- **Current Behavior:** core/config.py:88-91 raises ValueError on startup if environment not in ('development', 'test') and secrets_keys is empty; core/crypto.py:73 silently falls back to plaintext in dev.
- **Expected Behavior:** Keep strict startup fail-fast outside development/test AND log a loud warning in development when secrets_keys is unset so misconfiguration is obvious.
- **Requirement Source:** ADR-0012; D-018
- **Related Components:** services/platform-api/app/core/config.py; core/crypto.py
- **Alternatives:** A) Auto-generate ephemeral key in memory (loses all secrets on restart!); B) Hard fail-fast outside dev/test + explicit warning in dev.
- **Selected Decision:** Option B: Fail-fast in non-dev + loud dev warning.
- **Rationale:** Ephemeral keys would silently brick all webhook and calendar secrets after container restart.
- **Required Changes:** Log startup warning when secrets_keys is empty in development; keep strict ValueError in staging/production.
- **Acceptance Criteria:** Starting with OFFICEFLOW_ENVIRONMENT=production and empty secrets_keys aborts cleanly with actionable error.
- **Verification Method:** test_config.py / test_crypto.py.
- **Potential Regressions:** None.

### Q-075: How are invitation expiry states represented accurately to admins?

- **ID:** `Q-075`
- **Question:** How are invitation expiry states represented accurately to admins?
- **Current Behavior:** core/models.py:196 only allows status IN ('PENDING','ACCEPTED','REVOKED'); expired invitations stay 'PENDING' in the DB forever (D-019).
- **Expected Behavior:** Include clear expired indicator in API responses (or sweep expired invitations in core.cleanup) so admins don't confuse dead invitations with active pending ones.
- **Requirement Source:** D-019; State Machine #7
- **Related Components:** services/platform-api/app/core/models.py; core/api_org.py; core/jobs.py
- **Alternatives:** A) Leave expired invites looking PENDING indefinitely; B) Expose computed is_expired / mark EXPIRED via cleanup job.
- **Selected Decision:** Option B: Mark/surface expired invitations clearly and allow immediate re-invite.
- **Rationale:** Prevents admin confusion and unblocks re-inviting an email whose first invite expired.
- **Required Changes:** Ensure partial unique index / invite creation allows re-inviting when prior PENDING invite is already past expires_at (auto-revoking/expiring stale row).
- **Acceptance Criteria:** Admin can seamlessly re-invite a user whose previous invitation expired.
- **Verification Method:** test_tenancy.py invitation expiry test.
- **Potential Regressions:** Audit history of prior expired invite; preserve row with status EXPIRED/REVOKED rather than deleting.

### Q-076: How should organization timezone and default currency/tax jurisdiction be configured?

- **ID:** `Q-076`
- **Question:** How should organization timezone and default currency/tax jurisdiction be configured?
- **Current Behavior:** core.organizations stores settings JSONB, but finance tax jurisdiction and default reporting preferences are not yet standardized there.
- **Expected Behavior:** Store org-level default timezone, currency, and tax_jurisdiction cleanly in Organization/Module settings with strict Pydantic validation (IANA timezone, ISO-4217 currency, registered TaxAdapter).
- **Requirement Source:** ADR-0023
- **Related Components:** services/platform-api/app/core/models.py; modules/finance/schemas.py
- **Alternatives:** A) Hardcode UTC and NONE everywhere; B) Validate and store per-org defaults in Finance module settings & Organization settings.
- **Selected Decision:** Option B: Per-org validated defaults in module settings.
- **Rationale:** Allows Ukrainian, EU, or US offices to configure their default VAT/tax adapter once instead of on every single receipt.
- **Required Changes:** Add default_tax_jurisdiction to Finance module settings_model.
- **Acceptance Criteria:** Org configured with UA_VAT_20 automatically applies 20% VAT adapter unless overridden on a specific request/record.
- **Verification Method:** test_finance_tax.py.
- **Potential Regressions:** Invalid timezone/jurisdiction string in API payload; rejected with 422 by Pydantic validator.

---

## 4.5 Events

### Q-077: Are all 8 Event lifecycle transitions strictly guarded against illegal state jumps?

- **ID:** `Q-077`
- **Question:** Are all 8 Event lifecycle transitions strictly guarded against illegal state jumps?
- **Current Behavior:** events/state.py:7-41 defines TRANSITIONS explicitly, returning 409 invalid_state_transition on any unlisted move.
- **Expected Behavior:** Preserve the explicit transition table as the single source of truth, including the guard that DRAFT->SCHEDULED requires no approval policy and HYBRID events require online_url.
- **Requirement Source:** ADR-0001; State Machine #1
- **Related Components:** services/platform-api/app/modules/events/state.py; events/service.py
- **Alternatives:** A) Ad-hoc if-statements per endpoint; B) Centralized state.py transition table.
- **Selected Decision:** Option B: Keep centralized state.py.
- **Rationale:** Makes illegal state jumps structurally impossible and easy to audit.
- **Required Changes:** Keep exhaustive state transition matrix tests in test_events.py.
- **Acceptance Criteria:** Every illegal transition pair returns 409 invalid_state_transition.
- **Verification Method:** pytest services/platform-api/tests/test_events.py.
- **Potential Regressions:** Adding a new state without updating TERMINAL/EDITABLE/PUBLIC sets; cover with enum completeness test.

### Q-078: How do recurring EventSeries behave across Daylight Saving Time (DST) transitions in Europe/Kyiv?

- **ID:** `Q-078`
- **Question:** How do recurring EventSeries behave across Daylight Saving Time (DST) transitions in Europe/Kyiv?
- **Current Behavior:** events/recurrence.py expands series occurrences, but DST spring-forward gap and fall-back fold boundaries lacked explicit policy and dedicated tests (D-021).
- **Expected Behavior:** Expand series wall-clock times using Python zoneinfo with explicit policy (fold=0 on ambiguous fall-back hour; shift forward across non-existent spring gap) and verify with Europe/Kyiv tests.
- **Requirement Source:** ADR-0013; C-015; D-021
- **Related Components:** services/platform-api/app/modules/events/recurrence.py
- **Alternatives:** A) Fixed 7*24h UTC increments (shifts local meeting by 1 hour twice a year); B) Wall-clock zoneinfo expansion with explicit gap/fold rules.
- **Selected Decision:** Option B: Wall-clock zoneinfo expansion.
- **Rationale:** A weekly 10:00 Kyiv standup must remain at 10:00 Kyiv in both winter (UTC+2) and summer (UTC+3).
- **Required Changes:** Add explicit DST gap/fold handling in recurrence.py and unit tests covering March spring-forward and October fall-back.
- **Acceptance Criteria:** 10:00 Europe/Kyiv series stays 10:00 local across March and October DST boundaries.
- **Verification Method:** pytest services/platform-api/tests/test_recurrence.py.
- **Potential Regressions:** Duration spanning the DST boundary (e.g. 02:30-04:30); preserve wall-clock duration cleanly.

### Q-079: How should 'edit this and following' or frequency changes work for a recurring EventSeries?

- **ID:** `Q-079`
- **Question:** How should 'edit this and following' or frequency changes work for a recurring EventSeries?
- **Current Behavior:** docs/release-readiness.md:139 notes series cannot change frequency in place and has no 'this and following' edit.
- **Expected Behavior:** Implement a safe split-series operation that caps the original series before the split date (leaving past occurrences & attendance untouched) and creates a new continuation series.
- **Requirement Source:** ADR-0013; C-014; D-020
- **Related Components:** services/platform-api/app/modules/events/series.py; events/router.py
- **Alternatives:** A) Mutate recurrence rule in place (rewrites history); B) Split-series preserving immutable past occurrences.
- **Selected Decision:** Option B: Split-series endpoint.
- **Rationale:** Allows changing meeting time or cadence going forward without corrupting past attendance logs.
- **Required Changes:** Add split operation on series.py ending prior series and spawning future occurrences from split_from.
- **Acceptance Criteria:** Past occurrences and attendance remain unchanged; future occurrences follow new schedule.
- **Verification Method:** pytest services/platform-api/tests/test_series.py.
- **Potential Regressions:** Detached future exception occurrences colliding with newly generated occurrences; cancel/migrate future non-started occurrences cleanly.

### Q-080: What happens to linked Bookings, FoodSessions, and Finance ExpenseRequests when an Event is cancelled?

- **ID:** `Q-080`
- **Question:** What happens to linked Bookings, FoodSessions, and Finance ExpenseRequests when an Event is cancelled?
- **Current Behavior:** Cancelling an Event emits events.event_cancelled via outbox; booking, food, and finance consumers cancel their linked active records.
- **Expected Behavior:** Maintain outbox cancellation cascades AND guard booking/food/finance creation/approval endpoints against linking to or approving against an already-CANCELLED parent Event.
- **Requirement Source:** ADR-0005; ADR-0006; C-016; D-022
- **Related Components:** modules/events/service.py; booking/service.py; food/service.py; finance/service.py
- **Alternatives:** A) Synchronous cross-module transaction (violates decoupling); B) Outbox cascade + defensive parent-cancelled check on linked writes.
- **Selected Decision:** Option B: Outbox cascade + defensive write guard.
- **Rationale:** Closes the worker-lag race window without sacrificing module decoupling.
- **Required Changes:** Verify Core event reference validator rejects linking or approving against CANCELLED events.
- **Acceptance Criteria:** Cancelling an event cancels linked bookings/food/cancellable finance requests; attempting to create a booking for a cancelled event returns 409.
- **Verification Method:** test_events.py + test_booking.py + test_finance.py.
- **Potential Regressions:** Finance request already having recorded ExpenseRecords cannot be auto-cancelled; leave APPROVED with audit note for finance review.

### Q-081: How should Event cancellation affect an already-COMPLETED or partially-expensed Finance request?

- **ID:** `Q-081`
- **Question:** How should Event cancellation affect an already-COMPLETED or partially-expensed Finance request?
- **Current Behavior:** finance/service.py:1115-1137 on_event_cancelled only cancels requests in CANCELLABLE statuses (and _cancel refuses APPROVED requests with existing ExpenseRecords).
- **Expected Behavior:** Preserve this invariant: money already spent/recorded must NEVER be erased when an event cancels; emit an operator notification so Finance can record a vendor refund adjustment if applicable.
- **Requirement Source:** ADR-0007; ADR-0023
- **Related Components:** services/platform-api/app/modules/finance/service.py:1115-1137
- **Alternatives:** A) Force-cancel paid requests (corrupts accounting); B) Skip paid requests and notify Finance for potential refund adjustment.
- **Selected Decision:** Option B: Preserve paid requests + notify Finance.
- **Rationale:** Real-world deposits or catering charges may be non-refundable or partially refunded via ExpenseAdjustment.
- **Required Changes:** Emit notification/audit log when on_event_cancelled skips a request with recorded expenses.
- **Acceptance Criteria:** Paid finance request stays APPROVED/COMPLETED when event cancels; unpaid request cancels cleanly.
- **Verification Method:** test_finance.py.
- **Potential Regressions:** None.

### Q-082: How do EventTemplates control workflow steps without hardcoding event types?

- **ID:** `Q-082`
- **Question:** How do EventTemplates control workflow steps without hardcoding event types?
- **Current Behavior:** events.event_templates stores capability flags (requires_approval, supports_booking, supports_food, supports_finance) driven in EventBuilder.tsx.
- **Expected Behavior:** Keep template-driven capabilities and ensure disabled org modules automatically hide incompatible template capabilities cleanly.
- **Requirement Source:** ADR-0001; E2E G
- **Related Components:** services/platform-api/app/modules/events/models.py; apps/web/src/pages/events/EventBuilder.tsx
- **Alternatives:** A) Hardcode event categories in frontend; B) Template capability flags intersected with enabled org modules.
- **Selected Decision:** Option B: Capability intersection with enabled org modules.
- **Rationale:** Prevents users from being offered a Food or Finance step when that module is disabled for their org.
- **Required Changes:** Verify EventBuilder skips disabled module steps even if template defaults enable them.
- **Acceptance Criteria:** Disabling food hides food step in EventBuilder while event creation still succeeds.
- **Verification Method:** E2E G + apps/web/src/test/features.test.tsx.
- **Potential Regressions:** None.

### Q-083: What happens when an organizer of a future SCHEDULED event is offboarded?

- **ID:** `Q-083`
- **Question:** What happens when an organizer of a future SCHEDULED event is offboarded?
- **Current Behavior:** Baseline has no offboarding flow, leaving organizer_user_id pointing to a deactivated member who can no longer manage or cancel the event.
- **Expected Behavior:** Keep historical organizer_user_id for attribution, emit notification to department managers / event organizers (`events.update`/`events.cancel`), and cancel the offboarded user's own future RSVPs.
- **Requirement Source:** ADR-0022
- **Related Components:** services/platform-api/app/modules/events/service.py
- **Alternatives:** A) Auto-cancel all events organized by departed employee (disrupts company all-hands!); B) Keep events alive, cancel their personal RSVPs, and notify admins/event_organizers to reassign or manage.
- **Selected Decision:** Option B: Preserve company events, free personal RSVP seat, alert organizers.
- **Rationale:** Auto-cancelling a 50-person company summit because one coordinator left would be catastrophic.
- **Required Changes:** Add Events offboarding handler cancelling future ACCEPTED/TENTATIVE RSVPs and alerting org admins of future organized events.
- **Acceptance Criteria:** Departed user's RSVP seat is freed; company event stays SCHEDULED and manageable by EVENT_ORGANIZER / ORG_ADMIN.
- **Verification Method:** test_offboarding.py.
- **Potential Regressions:** None.

### Q-084: How should RSVP capacity behave when a participant changes from ACCEPTED to DECLINED?

- **ID:** `Q-084`
- **Question:** How should RSVP capacity behave when a participant changes from ACCEPTED to DECLINED?
- **Current Behavior:** Changing RSVP to DECLINED immediately reduces the ACCEPTED count, freeing the seat for another employee.
- **Expected Behavior:** Maintain immediate seat release under parent Event FOR UPDATE lock and record audit trail.
- **Requirement Source:** ADR-0005; D-023
- **Related Components:** services/platform-api/app/modules/events/service.py
- **Alternatives:** A) Complex automated waitlist queue in v1; B) Immediate seat release + optional capacity-available notification.
- **Selected Decision:** Option B: Immediate atomic seat release.
- **Rationale:** Keeps RSVP model simple and deterministic for ~100 employees.
- **Required Changes:** Verify seat release under concurrency in test_events.py.
- **Acceptance Criteria:** After 1 of N accepted users declines, next employee can RSVP ACCEPTED immediately.
- **Verification Method:** test_events.py.
- **Potential Regressions:** None.

### Q-085: How are private or department-restricted events hidden from unauthorized employees?

- **ID:** `Q-085`
- **Question:** How are private or department-restricted events hidden from unauthorized employees?
- **Current Behavior:** events/service.py enforces visibility scopes (ORGANIZATION, DEPARTMENT, INVITE_ONLY) and checks EVENTS_VIEW_ORGANIZATION / EVENTS_VIEW_DEPARTMENT.
- **Expected Behavior:** Keep strict visibility filtering on list, detail, attendance, and agenda endpoints so unauthorized users receive 404 (avoiding existence leaks).
- **Requirement Source:** ADR-0004
- **Related Components:** services/platform-api/app/modules/events/service.py
- **Alternatives:** A) Return 403 revealing event existence; B) Return 404 for invisible department/invite-only events.
- **Selected Decision:** Option B: 404 on invisible events.
- **Rationale:** Prevents leaking confidential HR or leadership meeting existence.
- **Required Changes:** Verify visibility rules across event detail, participants, attendance, and sessions endpoints.
- **Acceptance Criteria:** Employee outside target department receives 404 on department-restricted event.
- **Verification Method:** test_events.py + test_isolation.py.
- **Potential Regressions:** None.

### Q-086: How should Event attendance tracking behave for recurring series vs single events?

- **ID:** `Q-086`
- **Question:** How should Event attendance tracking behave for recurring series vs single events?
- **Current Behavior:** events.event_attendance records (event_id, user_id, status IN PRESENT/LATE/ABSENT/EXCUSED) per materialized occurrence.
- **Expected Behavior:** Keep attendance bound to each individual materialized occurrence so past attendance stays immutable even if the parent series is edited or split.
- **Requirement Source:** ADR-0013
- **Related Components:** services/platform-api/app/modules/events/extras.py; events/models.py:256-280
- **Alternatives:** A) Store attendance on series level; B) Store per materialized occurrence.
- **Selected Decision:** Option B: Per-occurrence attendance.
- **Rationale:** Accurately tracks who attended which specific week's session.
- **Required Changes:** Verify split-series leaves prior occurrence attendance untouched.
- **Acceptance Criteria:** Historical attendance records remain readable and unaltered after series split/end.
- **Verification Method:** test_series.py.
- **Potential Regressions:** None.

### Q-087: Should Event agenda sessions (event_sessions) be validated against parent Event start/end bounds?

- **ID:** `Q-087`
- **Question:** Should Event agenda sessions (event_sessions) be validated against parent Event start/end bounds?
- **Current Behavior:** events.event_sessions stores agenda sub-sessions linked to an Event.
- **Expected Behavior:** Validate that each EventSession has ends_at > starts_at and lies within the parent Event's time window (or warn/reject clearly on out-of-bounds timestamps).
- **Requirement Source:** ADR-0013
- **Related Components:** services/platform-api/app/modules/events/extras.py
- **Alternatives:** A) Allow arbitrary timestamps; B) Enforce ends_at > starts_at within parent event bounds.
- **Selected Decision:** Option B: Enforce coherent agenda time bounds.
- **Rationale:** Prevents broken UI timelines when an organizer mistypes an agenda slot date.
- **Required Changes:** Check agenda session bounds against parent event starts_at/ends_at in extras.py.
- **Acceptance Criteria:** Creating an agenda session outside parent event bounds returns 422.
- **Verification Method:** test_events.py / test_series.py.
- **Potential Regressions:** Rescheduling a DRAFT event later; allow agenda update alongside event edit.

### Q-088: How do Event reminder jobs avoid sending duplicate reminders if platform-worker restarts?

- **ID:** `Q-088`
- **Question:** How do Event reminder jobs avoid sending duplicate reminders if platform-worker restarts?
- **Current Behavior:** events/jobs.py runs via core/scheduler.py and tracks reminder sent state / deterministic outbox keys.
- **Expected Behavior:** Ensure reminder generation uses idempotent delivery keys per (event_id, reminder_window) so worker restarts never spam employees twice.
- **Requirement Source:** ADR-0009; ADR-0006
- **Related Components:** services/platform-api/app/modules/events/jobs.py
- **Alternatives:** A) Time-window poll without sent marker (duplicates on restart); B) Recorded reminder marker / unique delivery key.
- **Selected Decision:** Option B: Persistent sent marker + idempotent outbox key.
- **Rationale:** Guarantees at-most-once user reminder delivery even under crash recovery.
- **Required Changes:** Verify running event reminder job twice in same minute emits only one notification.
- **Acceptance Criteria:** Double-invoking reminder job produces zero duplicate notifications.
- **Verification Method:** test_events.py / test_scheduler.py.
- **Potential Regressions:** None.

### Q-089: What prevents a non-organizer employee from publishing or cancelling another employee's event?

- **ID:** `Q-089`
- **Question:** What prevents a non-organizer employee from publishing or cancelling another employee's event?
- **Current Behavior:** events/service.py checks organizer_user_id == ctx.user_id OR ctx.has(EVENTS_PUBLISH / EVENTS_CANCEL).
- **Expected Behavior:** Maintain strict ownership + role permission checks on every mutating event transition, rejecting unauthorized callers with 403.
- **Requirement Source:** ADR-0004
- **Related Components:** services/platform-api/app/modules/events/service.py
- **Alternatives:** A) Allow any department member to edit; B) Strict organizer or scoped permission guard.
- **Selected Decision:** Option B: Organizer or explicit RBAC permission.
- **Rationale:** Prevents accidental or malicious disruption of company events.
- **Required Changes:** Keep negative RBAC tests for update, publish, approve, reject, and cancel.
- **Acceptance Criteria:** Peer employee receives 403 on another user's event.
- **Verification Method:** test_events.py + E2E A.
- **Potential Regressions:** None.

### Q-090: Can an event organizer approve their own event when approval is required?

- **ID:** `Q-090`
- **Question:** Can an event organizer approve their own event when approval is required?
- **Current Behavior:** events/service.py checks EVENTS_APPROVE permission; self-approval guard must be consistent with governance expectations.
- **Expected Behavior:** Ensure that when an event requires approval, a caller with EVENTS_APPROVE who is also the organizer cannot bypass governance unless they hold ORG_ADMIN override (explicitly audited).
- **Requirement Source:** ADR-0004
- **Related Components:** services/platform-api/app/modules/events/service.py
- **Alternatives:** A) Always allow self-approval; B) Disallow self-approval for standard organizers (consistent with E2E A).
- **Selected Decision:** Option B: Enforce distinct approver where approval is required.
- **Rationale:** Matches E2E A behavior where organizer has no Approve button.
- **Required Changes:** Verify E2E A and backend event approval RBAC rules stay aligned.
- **Acceptance Criteria:** Standard event organizer without EVENTS_APPROVE cannot approve own event.
- **Verification Method:** test_events.py + E2E A.
- **Potential Regressions:** Single-admin small org; ORG_ADMIN can publish directly if template does not require approval.

### Q-091: How should HYBRID vs ONLINE vs IN_PERSON event location validation work?

- **ID:** `Q-091`
- **Question:** How should HYBRID vs ONLINE vs IN_PERSON event location validation work?
- **Current Behavior:** docs/implementation-status.md:60 confirmed HYBRID events require an online_url; IN_PERSON requires location/room.
- **Expected Behavior:** Enforce consistent Pydantic/service validation on create, update, and publish so HYBRID/ONLINE events always carry a valid http(s) online_url.
- **Requirement Source:** docs/implementation-status.md:60
- **Related Components:** services/platform-api/app/modules/events/schemas.py; events/service.py
- **Alternatives:** A) Allow publishing HYBRID event with null URL; B) Reject missing/non-http(s) online_url with 422.
- **Selected Decision:** Option B: Validate URL scheme (http/https only, blocking javascript: XSS URLs) before publish.
- **Rationale:** Prevents broken join links and stored XSS via javascript: URLs in the web UI.
- **Required Changes:** Validate online_url scheme strictly as http:// or https://.
- **Acceptance Criteria:** javascript:alert(1) as online_url returns 422.
- **Verification Method:** test_events.py.
- **Potential Regressions:** None.

### Q-092: How should automated SCHEDULED -> ACTIVE -> COMPLETED transitions behave for long-running events?

- **ID:** `Q-092`
- **Question:** How should automated SCHEDULED -> ACTIVE -> COMPLETED transitions behave for long-running events?
- **Current Behavior:** events/jobs.py transitions due events based on starts_at/ends_at timestamps (D-025).
- **Expected Behavior:** Keep deterministic UTC timestamp checks with audit attribution (actor_user_id=None, source='scheduler') and ensure organizers can still manually start/complete early if needed.
- **Requirement Source:** D-025; State Machine #1
- **Related Components:** services/platform-api/app/modules/events/jobs.py; events/service.py
- **Alternatives:** A) Manual transitions only; B) Automatic scheduler progression + manual organizer override.
- **Selected Decision:** Option B: Scheduler + manual override.
- **Rationale:** Keeps event lists clean without forcing organizers to click Complete after every standup.
- **Required Changes:** Verify scheduler audit records clearly attribute system transitions.
- **Acceptance Criteria:** Past ACTIVE event transitions to COMPLETED cleanly on scheduler run.
- **Verification Method:** test_events.py.
- **Potential Regressions:** Organizer wanting to record late attendance after auto-complete; allow attendance recording on COMPLETED events within grace window.

### Q-093: How does pagination on GET /api/v1/events scale when an organization accumulates thousands of recurring occurrences?

- **ID:** `Q-093`
- **Question:** How does pagination on GET /api/v1/events scale when an organization accumulates thousands of recurring occurrences?
- **Current Behavior:** events/router.py currently uses offset pagination (docs/release-readiness.md:138; D-024).
- **Expected Behavior:** Keep backwards-compatible limit/offset with strict max limit (e.g. <=100) and default date-range filtering (from/to) so calendar/list views never full-scan historical years.
- **Requirement Source:** D-024
- **Related Components:** services/platform-api/app/modules/events/router.py; events/service.py
- **Alternatives:** A) Unbounded list; B) Bounded limit + indexed (organization_id, starts_at) range filters.
- **Selected Decision:** Option B: Indexed date-range filtering + bounded page size.
- **Rationale:** Keeps queries <10ms even after 5+ years of recurring events.
- **Required Changes:** Confirm index coverage on (organization_id, starts_at) and enforce max limit.
- **Acceptance Criteria:** Range-filtered event queries use index scan and enforce limit <= 100.
- **Verification Method:** test_events.py + perf_probe.py.
- **Potential Regressions:** None.

### Q-094: How are Event announcements safely dispatched to n8n/Telegram/Email without spamming on draft edits?

- **ID:** `Q-094`
- **Question:** How are Event announcements safely dispatched to n8n/Telegram/Email without spamming on draft edits?
- **Current Behavior:** events.event_published is emitted strictly on transition into SCHEDULED, never on DRAFT saves.
- **Expected Behavior:** Emit events.event_published only on transition to SCHEDULED (and events.event_cancelled only when cancelling a PUBLIC event), preventing draft noise.
- **Requirement Source:** ADR-0006; ADR-0016
- **Related Components:** services/platform-api/app/modules/events/service.py
- **Alternatives:** A) Emit webhook on every PATCH; B) Emit announcement events only on publish/cancel of public events.
- **Selected Decision:** Option B: Emit only on publish and public cancel.
- **Rationale:** Prevents noisy duplicate Slack/Telegram/email spam during event drafting.
- **Required Changes:** Verify cancelling a DRAFT event does NOT emit public cancellation announcements.
- **Acceptance Criteria:** DRAFT cancel produces zero public announcement webhooks.
- **Verification Method:** test_events.py + test_webhooks.py.
- **Potential Regressions:** None.

---

## 4.6 Booking

### Q-095: Why did rotating OFFICEFLOW_SECRETS_KEYS break Google Calendar connections in baseline?

- **ID:** `Q-095`
- **Question:** Why did rotating OFFICEFLOW_SECRETS_KEYS break Google Calendar connections in baseline?
- **Current Behavior:** booking/calendar_admin.py:98 encrypts CalendarConnection.credentials with AES-GCM, but core/jobs.py:92-113 secrets.reencrypt only scans integration.webhook_subscriptions.
- **Expected Behavior:** Register booking.CalendarConnection.credentials in Core's secret_rotators registry so every key rotation re-encrypts calendar credentials alongside webhook secrets.
- **Requirement Source:** ADR-0012; ADR-0022; C-032; D-026
- **Related Components:** services/platform-api/app/modules/booking/calendar_admin.py; app/core/jobs.py
- **Alternatives:** A) Re-enter Google JSON keys manually after every key rotation; B) Automatic re-encryption via Core secret_rotators registry.
- **Selected Decision:** Option B: Register CalendarConnection rotator with Core.
- **Rationale:** Enables zero-downtime key rotation across the entire platform.
- **Required Changes:** Implement reencrypt_calendar_connections() in booking and register via ModuleSpec.secret_rotators.
- **Acceptance Criteria:** After key rotation + secrets.reencrypt + dropping old kid, CalendarConnection credentials still decrypt cleanly.
- **Verification Method:** test_booking.py::test_secret_rotation_reencrypts_calendar_credentials.
- **Potential Regressions:** Row with status=REVOKED has credentials=NULL; skip NULL credentials cleanly.

### Q-096: How should Google Calendar API transient failures (429 rate limit, 503 outage, expired OAuth token) be handled safely?

- **ID:** `Q-096`
- **Question:** How should Google Calendar API transient failures (429 rate limit, 503 outage, expired OAuth token) be handled safely?
- **Current Behavior:** booking/providers.py and sync.py implement Google + mock providers, but real Google HTTP error/backoff paths were never live-tested (D-028).
- **Expected Behavior:** Test bounded exponential backoff with MockTransport simulating 429/503/401 responses, keep SYNC_ERROR GiST exclusion lock on exhaustion, and surface OPEN CalendarSyncIssue.
- **Requirement Source:** ADR-0014; D-028
- **Related Components:** services/platform-api/app/modules/booking/providers.py; booking/sync.py
- **Alternatives:** A) Infinite retry loop blocking worker; B) Bounded retry + outbox backoff + OPEN CalendarSyncIssue.
- **Selected Decision:** Option B: Bounded retries + visible sync issue.
- **Rationale:** Prevents worker deadlock while guaranteeing zero silent double-bookings.
- **Required Changes:** Add transport-level HTTP tests simulating 429/503/401 responses from Google Calendar API.
- **Acceptance Criteria:** 429/503 triggers clean retry and eventual SYNC_ERROR + OPEN CalendarSyncIssue without crashing worker.
- **Verification Method:** test_booking.py transport simulation tests.
- **Potential Regressions:** None.

### Q-097: What happens when a Booking stays in SYNC_ERROR for days without admin attention?

- **ID:** `Q-097`
- **Question:** What happens when a Booking stays in SYNC_ERROR for days without admin attention?
- **Current Behavior:** booking/models.py:70-71 intentionally keeps SYNC_ERROR inside ex_bookings_no_overlap to prevent double-booking, but nothing alerts operators if it lingers (D-030).
- **Expected Behavior:** Keep the safety exclusion lock, expose open calendar sync issues in Prometheus/Grafana, and add an alert rule firing when OPEN sync issues persist beyond threshold.
- **Requirement Source:** ADR-0014; C-013; D-030
- **Related Components:** infrastructure/monitoring/prometheus/alerts.yml; modules/booking/sync.py
- **Alternatives:** A) Auto-cancel SYNC_ERROR after 1h (double-booking hazard); B) Keep lock + add Prometheus alert & UI retry/cancel actions.
- **Selected Decision:** Option B: Keep lock + alerting + one-click retry/cancel.
- **Rationale:** Preserves room-safety invariant while ensuring operators resolve stuck syncs promptly.
- **Required Changes:** Add aged CalendarSyncIssue alert in alerts.yml and verify Booking metric hook reports open count.
- **Acceptance Criteria:** Prometheus alert rule validates with promtool and fires when open sync issues > 0 for threshold duration.
- **Verification Method:** promtool check rules + booking metric test.
- **Potential Regressions:** None.

### Q-098: How should offboarding an employee handle their upcoming room/equipment bookings?

- **ID:** `Q-098`
- **Question:** How should offboarding an employee handle their upcoming room/equipment bookings?
- **Current Behavior:** Baseline deactivation leaves future CONFIRMED bookings held by departed employees, wasting conference room capacity.
- **Expected Behavior:** Offboarding cancels the user's future standalone CONFIRMED/PENDING_EXTERNAL bookings (preserving past bookings and event-linked company bookings unless explicitly requested) and frees slots immediately.
- **Requirement Source:** ADR-0022
- **Related Components:** services/platform-api/app/modules/booking/service.py
- **Alternatives:** A) Cancel ALL bookings including past & company-event rooms; B) Cancel future standalone personal bookings only; flag event-linked ones.
- **Selected Decision:** Option B: Cancel future standalone bookings, preserve past history and company-event rooms.
- **Rationale:** Frees wasted slots immediately without cancelling the conference room booked for a 30-person company event.
- **Required Changes:** Implement booking on_offboard hook cancelling future standalone bookings and enqueuing external calendar deletions.
- **Acceptance Criteria:** Departed employee's future solo room booking becomes CANCELLED and slot becomes immediately bookable by peers.
- **Verification Method:** test_offboarding.py.
- **Potential Regressions:** External calendar delete failing for a cancelled booking; handled via standard outbox retry + sync issue.

### Q-099: How should deactivating a Resource (e.g. room under renovation) handle existing future bookings?

- **ID:** `Q-099`
- **Question:** How should deactivating a Resource (e.g. room under renovation) handle existing future bookings?
- **Current Behavior:** Setting Resource.status='INACTIVE' blocks new bookings but gives no warning about existing future CONFIRMED bookings (D-031).
- **Expected Behavior:** Deactivating a Resource blocks new bookings, emits booking.resource_deactivated with count/IDs of impacted future bookings, and alerts office managers/booking owners.
- **Requirement Source:** D-031
- **Related Components:** services/platform-api/app/modules/booking/service.py
- **Alternatives:** A) Silently leave meetings booked in a closed room; B) Emit resource_deactivated event & notify affected booking owners.
- **Selected Decision:** Option B: Notify impacted owners and report count to admin.
- **Rationale:** Prevents teams showing up to a conference room that is under maintenance.
- **Required Changes:** Query future active bookings on resource deactivation and emit notification/outbox event.
- **Acceptance Criteria:** Deactivating a resource with 2 future bookings notifies both owners and prevents any new booking.
- **Verification Method:** test_booking.py.
- **Potential Regressions:** None.

### Q-100: How are room capacity and max_booking_minutes constraints enforced?

- **ID:** `Q-100`
- **Question:** How are room capacity and max_booking_minutes constraints enforced?
- **Current Behavior:** booking.resources has CheckConstraint capacity > 0 and max_booking_minutes BETWEEN 5 AND 10080 (booking/models.py:30-31); booking/service.py checks attendee_count <= resource.capacity.
- **Expected Behavior:** Enforce both duration cap and attendee capacity server-side on create/reschedule and surface clear field errors in Resources.tsx.
- **Requirement Source:** ADR-0001
- **Related Components:** services/platform-api/app/modules/booking/models.py; booking/service.py
- **Alternatives:** A) Frontend-only validation; B) Server-side + DB check constraints.
- **Selected Decision:** Option B: Server-side + DB constraints.
- **Rationale:** Prevents API/AI callers from booking a 4-seat huddle room for 40 attendees or hogging a room for 30 days.
- **Required Changes:** Verify AI agent booking tool also respects capacity and max_booking_minutes.
- **Acceptance Criteria:** Booking exceeding capacity or max_booking_minutes returns 422.
- **Verification Method:** test_booking.py + test_agent.py.
- **Potential Regressions:** None.

### Q-101: How should recurring bookings for recurring EventSeries be supported without all-or-nothing fragility?

- **ID:** `Q-101`
- **Question:** How should recurring bookings for recurring EventSeries be supported without all-or-nothing fragility?
- **Current Behavior:** Bookings are single-slot only in baseline (D-029); recurring events require manual room booking per occurrence.
- **Expected Behavior:** Support batch availability checking / multi-slot booking helper that reports per-slot conflicts cleanly instead of opaque failures.
- **Requirement Source:** D-029
- **Related Components:** services/platform-api/app/modules/booking/service.py; booking/router.py
- **Alternatives:** A) No batch availability check; B) Batch availability & multi-slot booking helper respecting GiST exclusion per slot.
- **Selected Decision:** Option B: Batch availability check with explicit conflict list.
- **Rationale:** Makes reserving rooms for weekly meetings practical while maintaining atomic per-slot conflict guarantees.
- **Required Changes:** Add batch availability/booking helper or clearly document conflict report response shape.
- **Acceptance Criteria:** Checking 4 weekly slots when week 3 is busy returns exact conflict for week 3.
- **Verification Method:** test_booking.py.
- **Potential Regressions:** Partial failure semantics must be explicit (atomic all-or-nothing vs skip-conflicts flag).

### Q-102: What happens when a CalendarConnection is revoked while resources remain mapped to it?

- **ID:** `Q-102`
- **Question:** What happens when a CalendarConnection is revoked while resources remain mapped to it?
- **Current Behavior:** booking/calendar_admin.py:127-134 wipes credentials, sets status='REVOKED', keeps resource mappings visible, and rejects new bookings on those resources with calendar_unavailable.
- **Expected Behavior:** Preserve this fail-closed behavior so admins immediately notice broken external mappings rather than silently diverging from Google Calendar.
- **Requirement Source:** ADR-0014
- **Related Components:** services/platform-api/app/modules/booking/calendar_admin.py
- **Alternatives:** A) Silently fall back to INTERNAL mode (causes double-bookings with Google Calendar); B) Fail closed with calendar_unavailable until admin remaps or switches mode.
- **Selected Decision:** Option B: Fail closed until admin acts.
- **Rationale:** Prevents split-brain room bookings after revoking a compromised Google service account.
- **Required Changes:** Keep existing revocation tests passing alongside new secret rotation tests.
- **Acceptance Criteria:** New booking on revoked EXTERNAL resource fails with calendar_unavailable; credentials column is NULL.
- **Verification Method:** test_booking.py.
- **Potential Regressions:** None.

### Q-103: How do MIRROR vs EXTERNAL calendar modes differ in source-of-truth authority?

- **ID:** `Q-103`
- **Question:** How do MIRROR vs EXTERNAL calendar modes differ in source-of-truth authority?
- **Current Behavior:** INTERNAL = OfficeFlow only; MIRROR = OfficeFlow authoritative + async push to external calendar; EXTERNAL = external calendar authoritative (starts PENDING_EXTERNAL until confirmed).
- **Expected Behavior:** Maintain explicit mode semantics documented in ADR-0014 and displayed clearly in Resources.tsx.
- **Requirement Source:** ADR-0014
- **Related Components:** services/platform-api/app/modules/booking/models.py; booking/sync.py
- **Alternatives:** A) Single ambiguous two-way sync; B) Explicit INTERNAL / MIRROR / EXTERNAL modes.
- **Selected Decision:** Option B: Explicit three-mode contract.
- **Rationale:** Eliminates two-way sync conflict ambiguity.
- **Required Changes:** Ensure UI clearly distinguishes PENDING_EXTERNAL from CONFIRMED.
- **Acceptance Criteria:** EXTERNAL booking stays PENDING_EXTERNAL until sync confirms; MIRROR confirms immediately and queues push.
- **Verification Method:** test_booking.py + E2E I.
- **Potential Regressions:** None.

### Q-104: Can a regular employee cancel someone else's booking or create an admin BLOCK?

- **ID:** `Q-104`
- **Question:** Can a regular employee cancel someone else's booking or create an admin BLOCK?
- **Current Behavior:** booking/service.py allows owners to cancel their own bookings and requires BOOKINGS_MANAGE_RESOURCES to cancel others' bookings or create BLOCK entries.
- **Expected Behavior:** Maintain strict RBAC separation between personal RESERVATION and administrative BLOCK / override cancellation, auditing all admin overrides.
- **Requirement Source:** ADR-0004
- **Related Components:** services/platform-api/app/modules/booking/service.py
- **Alternatives:** A) Open cancellation by any employee; B) Owner or OFFICE_MANAGER/ORG_ADMIN only.
- **Selected Decision:** Option B: Strict ownership + OFFICE_MANAGER override.
- **Rationale:** Prevents employees from bumping colleagues out of booked conference rooms.
- **Required Changes:** Keep negative authorization tests for cross-user booking cancel and BLOCK creation.
- **Acceptance Criteria:** Peer employee attempting to cancel another user's booking gets 403.
- **Verification Method:** test_booking.py.
- **Potential Regressions:** None.

### Q-105: How are free/busy external calendar imports deduplicated against OfficeFlow's own mirrored events?

- **ID:** `Q-105`
- **Question:** How are free/busy external calendar imports deduplicated against OfficeFlow's own mirrored events?
- **Current Behavior:** booking.bookings has partial unique index uq_bookings_external_event on (resource_id, external_event_id) WHERE external_event_id IS NOT NULL (booking/models.py:111-117).
- **Expected Behavior:** Keep uq_bookings_external_event so inbound calendar polls recognize OfficeFlow's own mirrored event IDs and never trigger self-conflict loops.
- **Requirement Source:** ADR-0014
- **Related Components:** services/platform-api/app/modules/booking/models.py:111-117; booking/sync.py
- **Alternatives:** A) Match by title string (fragile); B) Match by unique (resource_id, external_event_id).
- **Selected Decision:** Option B: Unique external_event_id index.
- **Rationale:** Prevents infinite mirror-echo loops.
- **Required Changes:** Preserve unique index and echo-prevention test coverage.
- **Acceptance Criteria:** Pulling external calendar after pushing a MIRROR booking creates zero duplicate EXTERNAL blocks.
- **Verification Method:** test_booking.py.
- **Potential Regressions:** None.

### Q-106: Are past bookings immutable once their end time has passed?

- **ID:** `Q-106`
- **Question:** Are past bookings immutable once their end time has passed?
- **Current Behavior:** booking/service.py allows cancelling active bookings, but cancelling historical finished bookings would distort utilization audit.
- **Expected Behavior:** Reject cancellation of bookings whose ends_at is already in the past (returning 409 booking_already_ended) while allowing future/in-progress cancellation.
- **Requirement Source:** ADR-0005
- **Related Components:** services/platform-api/app/modules/booking/service.py
- **Alternatives:** A) Allow cancelling last month's meeting; B) Guard against cancelling already-ended bookings.
- **Selected Decision:** Option B: Protect past utilization records from retroactive cancellation.
- **Rationale:** Preserves accurate room utilization analytics.
- **Required Changes:** Verify end-time guard on user cancel (still allowing SYNC_ERROR resolution cleanup).
- **Acceptance Criteria:** Cancelling a booking that ended yesterday returns 409.
- **Verification Method:** test_booking.py.
- **Potential Regressions:** Test fixtures creating bookings near 'now'; ensure test clocks use future timestamps.

### Q-107: How does booking availability search handle timezone boundaries and working hours?

- **ID:** `Q-107`
- **Question:** How does booking availability search handle timezone boundaries and working hours?
- **Current Behavior:** Availability queries accept ISO-8601 TIMESTAMPTZ start/end bounds and query overlapping active rows via PostgreSQL range operator.
- **Expected Behavior:** Require timezone-aware ISO-8601 timestamps on all availability and booking endpoints (rejecting naive timestamps with 422).
- **Requirement Source:** ADR-0005
- **Related Components:** services/platform-api/app/modules/booking/schemas.py
- **Alternatives:** A) Assume server local timezone for naive strings; B) Reject naive timestamps strictly.
- **Selected Decision:** Option B: Require timezone-aware timestamps.
- **Rationale:** Prevents 2-3 hour booking shifts between UTC servers and Europe/Kyiv browsers.
- **Required Changes:** Verify Pydantic validators reject naive datetimes on BookingCreate and availability query.
- **Acceptance Criteria:** Naive timestamp '2026-12-22T10:00:00' without Z/offset returns 422.
- **Verification Method:** test_booking.py.
- **Potential Regressions:** None.

### Q-108: How does the AI Agent check room availability before proposing a booking?

- **ID:** `Q-108`
- **Question:** How does the AI Agent check room availability before proposing a booking?
- **Current Behavior:** ai-agent/app/tools/catalog.py provides read-only list_resources and check_availability tools called before creating a write Action proposal.
- **Expected Behavior:** Always verify real-time availability at proposal time AND handle 409 booking_conflict gracefully if another user grabs the slot before the human clicks Confirm.
- **Requirement Source:** ADR-0017; E2E F
- **Related Components:** services/ai-agent/app/tools/catalog.py; app/agents/service.py
- **Alternatives:** A) Hold a soft lock on rooms during AI chat (DoS vector); B) Check availability at proposal + rely on GiST 409 on confirm.
- **Selected Decision:** Option B: No speculative soft locks; clear conflict handling on confirm.
- **Rationale:** Prevents abandoned AI chats from locking conference rooms for 30 minutes.
- **Required Changes:** Verify AI confirmation surfaces a friendly conflict message if slot became busy between proposal and confirmation.
- **Acceptance Criteria:** Conflicting AI booking confirmation marks step failed with conflict message and leaves DB consistent.
- **Verification Method:** services/ai-agent/tests/test_agent.py.
- **Potential Regressions:** None.

### Q-109: Can an employee book an INACTIVE resource or link a booking to another organization's Event?

- **ID:** `Q-109`
- **Question:** Can an employee book an INACTIVE resource or link a booking to another organization's Event?
- **Current Behavior:** Composite FK fk_bookings_event prevents cross-org event linking; service checks resource.status == 'ACTIVE'.
- **Expected Behavior:** Keep both checks (returning 404 for cross-org event/resource and 409 resource_inactive for inactive resources).
- **Requirement Source:** ADR-0002
- **Related Components:** services/platform-api/app/modules/booking/service.py
- **Alternatives:** A) Rely on UI filtering only; B) Server + DB composite FK enforcement.
- **Selected Decision:** Option B: Server + DB enforcement.
- **Rationale:** Protects against direct API calls and race conditions during resource deactivation.
- **Required Changes:** Keep isolation & inactive-resource tests green.
- **Acceptance Criteria:** Booking INACTIVE resource returns 409; cross-org event_id returns 404.
- **Verification Method:** test_booking.py + test_isolation.py.
- **Potential Regressions:** None.

### Q-110: How should booking metrics be exposed to Prometheus after removing raw SQL from core/observability.py?

- **ID:** `Q-110`
- **Question:** How should booking metrics be exposed to Prometheus after removing raw SQL from core/observability.py?
- **Current Behavior:** core/observability.py:112 directly queried booking.calendar_sync_issues.
- **Expected Behavior:** Booking module registers its metric provider via ModuleSpec.metric_providers exposing open calendar_sync_issues count and aged SYNC_ERROR bookings count.
- **Requirement Source:** ADR-0021; C-001
- **Related Components:** services/platform-api/app/modules/booking/__init__.py; app/core/observability.py
- **Alternatives:** A) Drop booking metrics; B) Register Booking metric provider via Module SDK.
- **Selected Decision:** Option B: Module SDK metric provider.
- **Rationale:** Restores Core modularity while enriching Booking observability.
- **Required Changes:** Register booking metric provider on ModuleSpec and verify Grafana integrations dashboard queries stay unbroken.
- **Acceptance Criteria:** /metrics continues exporting officeflow_calendar_sync_issues_open with zero booking references in core/observability.py.
- **Verification Method:** test_module_boundaries.py + /metrics scrape test.
- **Potential Regressions:** Metric name rename breaking Grafana dashboard JSON; keep exact existing Prometheus metric name.

---

## 4.7 Food

### Q-111: Why did Vendor.delivery_fee_minor edits retroactively corrupt already-open or locked FoodSessions?

- **ID:** `Q-111`
- **Question:** Why did Vendor.delivery_fee_minor edits retroactively corrupt already-open or locked FoodSessions?
- **Current Behavior:** food/service.py:495-498 _fees() queries live Vendor.delivery_fee_minor on every compute(), unlike MenuItem.price_minor which is snapshotted onto OrderLine.
- **Expected Behavior:** Snapshot delivery_fee_minor and min_order_minor onto SessionVendor when the session is created so vendor catalog edits apply strictly to future sessions.
- **Requirement Source:** ADR-0008; C-031; D-032; INV-DAT-05
- **Related Components:** services/platform-api/app/modules/food/models.py; food/service.py
- **Alternatives:** A) Freeze Vendor updates globally while any session is open; B) Snapshot delivery_fee_minor & min_order_minor onto food.session_vendors.
- **Selected Decision:** Option B: Per-session snapshot on food.session_vendors.
- **Rationale:** Guarantees financial consistency between employee previews, locked totals, and Finance expense requests.
- **Required Changes:** Add snapshot columns on food.session_vendors (with migration backfill) and read exclusively from snapshot in _fees() and eligibility evaluation.
- **Acceptance Criteria:** Changing Vendor.delivery_fee_minor after session creation/lock leaves existing session totals and Finance request amount untouched.
- **Verification Method:** test_food.py::test_vendor_delivery_fee_change_does_not_mutate_locked_session.
- **Potential Regressions:** Existing session_vendors rows created before migration; backfill from Vendor in Alembic upgrade().

### Q-112: How should Food create and cancel linked Finance ExpenseRequests without importing Finance ORM models or private helpers?

- **ID:** `Q-112`
- **Question:** How should Food create and cancel linked Finance ExpenseRequests without importing Finance ORM models or private helpers?
- **Current Behavior:** food/service.py:247,799-800,896-897 directly imports finance._category, finance._cancel, and ExpenseRequest.
- **Expected Behavior:** Food calls Finance exclusively via a public typed FinanceFacade registered in Core, never touching finance.models or underscore helpers.
- **Requirement Source:** ADR-0021; C-002; D-033; INV-OWN-01
- **Related Components:** services/platform-api/app/modules/food/service.py; app/modules/finance/
- **Alternatives:** A) Keep direct ORM import; B) Public FinanceFacade registered in Core service registry.
- **Selected Decision:** Option B: Public FinanceFacade.
- **Rationale:** Eliminates the worst cross-module coupling leak in the codebase while retaining atomic cancellation.
- **Required Changes:** Implement FinanceFacade (verify_category, create_request, cancel_request), wire food/service.py to it, and lock down with AST boundary test.
- **Acceptance Criteria:** Zero imports of app.modules.finance.models or private helpers in food/service.py; all food-finance tests pass.
- **Verification Method:** test_module_boundaries.py + test_food.py.
- **Potential Regressions:** Food session referencing Finance when Finance is subsequently disabled; facade handles disabled state cleanly.

### Q-113: How are shared food items (e.g. pizzas split among 3 employees) allocated without losing or inventing kopecks?

- **ID:** `Q-113`
- **Question:** How are shared food items (e.g. pizzas split among 3 employees) allocated without losing or inventing kopecks?
- **Current Behavior:** food/allocation.py implements Hamilton largest-remainder allocation with deterministic sorted user_id tie-breaking.
- **Expected Behavior:** Maintain Hamilton allocation for both SharedItem costs and per-vendor delivery fee splits, ensuring sum(participant_shares) == total_minor for every session.
- **Requirement Source:** ADR-0008; C-017; INV-DAT-04
- **Related Components:** services/platform-api/app/modules/food/allocation.py; food/service.py
- **Alternatives:** A) Round up every share (overcharges participants); B) Keep Hamilton largest-remainder deterministic allocation.
- **Selected Decision:** Option B: Hamilton largest-remainder allocation.
- **Rationale:** Mathematically guarantees penny-exact conservation with deterministic reproducibility.
- **Required Changes:** Keep property tests across odd remainders and uneven weights (1..100).
- **Acceptance Criteria:** sum(participant_shares) == vendor subtotal + delivery fee across all tested edge cases.
- **Verification Method:** test_allocation.py + test_food.py.
- **Potential Regressions:** None.

### Q-114: What happens when an employee who placed orders in an OPEN vs LOCKED FoodSession is offboarded?

- **ID:** `Q-114`
- **Question:** What happens when an employee who placed orders in an OPEN vs LOCKED FoodSession is offboarded?
- **Current Behavior:** Baseline has no offboarding hook in Food, leaving departed employees in OPEN sessions (inflating food orders).
- **Expected Behavior:** Offboarding drops the user's OrderLines and SharedItemShares from OPEN sessions only, while leaving LOCKED/SUBMITTED/COMPLETED sessions untouched for accounting integrity.
- **Requirement Source:** ADR-0022; D-035
- **Related Components:** services/platform-api/app/modules/food/service.py
- **Alternatives:** A) Delete user's lines from all sessions including COMPLETED (corrupts finance history); B) Drop lines only from OPEN sessions.
- **Selected Decision:** Option B: Clean OPEN sessions only, preserve locked/historical snapshots.
- **Rationale:** Avoids ordering lunch for someone who left while preserving immutable financial/vendor history.
- **Required Changes:** Implement food on_offboard hook deleting OrderLines & SharedItemShares in OPEN sessions (cleaning empty SharedItems if sole sharer).
- **Acceptance Criteria:** Departed user's OPEN order lines vanish immediately; LOCKED/COMPLETED sessions remain unchanged.
- **Verification Method:** test_offboarding.py.
- **Potential Regressions:** SharedItem losing its last participant when sole sharer is offboarded; delete empty SharedItem cleanly so weights sum > 0.

### Q-115: How does MIXED funding (company cap per person + employee remainder) split delivery fees fairly?

- **ID:** `Q-115`
- **Question:** How does MIXED funding (company cap per person + employee remainder) split delivery fees fairly?
- **Current Behavior:** food/service.py:501-525 computes participant total = items + delivery_fee_share, then applies company funding cap (COMPANY / EMPLOYEE / MIXED).
- **Expected Behavior:** Preserve deterministic per-person cap math where company_pays_minor = min(total, cap) and employee_pays_minor = total - company_pays_minor, strictly summing to session total.
- **Requirement Source:** ADR-0008
- **Related Components:** services/platform-api/app/modules/food/service.py:501-530
- **Alternatives:** A) Apply cap before delivery fee inconsistently; B) Apply cap consistently to participant total (items + snapshotted delivery fee share).
- **Selected Decision:** Option B: Apply cap to participant total with snapshotted delivery fee.
- **Rationale:** Easy for employees to understand and keeps company total aligned with the linked Finance ExpenseRequest.
- **Required Changes:** Verify MIXED funding totals match Finance ExpenseRequest estimated_amount_minor even after Vendor fee edits.
- **Acceptance Criteria:** sum(company_pays_minor) == linked ExpenseRequest.estimated_amount_minor.
- **Verification Method:** test_food.py.
- **Potential Regressions:** None.

### Q-116: What happens if a vendor falls below min_order_minor when a multi-vendor FoodSession locks?

- **ID:** `Q-116`
- **Question:** What happens if a vendor falls below min_order_minor when a multi-vendor FoodSession locks?
- **Current Behavior:** FulfillmentGroup enters INELIGIBLE; organizer must explicitly DROP that vendor or OVERRIDE eligibility before the session can proceed to SUBMITTED.
- **Expected Behavior:** Preserve the explicit INELIGIBLE gate, ensuring dropped vendors are excluded from participant costs, delivery fees, and linked Finance requests.
- **Requirement Source:** ADR-0008; C-018; State Machine #4
- **Related Components:** services/platform-api/app/modules/food/service.py
- **Alternatives:** A) Silently drop vendor without organizer consent; B) Explicit INELIGIBLE gate requiring audited DROP or OVERRIDE.
- **Selected Decision:** Option B: Audited DROP or OVERRIDE.
- **Rationale:** Prevents surprise lunch cancellations while enforcing vendor rules.
- **Required Changes:** Verify min_order_minor is evaluated against the snapshotted SessionVendor.min_order_minor.
- **Acceptance Criteria:** Dropping an INELIGIBLE vendor recalculates participant shares and company total excluding dropped vendor.
- **Verification Method:** test_food.py.
- **Potential Regressions:** All vendors dropped leaving zero eligible groups; block submission with clear 409 error.

### Q-117: Can an employee sneak in an order line after the order_deadline passes before the background lock job runs?

- **ID:** `Q-117`
- **Question:** Can an employee sneak in an order line after the order_deadline passes before the background lock job runs?
- **Current Behavior:** food/jobs.py locks due sessions periodically; food/service.py also validates order_deadline on write.
- **Expected Behavior:** Enforce BOTH `status == 'OPEN'` AND `now < session.order_deadline` under the FoodSession FOR UPDATE lock so late orders are rejected even if the worker is 30 seconds behind.
- **Requirement Source:** ADR-0008
- **Related Components:** services/platform-api/app/modules/food/service.py; food/jobs.py
- **Alternatives:** A) Rely only on worker poll interval; B) Enforce server clock deadline check inline on every order write + worker lock job.
- **Selected Decision:** Option B: Inline deadline check + worker lock job.
- **Rationale:** Eliminates the deadline race window between order_deadline and scheduler tick.
- **Required Changes:** Verify order placement 1 second after order_deadline returns 409 even before worker runs.
- **Acceptance Criteria:** Post-deadline order write returns 409 immediately.
- **Verification Method:** test_food.py deadline tests.
- **Potential Regressions:** None.

### Q-118: What happens if the linked Finance ExpenseRequest for a FoodSession is REJECTED?

- **ID:** `Q-118`
- **Question:** What happens if the linked Finance ExpenseRequest for a FoodSession is REJECTED?
- **Current Behavior:** FoodSession is in PENDING_APPROVAL waiting on Finance; Finance rejection emits finance.request_rejected.
- **Expected Behavior:** Handle finance rejection explicitly: notify organizer and allow cancelling the session or revising/switching to EMPLOYEE funding without leaving the session permanently wedged in PENDING_APPROVAL.
- **Requirement Source:** ADR-0008; State Machine #3
- **Related Components:** services/platform-api/app/modules/food/service.py; food/notifications.py
- **Alternatives:** A) Leave FoodSession stuck in PENDING_APPROVAL forever; B) Surface rejection clearly and allow organizer cancel or resolution.
- **Selected Decision:** Option B: Explicit rejection handling & organizer notification.
- **Rationale:** Prevents wedged food orders when Finance rejects an over-budget lunch.
- **Required Changes:** Verify food consumer handles finance.request_rejected cleanly and test organizer cancel recovery.
- **Acceptance Criteria:** Rejected finance request notifies food organizer and permits clean cancellation.
- **Verification Method:** test_food.py.
- **Potential Regressions:** None.

### Q-119: How are standalone FoodSessions (no linked Event) supported alongside event-linked catering?

- **ID:** `Q-119`
- **Question:** How are standalone FoodSessions (no linked Event) supported alongside event-linked catering?
- **Current Behavior:** FoodSession.event_id is nullable; E2E C specifically verifies independent sessions without an Event.
- **Expected Behavior:** Keep event_id strictly optional so Friday team lunches work even if the Events module is disabled for an organization.
- **Requirement Source:** ADR-0008; E2E C
- **Related Components:** services/platform-api/app/modules/food/models.py; food/service.py
- **Alternatives:** A) Require every FoodSession to belong to an Event; B) Keep event_id optional and validate via Core reference facade only when provided.
- **Selected Decision:** Option B: Standalone sessions fully supported.
- **Rationale:** Daily/weekly office lunches rarely correspond to formal company events.
- **Required Changes:** Test creating and completing a FoodSession while Events module is disabled.
- **Acceptance Criteria:** Standalone FoodSession completes end-to-end with Events module disabled.
- **Verification Method:** test_food.py + test_modules.py.
- **Potential Regressions:** None.

### Q-120: How is vendor procurement CSV export protected from formula injection and encoding issues?

- **ID:** `Q-120`
- **Question:** How is vendor procurement CSV export protected from formula injection and encoding issues?
- **Current Behavior:** food/service.py:930-937 prepends single quote on dangerous item names only, omitting other exported text cells (D-036).
- **Expected Behavior:** Sanitize all exported string cells against CSV formula injection (`=`, `+`, `-`, `@`, `\t`, `\r`) and export clean UTF-8 CSV (handling Ukrainian menu names cleanly).
- **Requirement Source:** D-036
- **Related Components:** services/platform-api/app/modules/food/service.py:930-937
- **Alternatives:** A) Escape item name only; B) Escape every text cell via centralized sanitizer.
- **Selected Decision:** Option B: Centralized CSV formula sanitizer.
- **Rationale:** Vendor procurement teams open CSVs directly in Excel, which executes unescaped leading formulas.
- **Required Changes:** Apply centralized sanitize_csv_cell() across Food CSV export and add Ukrainian + formula-injection test cases.
- **Acceptance Criteria:** CSV with Ukrainian item names and '=HYPERLINK(...)' exports safely escaped in UTF-8.
- **Verification Method:** test_food.py.
- **Potential Regressions:** None.

### Q-121: How does multi-vendor session currency consistency work?

- **ID:** `Q-121`
- **Question:** How does multi-vendor session currency consistency work?
- **Current Behavior:** food.vendors has currency check `^[A-Z]{3}$`; mixing a UAH vendor and USD vendor in one session would break subtotal summation and Finance request creation.
- **Expected Behavior:** Reject adding a Vendor to a FoodSession if its currency differs from the session's currency (422 currency_mismatch), preserving INV-DAT-06.
- **Requirement Source:** ADR-0008; INV-DAT-06
- **Related Components:** services/platform-api/app/modules/food/service.py
- **Alternatives:** A) Sum minor units across currencies (corrupt money!); B) Enforce uniform ISO-4217 currency across all vendors in one FoodSession.
- **Selected Decision:** Option B: Enforce single currency per FoodSession.
- **Rationale:** Prevents nonsensical addition of UAH kopecks and USD cents.
- **Required Changes:** Verify session creation/vendor attach validates vendor.currency == session.currency.
- **Acceptance Criteria:** Attempting to attach a USD vendor to a UAH session returns 422 currency_mismatch.
- **Verification Method:** test_food.py.
- **Potential Regressions:** None.

### Q-122: Can an employee order a MenuItem that has been marked unavailable or belongs to a vendor not attached to the session?

- **ID:** `Q-122`
- **Question:** Can an employee order a MenuItem that has been marked unavailable or belongs to a vendor not attached to the session?
- **Current Behavior:** food/service.py validates item availability and membership in session_vendors.
- **Expected Behavior:** Reject unavailable items (409 item_unavailable) and non-session vendors (422 vendor_not_in_session) while keeping historical lines intact if an item is later marked unavailable.
- **Requirement Source:** ADR-0008
- **Related Components:** services/platform-api/app/modules/food/service.py
- **Alternatives:** A) Cascade-delete orders if item becomes unavailable; B) Block new selections only, preserve existing lines.
- **Selected Decision:** Option B: Block new orders, preserve existing lines (organizer can coordinate if vendor runs out).
- **Rationale:** Avoids silently erasing an employee's lunch order without notice.
- **Required Changes:** Keep existing availability guard tests green.
- **Acceptance Criteria:** Ordering unavailable item returns 409; disabling item later does not delete existing OrderLine.
- **Verification Method:** test_food.py.
- **Potential Regressions:** None.

### Q-123: How does department-scoped FoodSession audience enforcement work?

- **ID:** `Q-123`
- **Question:** How does department-scoped FoodSession audience enforcement work?
- **Current Behavior:** food.sessions supports audience IN ('ORGANIZATION', 'DEPARTMENT') with composite FK to core.departments.
- **Expected Behavior:** Verify employees outside the target department cannot view or place orders in a DEPARTMENT-scoped FoodSession (403/404).
- **Requirement Source:** ADR-0004; ADR-0008
- **Related Components:** services/platform-api/app/modules/food/service.py
- **Alternatives:** A) Allow any employee to join department lunch; B) Strictly enforce department audience check on view & order.
- **Selected Decision:** Option B: Strict department audience guard.
- **Rationale:** Prevents cross-department misuse of a department's team-lunch budget.
- **Required Changes:** Keep cross-department food audience tests passing.
- **Acceptance Criteria:** User from Dept B attempting to add OrderLine to Dept A session gets 403/404.
- **Verification Method:** test_food.py.
- **Potential Regressions:** None.

### Q-124: How should vendor order preparation webhook integrate with n8n without triggering duplicate vendor emails?

- **ID:** `Q-124`
- **Question:** How should vendor order preparation webhook integrate with n8n without triggering duplicate vendor emails?
- **Current Behavior:** automation/n8n/workflows/vendor-order-preparation.json has responseMode='responseNode' after HTTP CSV export + emailSend with 3 retries each (>5s platform timeout).
- **Expected Behavior:** Harden vendor-order-preparation.json to verify HMAC + X-OfficeFlow-Delivery-Id dedup and respond 202 Accepted immediately before exporting CSV and emailing procurement.
- **Requirement Source:** ADR-0016; ADR-0025; C-034; D-055
- **Related Components:** automation/n8n/workflows/vendor-order-preparation.json; platform-api/app/core/webhooks.py
- **Alternatives:** A) Keep synchronous email before Respond 204 (duplicates orders on slow SMTP!); B) Immediate 202 Accepted ack + delivery-ID deduplication.
- **Selected Decision:** Option B: Immediate 202 ack + dedup.
- **Rationale:** Sending duplicate lunch orders to a catering vendor costs real money.
- **Required Changes:** Refactor vendor-order-preparation.json and add static + harness tests in automation/n8n/tests/test_workflows.py.
- **Acceptance Criteria:** Webhook acks <200ms; duplicate delivery ID never sends a second procurement email.
- **Verification Method:** pytest automation/n8n/tests/test_workflows.py.
- **Potential Regressions:** SMTP failure after 202 ack; handled by n8n retry + error logging / integration-failure-digest.

### Q-125: Should order quantities and shared-item weights have strict upper bounds to prevent integer overflow or accidental typos?

- **ID:** `Q-125`
- **Question:** Should order quantities and shared-item weights have strict upper bounds to prevent integer overflow or accidental typos?
- **Current Behavior:** food/models.py:176,199,226 enforces CheckConstraints quantity BETWEEN 1 AND 50 and weight BETWEEN 1 AND 100.
- **Expected Behavior:** Preserve DB-level bounds on quantities and weights and mirror them cleanly in Pydantic schemas and frontend number inputs.
- **Requirement Source:** ADR-0008
- **Related Components:** services/platform-api/app/modules/food/models.py; food/schemas.py
- **Alternatives:** A) Unbounded integers; B) Keep DB + Pydantic bounds.
- **Selected Decision:** Option B: Keep DB + Pydantic bounds.
- **Rationale:** Prevents accidental 999999 pizza orders blowing past 32-bit integer caps or finance budgets.
- **Required Changes:** Verify schema and DB bounds stay synchronized.
- **Acceptance Criteria:** Quantity 0 or 51 returns 422.
- **Verification Method:** test_food.py.
- **Potential Regressions:** None.

### Q-126: How should FoodSession submission behave if an organizer attempts to submit twice concurrently?

- **ID:** `Q-126`
- **Question:** How should FoodSession submission behave if an organizer attempts to submit twice concurrently?
- **Current Behavior:** food/service.py locks FoodSession FOR UPDATE and transitions READY_FOR_SUBMISSION -> SUBMITTED once.
- **Expected Behavior:** Maintain FOR UPDATE transition lock + Idempotency-Key support so concurrent submit clicks emit food.session_submitted exactly once.
- **Requirement Source:** ADR-0005; ADR-0008
- **Related Components:** services/platform-api/app/modules/food/service.py
- **Alternatives:** A) Unprotected status update; B) FOR UPDATE lock + strict state check.
- **Selected Decision:** Option B: Locked single transition.
- **Rationale:** Prevents duplicate vendor order notifications.
- **Required Changes:** Verify double-submit test returns 409 on second call (or idempotent replay with same Idempotency-Key).
- **Acceptance Criteria:** Exactly one food.session_submitted outbox event emitted.
- **Verification Method:** test_food.py.
- **Potential Regressions:** None.

---

## 4.8 Finance & Tax

### Q-127: How should Finance model VAT / sales tax across Ukrainian, EU, and US jurisdictions without floating-point errors?

- **ID:** `Q-127`
- **Question:** How should Finance model VAT / sales tax across Ukrainian, EU, and US jurisdictions without floating-point errors?
- **Current Behavior:** Baseline finance has zero tax columns or tax calculation (D-038); ExpenseRequest and ExpenseRecord store only a single gross amount_minor.
- **Expected Behavior:** Introduce pluggable integer-only TaxAdapters (NONE, UA_VAT_20, EU_VAT, US_SALES_TAX) storing tax_jurisdiction, tax_rate_bps, net_amount_minor, tax_amount_minor with DB CheckConstraint amount_minor == net_amount_minor + tax_amount_minor.
- **Requirement Source:** ADR-0023; C-011; D-038; INV-DAT-07
- **Related Components:** services/platform-api/app/modules/finance/tax.py; finance/models.py; finance/service.py
- **Alternatives:** A) Store floating-point tax percentages and compute on the fly in UI; B) Persist deterministic integer net/tax/gross + rate_bps via TaxAdapter with DB conservation check.
- **Selected Decision:** Option B: Integer TaxAdapter + persisted breakdown + DB check constraint.
- **Rationale:** Guarantees audit-grade accounting totals with zero rounding drift even if tax rates change in future years.
- **Required Changes:** Create finance/tax.py, Alembic migration adding tax columns with backwards-compatible defaults (NONE, 0 bps, net=amount, tax=0), and integrate into request/record creation.
- **Acceptance Criteria:** UA_VAT_20 inclusive 100000 minor -> net 83333 + tax 16667 == 100000; DB rejects any row violating gross == net + tax.
- **Verification Method:** services/platform-api/tests/test_finance_tax.py.
- **Potential Regressions:** Existing tests creating records without tax fields; default to org/NONE tax adapter so all 221 baseline tests stay 100% green.

### Q-128: How should Finance handle vendor partial refunds, credit notes, or receipt corrections AFTER an ExpenseRequest is COMPLETED?

- **ID:** `Q-128`
- **Question:** How should Finance handle vendor partial refunds, credit notes, or receipt corrections AFTER an ExpenseRequest is COMPLETED?
- **Current Behavior:** finance/service.py:911 blocks recording expenses on COMPLETED requests and finance/models.py:285 forbids amount_minor <= 0 (D-039).
- **Expected Behavior:** Keep ExpenseRecord immutable and add append-only finance.expense_adjustments (REFUND, CORRECTION, TAX_ADJUSTMENT) reconciled into budgets and variance reports.
- **Requirement Source:** ADR-0023; C-010; D-039
- **Related Components:** services/platform-api/app/modules/finance/models.py; finance/service.py; finance/router.py
- **Alternatives:** A) Reopen COMPLETED requests and mutate ExpenseRecords (violates ledger immutability); B) Append-only finance.expense_adjustments table.
- **Selected Decision:** Option B: Append-only ExpenseAdjustment ledger.
- **Rationale:** Matches standard double-entry accounting practice: never erase history, always post an auditable corrective entry.
- **Required Changes:** Add ExpenseAdjustment model + migration, POST /api/v1/finance/requests/{id}/adjustments endpoint (forbidding requester self-adjustment), and integrate into budget/variance SQL.
- **Acceptance Criteria:** Recording a -15000 REFUND on a 100000 COMPLETED request yields effective_actual=85000 while original 100000 ExpenseRecord stays untouched.
- **Verification Method:** services/platform-api/tests/test_finance_tax.py::test_post_completion_refund_adjustment.
- **Potential Regressions:** Refunding more than total recorded actual (making effective actual negative); validate effective_actual >= 0 unless explicitly allowed.

### Q-129: What separation-of-duties rules must apply to post-completion ExpenseAdjustments?

- **ID:** `Q-129`
- **Question:** What separation-of-duties rules must apply to post-completion ExpenseAdjustments?
- **Current Behavior:** No adjustment endpoint exists in baseline.
- **Expected Behavior:** Require Perm.FINANCE_APPROVE or Perm.FINANCE_MANAGE_POLICIES AND strictly forbid the original requester from recording an adjustment on their own request (preventing unauthorized self-credit/manipulation).
- **Requirement Source:** ADR-0023; INV-DAT-08
- **Related Components:** services/platform-api/app/modules/finance/service.py
- **Alternatives:** A) Let requester post adjustments; B) Enforce finance role + no-self-adjustment + mandatory reason.
- **Selected Decision:** Option B: Finance approver/policy manager only, excluding requester.
- **Rationale:** Preserves the same financial internal-control bar as approval steps.
- **Required Changes:** Check requester_user_id != ctx.user_id and finance permission in record_adjustment().
- **Acceptance Criteria:** Requester attempting to post adjustment on own COMPLETED request gets 403.
- **Verification Method:** test_finance_tax.py.
- **Potential Regressions:** None.

### Q-130: How should the missing estimated-versus-actual variance report be designed?

- **ID:** `Q-130`
- **Question:** How should the missing estimated-versus-actual variance report be designed?
- **Current Behavior:** docs/release-readiness.md:62,136 identifies missing estimated-vs-actual variance reporting (D-040).
- **Expected Behavior:** Expose GET /api/v1/finance/reports/variance grouped by category or department and strictly partitioned by currency, returning estimated_minor, actual_minor, adjustments_minor, effective_actual_minor, net_minor, tax_minor, variance_minor, and variance_percent.
- **Requirement Source:** ADR-0023; C-012; D-040
- **Related Components:** services/platform-api/app/modules/finance/service.py; finance/router.py; apps/web/src/pages/finance/Finance.tsx
- **Alternatives:** A) Compute variance client-side by paginating all requests (breaks at scale); B) Server-side SQL aggregation endpoint.
- **Selected Decision:** Option B: Server-side SQL aggregation endpoint.
- **Rationale:** Accurate, fast, currency-safe, and directly usable by both Finance Admin UI and external accounting exports.
- **Required Changes:** Implement variance_report() in finance/service.py, expose on router, and display in Finance.tsx.
- **Acceptance Criteria:** Variance report accurately reflects estimated, actual, refund adjustments, tax split, and variance percentage per currency.
- **Verification Method:** test_finance_tax.py::test_variance_report_per_currency.
- **Potential Regressions:** Division by zero when estimated_minor == 0; return variance_percent = None safely.

### Q-131: How should Finance handle an approver or delegate being offboarded while ApprovalSteps are PENDING?

- **ID:** `Q-131`
- **Question:** How should Finance handle an approver or delegate being offboarded while ApprovalSteps are PENDING?
- **Current Behavior:** Baseline has no offboarding listener in Finance; pending steps can become silently orphaned (D-042).
- **Expected Behavior:** On core.member_offboarded: immediately revoke active Delegations where the offboarded user is delegator or delegate, scan PENDING ApprovalSteps, and alert FINANCE_MANAGE_POLICIES / ORG_ADMIN for any step that now has zero active eligible approvers.
- **Requirement Source:** ADR-0022; D-042
- **Related Components:** services/platform-api/app/modules/finance/service.py
- **Alternatives:** A) Auto-approve stuck steps (massive security hole!); B) Revoke delegations + detect unapprovable steps + escalate to finance policy admins.
- **Selected Decision:** Option B: Revoke delegations + escalate stuck steps (never auto-approve).
- **Rationale:** Preserves financial control while preventing silent workflow deadlocks.
- **Required Changes:** Implement finance on_offboard hook revoking delegations and emitting escalation notification for stranded pending steps.
- **Acceptance Criteria:** Offboarding a delegate immediately revokes their delegation; offboarding the last approver alerts finance admin without auto-approving.
- **Verification Method:** test_offboarding.py.
- **Potential Regressions:** None.

### Q-132: Why must OfficeFlow continue forbidding implicit currency conversion in Finance?

- **ID:** `Q-132`
- **Question:** Why must OfficeFlow continue forbidding implicit currency conversion in Finance?
- **Current Behavior:** finance/service.py:913-917 strictly rejects ExpenseRecord currency != ExpenseRequest currency (INV-DAT-06).
- **Expected Behavior:** Maintain strict single-currency matching per request/record/adjustment/budget, avoiding unverified FX estimates that corrupt tax and audit reconciliations.
- **Requirement Source:** ADR-0007; C-012; INV-DAT-06
- **Related Components:** services/platform-api/app/modules/finance/service.py
- **Alternatives:** A) Fetch live FX rates from third-party API (non-deterministic, breaks offline mode); B) Strict per-currency accounting.
- **Selected Decision:** Option B: Strict per-currency accounting.
- **Rationale:** Deterministic, auditable, and works offline without external FX feed dependencies.
- **Required Changes:** Verify ExpenseAdjustment also enforces matching currency (inherits request currency).
- **Acceptance Criteria:** Multi-currency budgets and variance reports remain cleanly partitioned by currency.
- **Verification Method:** test_finance.py + test_finance_tax.py.
- **Potential Regressions:** None.

### Q-133: How should budget utilization reflect pending pipeline versus committed and adjusted actual spend?

- **ID:** `Q-133`
- **Question:** How should budget utilization reflect pending pipeline versus committed and adjusted actual spend?
- **Current Behavior:** finance/service.py:998-1035 budget_usage() sums APPROVED + COMPLETED actuals only, ignoring PENDING_APPROVAL encumbrances and post-completion adjustments (D-044).
- **Expected Behavior:** Extend budget_usage() to return pending_minor, committed_minor, actual_minor, adjustments_minor, and effective_actual_minor so approvers see true remaining headroom before approving.
- **Requirement Source:** ADR-0023; D-044
- **Related Components:** services/platform-api/app/modules/finance/service.py:998-1035
- **Alternatives:** A) Ignore refunds and pending requests in budget calculation; B) Compute pending, committed, actual, adjustments, and effective_actual in one SQL query.
- **Selected Decision:** Option B: Complete budget utilization breakdown.
- **Rationale:** Prevents two approvers from unknowingly blowing a quarterly budget via concurrent pending requests, and credits refunds back to remaining budget.
- **Required Changes:** Update budget_usage() to incorporate ExpenseAdjustment deltas and expose pending_minor.
- **Acceptance Criteria:** Recording a refund adjustment restores budget headroom; pending requests appear in pending_minor.
- **Verification Method:** test_finance_tax.py.
- **Potential Regressions:** Existing test asserting exact budget_usage keys; keep all existing keys backwards compatible and add new fields.

### Q-134: How are Finance Admin screens (Policies, Categories, Delegations) exposed safely in apps/web?

- **ID:** `Q-134`
- **Question:** How are Finance Admin screens (Policies, Categories, Delegations) exposed safely in apps/web?
- **Current Behavior:** docs/release-readiness.md:135 notes Finance policies, categories, and delegations are API-only in baseline (D-043).
- **Expected Behavior:** Add role-gated Admin sections inside apps/web/src/pages/finance/Finance.tsx allowing FINANCE_MANAGE_POLICIES users to create/edit categories, approval policies, delegations, and inspect variance reports.
- **Requirement Source:** ADR-0023; D-043
- **Related Components:** apps/web/src/pages/finance/Finance.tsx; apps/web/src/test/features.test.tsx
- **Alternatives:** A) Keep API-only (unusable for real finance managers); B) Build clean Finance Admin UI tabs.
- **Selected Decision:** Option B: Build Finance Admin UI tabs.
- **Rationale:** Makes the finance module completely operable without curl.
- **Required Changes:** Implement Categories, Policies, Delegations, and Variance Report UI components with EN+UK i18n keys.
- **Acceptance Criteria:** Finance policy manager manages categories/policies/delegations in UI; regular employees do not see admin forms.
- **Verification Method:** Vitest component tests in features.test.tsx.
- **Potential Regressions:** None.

### Q-135: How does overspend_tolerance_percent interact with tax-inclusive expense records?

- **ID:** `Q-135`
- **Question:** How does overspend_tolerance_percent interact with tax-inclusive expense records?
- **Current Behavior:** finance/service.py:918 enforces recorded actuals <= estimated * (1 + overspend_tolerance_percent/100).
- **Expected Behavior:** Apply overspend_tolerance_percent consistently on gross amount_minor (including tax) so VAT cannot be used to silently bypass an approved budget cap.
- **Requirement Source:** ADR-0007; ADR-0023
- **Related Components:** services/platform-api/app/modules/finance/service.py:918
- **Alternatives:** A) Check tolerance on net only (lets 20% VAT push cash outflow over budget unnoticed); B) Check tolerance on gross amount_minor.
- **Selected Decision:** Option B: Enforce tolerance on gross amount_minor.
- **Rationale:** Cash leaving the company bank account is gross amount including VAT.
- **Required Changes:** Verify overspend check uses gross amount_minor and document clearly in Finance UI.
- **Acceptance Criteria:** Recording gross amount exceeding estimated + tolerance returns 422 overspend_exceeded.
- **Verification Method:** test_finance.py + test_finance_tax.py.
- **Potential Regressions:** None.

### Q-136: Can an approver bypass multi-stage approval ordering by approving Step 2 before Step 1?

- **ID:** `Q-136`
- **Question:** Can an approver bypass multi-stage approval ordering by approving Step 2 before Step 1?
- **Current Behavior:** finance/service.py enforces ApprovalStep.status == 'PENDING' (only the current active step is PENDING; later steps are WAITING).
- **Expected Behavior:** Maintain strict sequential step execution under ExpenseRequest FOR UPDATE lock, rejecting out-of-order approvals with 409.
- **Requirement Source:** ADR-0007; INV-DAT-08; E2E E
- **Related Components:** services/platform-api/app/modules/finance/service.py
- **Alternatives:** A) Parallel unordered approvals; B) Strict sequential policy step ordering.
- **Selected Decision:** Option B: Strict sequential ordering.
- **Rationale:** Ensures department manager signs off before CFO/Finance Approver reviews.
- **Required Changes:** Keep out-of-order approval rejection tests in test_finance.py and E2E E.
- **Acceptance Criteria:** Step 2 approver attempting to decide while Step 1 is PENDING receives 409.
- **Verification Method:** test_finance.py + E2E E.
- **Potential Regressions:** None.

### Q-137: What prevents a requester from delegating approval authority to a colleague and having the colleague approve the requester's own request?

- **ID:** `Q-137`
- **Question:** What prevents a requester from delegating approval authority to a colleague and having the colleague approve the requester's own request?
- **Current Behavior:** finance/models.py:253 forbids self-delegation, and finance/service.py checks requester_user_id != ctx.user_id AND delegation validity.
- **Expected Behavior:** Also verify `delegation.delegator_user_id != request.requester_user_id` so a requester cannot launder self-approval through their own delegate!
- **Requirement Source:** ADR-0007; INV-DAT-08
- **Related Components:** services/platform-api/app/modules/finance/service.py
- **Alternatives:** A) Check only ctx.user_id != requester (allows delegator self-approval laundering!); B) Reject when EITHER ctx.user_id == requester OR on_behalf_of_user_id == requester.
- **Selected Decision:** Option B: Forbid approving on behalf of the requester.
- **Rationale:** Closes a classic delegation privilege-escalation loophole in corporate expense systems.
- **Required Changes:** Verify delegation matching in finance/service.py excludes delegations where delegator_user_id == request.requester_user_id.
- **Acceptance Criteria:** Delegate attempting to approve their delegator's own expense request receives 403.
- **Verification Method:** test_finance.py::test_delegate_cannot_approve_delegators_own_request.
- **Potential Regressions:** None.

### Q-138: What happens if an ApprovalPolicy is modified or deactivated while ExpenseRequests are mid-approval?

- **ID:** `Q-138`
- **Question:** What happens if an ApprovalPolicy is modified or deactivated while ExpenseRequests are mid-approval?
- **Current Behavior:** ApprovalStep rows are materialized onto finance.approval_steps at submission time (ADR-0007).
- **Expected Behavior:** Keep snapshotted ApprovalStep rows for in-flight requests so editing a policy only affects newly submitted or revised requests.
- **Requirement Source:** ADR-0007
- **Related Components:** services/platform-api/app/modules/finance/service.py
- **Alternatives:** A) Retroactively rewrite in-flight requests (breaks audit trail); B) Snapshot policy steps on submit.
- **Selected Decision:** Option B: Snapshot steps on submit.
- **Rationale:** Ensures predictable governance and clean historical audit.
- **Required Changes:** Keep policy-edit isolation tests green.
- **Acceptance Criteria:** Deactivating a policy does not break approval of already-PENDING requests.
- **Verification Method:** test_finance.py.
- **Potential Regressions:** None.

### Q-139: What happens if NO active ApprovalPolicy matches a submitted ExpenseRequest?

- **ID:** `Q-139`
- **Question:** What happens if NO active ApprovalPolicy matches a submitted ExpenseRequest?
- **Current Behavior:** finance/service.py rejects submission when no policy matches the amount/category/department scope.
- **Expected Behavior:** Continue failing closed (422 no_matching_policy) rather than auto-approving unmatched requests.
- **Requirement Source:** ADR-0007
- **Related Components:** services/platform-api/app/modules/finance/service.py
- **Alternatives:** A) Auto-approve when no policy matches (dangerous bypass); B) Fail closed with actionable 422 error.
- **Selected Decision:** Option B: Fail closed.
- **Rationale:** Prevents accidental policy gaps from allowing unapproved spend.
- **Required Changes:** Surface clear message in Finance UI guiding admin to configure a matching policy.
- **Acceptance Criteria:** Submitting request with no matching policy returns 422 and stays DRAFT.
- **Verification Method:** test_finance.py.
- **Potential Regressions:** None.

### Q-140: How does a REJECTED ExpenseRequest preserve the prior approval/rejection audit history when revised and resubmitted?

- **ID:** `Q-140`
- **Question:** How does a REJECTED ExpenseRequest preserve the prior approval/rejection audit history when revised and resubmitted?
- **Current Behavior:** finance.approval_steps includes a `round` column (UniqueConstraint request_id, round, position); revise increments round on next submit.
- **Expected Behavior:** Preserve every historical approval round immutably in finance.approval_steps so auditors can see why Round 1 was rejected and who approved Round 2.
- **Requirement Source:** ADR-0007; State Machine #5
- **Related Components:** services/platform-api/app/modules/finance/models.py:225; finance/service.py
- **Alternatives:** A) Delete Round 1 steps on revise (destroys audit history); B) Keep Round 1 steps and create Round 2 steps.
- **Selected Decision:** Option B: Preserve all approval rounds.
- **Rationale:** Required for financial governance transparency.
- **Required Changes:** Verify variance/approval reports aggregate only latest active decision without double-counting rounds.
- **Acceptance Criteria:** Revised and re-approved request retains both Round 1 REJECTED and Round 2 APPROVED step records.
- **Verification Method:** test_finance.py.
- **Potential Regressions:** None.

### Q-141: Can an APPROVED ExpenseRequest be cancelled after a partial ExpenseRecord has already been posted?

- **ID:** `Q-141`
- **Question:** Can an APPROVED ExpenseRequest be cancelled after a partial ExpenseRecord has already been posted?
- **Current Behavior:** finance/service.py:891-895 forbids cancelling an APPROVED request once >=1 ExpenseRecord exists.
- **Expected Behavior:** Preserve this invariant strictly: once money is recorded, the request must be completed (and any refund handled via ExpenseAdjustment), never silently cancelled.
- **Requirement Source:** ADR-0007; ADR-0023; State Machine #5
- **Related Components:** services/platform-api/app/modules/finance/service.py:887-898
- **Alternatives:** A) Allow cancel and orphan recorded expenses; B) Block cancel once expenses exist; use ExpenseAdjustment for refunds.
- **Selected Decision:** Option B: Block cancel after expense capture.
- **Rationale:** Maintains ledger integrity.
- **Required Changes:** Keep existing cancel-after-record rejection test green.
- **Acceptance Criteria:** Cancelling APPROVED request with 1 ExpenseRecord returns 409.
- **Verification Method:** test_finance.py.
- **Potential Regressions:** None.

### Q-142: How should EU_VAT reverse-charge (0% VAT) or custom US_SALES_TAX state rates be supported cleanly?

- **ID:** `Q-142`
- **Question:** How should EU_VAT reverse-charge (0% VAT) or custom US_SALES_TAX state rates be supported cleanly?
- **Current Behavior:** No tax adapters exist in baseline.
- **Expected Behavior:** Allow TaxAdapter to accept explicit tax_rate_bps override where jurisdiction permits (e.g. US_SALES_TAX 0..1500 bps, EU_VAT 0..2700 bps, UA_VAT_20 fixed 2000 bps or 0% exempt) with strict validation.
- **Requirement Source:** ADR-0023
- **Related Components:** services/platform-api/app/modules/finance/tax.py
- **Alternatives:** A) Hardcode only one 20% rate globally; B) Registry of TaxAdapters supporting UA_VAT_20, EU_VAT (configurable bps), US_SALES_TAX (configurable bps), and NONE.
- **Selected Decision:** Option B: Extensible TaxAdapter registry with jurisdiction validation bounds.
- **Rationale:** Covers Ukrainian 20% VAT out of the box while cleanly handling EU VAT variations and US state sales tax.
- **Required Changes:** Implement TaxAdapter registry in finance/tax.py with unit tests for all 4 adapters + inclusive/exclusive modes.
- **Acceptance Criteria:** All 4 adapters compute exact integer net + tax == gross and reject out-of-range rates with 422.
- **Verification Method:** test_finance_tax.py.
- **Potential Regressions:** None.

### Q-143: How does Finance protect sensitive company spend data from regular employees?

- **ID:** `Q-143`
- **Question:** How does Finance protect sensitive company spend data from regular employees?
- **Current Behavior:** Regular employees can only view their own ExpenseRequests; FINANCE_VIEW_REPORTS / DEPARTMENT_MANAGER / FINANCE_APPROVER see scoped org/department requests and reports.
- **Expected Behavior:** Enforce the same strict visibility checks on new ExpenseAdjustment and /finance/reports/variance endpoints (FINANCE_VIEW_REPORTS required for org reports).
- **Requirement Source:** ADR-0004; ADR-0007
- **Related Components:** services/platform-api/app/modules/finance/router.py; finance/service.py
- **Alternatives:** A) Expose variance report to all employees; B) Require FINANCE_VIEW_REPORTS on variance reports and scoped visibility on adjustments.
- **Selected Decision:** Option B: Strict RBAC on variance and adjustments.
- **Rationale:** Prevents leaking executive/company-wide budgets and vendor pricing to unauthorized staff.
- **Required Changes:** Add negative RBAC tests for regular employee calling /finance/reports/variance and POST /adjustments.
- **Acceptance Criteria:** Regular employee gets 403 on variance report and adjustment creation.
- **Verification Method:** test_finance_tax.py.
- **Potential Regressions:** None.

### Q-144: How should Finance interact with the AI Agent when an employee asks to draft an event with a budget?

- **ID:** `Q-144`
- **Question:** How should Finance interact with the AI Agent when an employee asks to draft an event with a budget?
- **Current Behavior:** E2E F verifies AI drafts an ExpenseRequest proposal (with budget amount clarification if omitted) and creates it in DRAFT/PENDING_APPROVAL only after human confirmation; organizer cannot approve it.
- **Expected Behavior:** Ensure AI Agent proposals can optionally include tax_jurisdiction (defaulting to org setting) and NEVER bypass approval steps or self-approval checks.
- **Requirement Source:** ADR-0017; ADR-0023; E2E F
- **Related Components:** services/ai-agent/app/tools/catalog.py; services/platform-api/app/modules/finance/
- **Alternatives:** A) Let AI submit and auto-approve expenses; B) AI creates draft/submitted request via user session; standard RBAC & approval workflow always enforced by platform-api.
- **Selected Decision:** Option B: AI acts strictly through caller's RBAC and approval policy.
- **Rationale:** Guarantees AI can never become a backdoor around financial governance.
- **Required Changes:** Verify real-Ollama E2E/eval scenario creating a finance request respects confirmation and approval boundaries.
- **Acceptance Criteria:** AI-created finance request enters normal approval workflow and rejects organizer self-approval.
- **Verification Method:** ai-agent evals + test_finance.py.
- **Potential Regressions:** None.

---

## 4.9 AI & RAG

### Q-145: Why did baseline AI tests fail to catch the Qwen3 thinking-mode vs JSON-mode conflict?

- **ID:** `Q-145`
- **Question:** Why did baseline AI tests fail to catch the Qwen3 thinking-mode vs JSON-mode conflict?
- **Current Behavior:** All 40 ai-agent tests and 19 evals ran solely with LLM_PROVIDER=fake (DeterministicTestChatModel); providers/llm.py:48-55 passes format='json' to ChatOllama without disabling Qwen3 reasoning.
- **Expected Behavior:** Disable Qwen3 reasoning for structured JSON calls (reasoning=False / think=False), defensively strip <think>...</think> blocks, add 1 JSON repair retry, and verify against live local Ollama qwen3:4b-instruct.
- **Requirement Source:** ADR-0024; C-035; D-045
- **Related Components:** services/ai-agent/app/providers/llm.py; app/config.py
- **Alternatives:** A) Keep fake-only testing; B) Harden Ollama provider for Qwen3 thinking/JSON behavior and run live Ollama evals.
- **Selected Decision:** Option B: Non-thinking JSON config + defensive parser + live Ollama evals.
- **Rationale:** Directly resolves the #1 blocker preventing real local LLM deployment on the host.
- **Required Changes:** Update ChatOllama instantiation and response parser in providers/llm.py; add unit tests for <think> stripping + live Ollama integration/eval run.
- **Acceptance Criteria:** Live qwen3:4b-instruct returns valid schema-conforming JSON across RAG and Agent planner prompts.
- **Verification Method:** pytest test_llm_provider.py + live Ollama eval run.
- **Potential Regressions:** Different langchain-ollama versions naming parameter reasoning=False vs think=False; inspect installed version and pass supported kwarg + defensive strip.

### Q-146: How do we resolve the embedding model & dimension mismatch between baseline config (nomic-embed-text, 768d) and host Ollama (mxbai-embed-large:latest, 1024d)?

- **ID:** `Q-146`
- **Question:** How do we resolve the embedding model & dimension mismatch between baseline config (nomic-embed-text, 768d) and host Ollama (mxbai-embed-large:latest, 1024d)?
- **Current Behavior:** services/ai-agent/app/config.py:31,40-41 defaults to qwen2.5:3b-instruct and nomic-embed-text (dim 768), while local Ollama serves qwen3:4b-instruct and mxbai-embed-large:latest (dim 1024).
- **Expected Behavior:** Align local Ollama profile defaults and Compose env templates to qwen3:4b-instruct + mxbai-embed-large:latest (dim 1024) while keeping all model/dim settings env-configurable.
- **Requirement Source:** ADR-0024; D-046
- **Related Components:** services/ai-agent/app/config.py; .env.example; infrastructure/compose/docker-compose.yml
- **Alternatives:** A) Force users to pull older models; B) Default to qwen3:4b-instruct + mxbai-embed-large:latest (1024d) and keep env-overridable.
- **Selected Decision:** Option B: Update defaults/docs to match verified local models while keeping full configurability.
- **Rationale:** Works out of the box on the target Ollama runtime and validates dimension mismatches explicitly (embeddings.py:67).
- **Required Changes:** Update config defaults/env docs and verify real mxbai-embed-large returns 1024-dim vectors accepted by pgvector.
- **Acceptance Criteria:** Live mxbai-embed-large ingestion and cosine retrieval succeed with 1024-dim vectors.
- **Verification Method:** Live Ollama ingestion + retrieval test.
- **Potential Regressions:** Existing 768d test fixtures in fake mode; fake provider uses settings.embedding_dimension dynamically so all 40 unit tests stay green.

### Q-147: How do we fix the psycopg_pool thread warning emitted on AI evaluation / service shutdown?

- **ID:** `Q-147`
- **Question:** How do we fix the psycopg_pool thread warning emitted on AI evaluation / service shutdown?
- **Current Behavior:** services/ai-agent/app/checkpoints/saver.py:20-32 creates a module-level ConnectionPool that is never closed, triggering shutdown warnings in eval-ai.
- **Expected Behavior:** Add explicit close_pool() in saver.py and call it in FastAPI lifespan teardown (app/main.py) and CLI evaluation finally block (app/evaluations/run.py).
- **Requirement Source:** ADR-0024; C-024; D-048; INV-REL-05
- **Related Components:** services/ai-agent/app/checkpoints/saver.py; app/main.py; app/evaluations/run.py
- **Alternatives:** A) Ignore warning; B) Implement explicit close_pool() wired into FastAPI lifespan and CLI teardown.
- **Selected Decision:** Option B: Explicit clean pool teardown.
- **Rationale:** Prevents idle PostgreSQL connection leaks across worker/container restarts and removes shutdown noise.
- **Required Changes:** Add close_pool() resetting cache and closing pool cleanly; invoke in lifespan and evaluations/run.py.
- **Acceptance Criteria:** Running eval-ai and FastAPI shutdown exits with zero psycopg_pool warnings.
- **Verification Method:** pytest test_saver.py + eval-ai stderr check.
- **Potential Regressions:** Calling get_pool() again in subsequent tests after close_pool(); ensure cache is cleared cleanly on close.

### Q-148: Is min_vector_similarity = 0.35 accurate for real mxbai-embed-large embeddings across English and Ukrainian queries?

- **ID:** `Q-148`
- **Question:** Is min_vector_similarity = 0.35 accurate for real mxbai-embed-large embeddings across English and Ukrainian queries?
- **Current Behavior:** config.py:54 sets min_vector_similarity = 0.35 tuned solely on HashingTestEmbeddings (lexical hash).
- **Expected Behavior:** Empirically measure cosine similarity distributions on real mxbai-embed-large vectors (relevant EN, relevant UK, irrelevant/out-of-scope queries) and calibrate min_vector_similarity accordingly.
- **Requirement Source:** ADR-0024; C-020; D-051
- **Related Components:** services/ai-agent/app/config.py:54; app/retrieval/search.py:165-167; app/evaluations/
- **Alternatives:** A) Guess threshold blindly; B) Measure real cosine scores across the 19+ eval cases and calibrate threshold with headroom.
- **Selected Decision:** Option B: Empirical calibration on live mxbai-embed-large.
- **Rationale:** Real dense embeddings typically score 0.50-0.85 for relevant text and 0.25-0.45 for unrelated text; an uncalibrated 0.35 risks false positives (hallucinations) or missed paraphrases.
- **Required Changes:** Run real Ollama evals, inspect hit similarity logs, calibrate min_vector_similarity, and record observed scores.
- **Acceptance Criteria:** Relevant EN/UK queries retrieve ground-truth chunks; out-of-scope/unauthorized queries reliably abstain.
- **Verification Method:** Real Ollama run of python -m app.evaluations.run.
- **Potential Regressions:** Over-tightening threshold hurting Ukrainian cross-lingual recall; test both English and Ukrainian policy queries explicitly.

### Q-149: How does RAG guarantee unauthorized documents can NEVER leak into the LLM prompt?

- **ID:** `Q-149`
- **Question:** How does RAG guarantee unauthorized documents can NEVER leak into the LLM prompt?
- **Current Behavior:** retrieval/search.py:90-133 visible_documents() injects SQL WHERE filters for organization_id and visibility (ORGANIZATION / ROLES / DEPARTMENTS) BEFORE vector distance and FTS ranking.
- **Expected Behavior:** Keep strict SQL pre-filter ACLs (never post-filtering after top-k), enforce Document.status == 'ACTIVE', and verify zero leakage in real-Ollama evals.
- **Requirement Source:** ADR-0017; C-019; INV-SEC-05
- **Related Components:** services/ai-agent/app/retrieval/search.py:90-133
- **Alternatives:** A) Fetch top-k globally and filter in Python; B) Mandatory SQL WHERE pre-filter before top-k.
- **Selected Decision:** Option B: Mandatory SQL pre-filter.
- **Rationale:** Guarantees both zero information leakage and full top-k recall for authorized documents.
- **Required Changes:** Verify ACL pre-filter also excludes newly introduced ARCHIVED documents.
- **Acceptance Criteria:** Employee without HR role asking directly about HR-only document receives abstention and zero leaked facts.
- **Verification Method:** test_knowledge.py + real Ollama eval ACL cases + E2E H.
- **Potential Regressions:** None.

### Q-150: How should Knowledge Document deletion balance compliance cleanup with historical AI citation integrity?

- **ID:** `Q-150`
- **Question:** How should Knowledge Document deletion balance compliance cleanup with historical AI citation integrity?
- **Current Behavior:** api/knowledge.py:248 executes hard DELETE cascade wiping Document, DocumentVersion, and Chunks immediately (D-049).
- **Expected Behavior:** Change default DELETE /ai/v1/knowledge/documents/{id} to soft-archive (status='ARCHIVED', immediately excluded from search while keeping document title/metadata for past citations), plus explicit ?purge=true for audited compliance erasure.
- **Requirement Source:** ADR-0024; C-021; D-049; State Machine #10
- **Related Components:** services/ai-agent/app/api/knowledge.py:248; app/models.py:41
- **Alternatives:** A) Hard delete only (breaks historical citations); B) Soft-archive default + explicit ?purge=true.
- **Selected Decision:** Option B: Soft-archive default + audited purge.
- **Rationale:** Lets admins retire obsolete policies cleanly without turning historical conversation citations into broken dead references.
- **Required Changes:** Add 'ARCHIVED' to DOC_STATUSES (migration), update DELETE endpoint to soft-archive unless purge=true, and ensure retrieval filters status=='ACTIVE'.
- **Acceptance Criteria:** Archived document disappears immediately from RAG search while historical citation metadata resolves; ?purge=true deletes chunks completely.
- **Verification Method:** services/ai-agent/tests/test_knowledge.py::test_soft_archive_and_explicit_purge.
- **Potential Regressions:** Existing test expecting hard 404 after DELETE; update test or verify default vs ?purge=true semantics clearly.

### Q-151: How does the AI assistant defend against indirect prompt injection embedded inside uploaded PDF/DOCX policies?

- **ID:** `Q-151`
- **Question:** How does the AI assistant defend against indirect prompt injection embedded inside uploaded PDF/DOCX policies?
- **Current Behavior:** rag.py injects chunk text into the prompt without strict structural delimiter fencing, and dataset.py has limited prompt-injection test cases (D-052).
- **Expected Behavior:** Wrap every retrieved chunk in explicit <document_chunk id=...> XML delimiters, instruct the model to treat enclosed text purely as untrusted reference data, enforce strict citation/tool allowlists, and add injection cases to evaluations/dataset.py.
- **Requirement Source:** ADR-0024; C-023; D-052
- **Related Components:** services/ai-agent/app/rag.py; app/evaluations/dataset.py
- **Alternatives:** A) Rely only on system prompt sentence; B) XML delimiter fencing + allowlist + confirmation + automated prompt-injection eval cases.
- **Selected Decision:** Option B: Defense-in-depth fencing + structural controls + eval cases.
- **Rationale:** Even if a 4B model is tricked by an injected document instruction, structural allowlists and human confirmation prevent any unauthorized platform mutation.
- **Required Changes:** Add delimiter fencing in rag.py and at least 2 prompt-injection cases in evaluations/dataset.py verified on real qwen3:4b-instruct.
- **Acceptance Criteria:** Injected instruction inside a DOCX cannot force unauthorized tool execution or fabricated citations.
- **Verification Method:** Real Ollama eval run including injection cases.
- **Potential Regressions:** None.

### Q-152: How are fabricated or hallucinated citations caught before reaching the user?

- **ID:** `Q-152`
- **Question:** How are fabricated or hallucinated citations caught before reaching the user?
- **Current Behavior:** rag.py validates that every cited chunk ID returned by the model belongs strictly to the set of Hit chunks supplied in that turn.
- **Expected Behavior:** Keep strict post-generation citation verification and strip/reject any hallucinated citation ID, falling back to abstention if zero valid grounded citations remain when citations are required.
- **Requirement Source:** ADR-0017; INV-SEC-06
- **Related Components:** services/ai-agent/app/rag.py
- **Alternatives:** A) Trust model-generated citation strings blindly; B) Strict server-side chunk-ID allowlist validation.
- **Selected Decision:** Option B: Strict server-side citation verification.
- **Rationale:** Prevents a 4B model from inventing plausible-sounding policy titles or section numbers.
- **Required Changes:** Verify citation validator holds on real qwen3:4b-instruct responses.
- **Acceptance Criteria:** 100% of returned citations map to real authorized chunks provided to the LLM.
- **Verification Method:** test_rag.py + real Ollama evals.
- **Potential Regressions:** Model formatting citation index as string vs int; normalize safely in parser.

### Q-153: How does the AI service behave when Ollama is stopped, unreachable, or times out?

- **ID:** `Q-153`
- **Question:** How does the AI service behave when Ollama is stopped, unreachable, or times out?
- **Current Behavior:** providers/llm.py raises LLMTimeout / LLMError / LLMBusy; E2E J verifies platform-api stays 100% healthy and UI shows clear 'model unreachable, nothing changed' message.
- **Expected Behavior:** Preserve full fault isolation: Ollama failure returns structured 503/504 error code, marks AiRun FAILED with error_code, mutates ZERO platform records, and leaves platform-api unaffected.
- **Requirement Source:** ADR-0017; INV-REL-03; E2E J
- **Related Components:** services/ai-agent/app/providers/llm.py; app/agents/service.py; apps/web/src/pages/ai/Assistant.tsx
- **Alternatives:** A) Crash ai-agent or block platform-api; B) Clean structured error codes and isolated degradation.
- **Selected Decision:** Option B: Clean isolated degradation.
- **Rationale:** Workplace operations (room bookings, food, finance approvals) must never depend on GPU/LLM uptime.
- **Required Changes:** Keep E2E J and unit timeout/unreachable tests green under new Ollama hardening.
- **Acceptance Criteria:** Killing Ollama leaves platform-api 200 OK and returns structured llm_timeout/llm_error to Assistant UI.
- **Verification Method:** test_agent.py + E2E J.
- **Potential Regressions:** None.

### Q-154: How does the AI service protect a 4-8 GB GPU host from OOM under concurrent user load?

- **ID:** `Q-154`
- **Question:** How does the AI service protect a 4-8 GB GPU host from OOM under concurrent user load?
- **Current Behavior:** providers/llm.py:33-36 enforces a process-wide BoundedSemaphore(llm_max_concurrent_requests=1).
- **Expected Behavior:** Keep BoundedSemaphore with bounded wait timeout returning 503 llm_busy cleanly rather than queuing unboundedly or crashing Ollama VRAM.
- **Requirement Source:** ADR-0017; C-022
- **Related Components:** services/ai-agent/app/providers/llm.py:33-36; app/config.py:34
- **Alternatives:** A) Unbounded parallel Ollama calls (OOM crash); B) Process-wide BoundedSemaphore + friendly UI busy message.
- **Selected Decision:** Option B: BoundedSemaphore + clear UI busy state.
- **Rationale:** Ensures predictable latency and zero GPU crashes on modest self-hosted hardware.
- **Required Changes:** Verify semaphore releases reliably in finally block even on timeout or malformed JSON.
- **Acceptance Criteria:** Concurrent excess LLM calls receive clean llm_busy without leaking semaphore permits.
- **Verification Method:** test_llm_provider.py.
- **Potential Regressions:** Multi-worker uvicorn (--workers 4) multiplying per-process semaphores; document --workers 1 for ai-agent on 4 GB GPU.

### Q-155: How are uploaded Knowledge Documents protected against zip-bombs, giant PDFs, or unsupported binary files?

- **ID:** `Q-155`
- **Question:** How are uploaded Knowledge Documents protected against zip-bombs, giant PDFs, or unsupported binary files?
- **Current Behavior:** config.py:44-46 enforces max_upload_bytes=2MB, max_pdf_pages=200, max_extracted_chars=400k; ingestion/extract.py validates MIME/magic bytes.
- **Expected Behavior:** Keep strict size, page, and extracted-character caps plus magic-byte validation so malicious uploads cannot OOM ai-agent or flood pgvector.
- **Requirement Source:** ADR-0017
- **Related Components:** services/ai-agent/app/ingestion/extract.py; app/config.py:44-46
- **Alternatives:** A) Unbounded uploads; B) Strict byte/page/char limits + MIME verification.
- **Selected Decision:** Option B: Strict multi-layer upload limits.
- **Rationale:** Prevents accidental 200MB scanned PDF uploads from freezing ingestion.
- **Required Changes:** Verify oversized/corrupt files mark DocumentVersion FAILED cleanly without crashing worker.
- **Acceptance Criteria:** Oversized or corrupt PDF returns 422 / FAILED status cleanly.
- **Verification Method:** services/ai-agent/tests/test_knowledge.py.
- **Potential Regressions:** None.

### Q-156: How does the hybrid RAG chunking strategy preserve document structure (headings/sections)?

- **ID:** `Q-156`
- **Question:** How does the hybrid RAG chunking strategy preserve document structure (headings/sections)?
- **Current Behavior:** ingestion/chunking.py splits Markdown/DOCX/PDF text into heading-aware chunks (1200 chars, 150 overlap) storing section metadata and chunking_version='md-paragraph-v1'.
- **Expected Behavior:** Preserve heading-aware chunking with explicit chunking_version tracking so future chunker upgrades can automatically detect and reindex stale documents.
- **Requirement Source:** ADR-0017
- **Related Components:** services/ai-agent/app/ingestion/chunking.py; app/models.py:117
- **Alternatives:** A) Naive fixed-character splitting breaking tables/headings; B) Heading-aware paragraph chunking with version metadata.
- **Selected Decision:** Option B: Heading-aware chunking + version tag.
- **Rationale:** Improves citation clarity (section titles shown to users) and retrieval relevance.
- **Required Changes:** Verify chunking preserves Ukrainian Unicode characters cleanly without mid-codepoint splits.
- **Acceptance Criteria:** Ukrainian Markdown/DOCX policies chunk cleanly with intact headings.
- **Verification Method:** test_knowledge.py.
- **Potential Regressions:** None.

### Q-157: Does approved policy outranking (Document.kind == 'POLICY' and approved == True) work cleanly in RRF fusion?

- **ID:** `Q-157`
- **Question:** Does approved policy outranking (Document.kind == 'POLICY' and approved == True) work cleanly in RRF fusion?
- **Current Behavior:** retrieval/search.py:168 adds a deterministic tie-break bonus (+0.002) for approved POLICY documents over informal GUIDEs/FAQs.
- **Expected Behavior:** Keep approved-policy preference so official signed policies win when an older informal FAQ disagrees.
- **Requirement Source:** ADR-0017
- **Related Components:** services/ai-agent/app/retrieval/search.py:168
- **Alternatives:** A) Treat informal FAQ equal to approved Policy; B) Keep approved POLICY ranking bonus.
- **Selected Decision:** Option B: Keep approved POLICY bonus.
- **Rationale:** Directly reflects corporate governance hierarchy.
- **Required Changes:** Verify approved policy outranking holds under real mxbai-embed-large scores in evals.
- **Acceptance Criteria:** Conflicting FAQ vs approved Policy ranks approved Policy first.
- **Verification Method:** evaluations/run.py.
- **Potential Regressions:** Bonus too large overriding an irrelevant policy; +0.002 is strictly smaller than one RRF rank step, acting only as a close-score preference.

### Q-158: Should pgvector HNSW/IVFFlat ANN indexing be added now or triggered by corpus size?

- **ID:** `Q-158`
- **Question:** Should pgvector HNSW/IVFFlat ANN indexing be added now or triggered by corpus size?
- **Current Behavior:** knowledge.chunks.embedding is untyped Vector() without an ANN index (D-054) to allow mixed dimensions during model transitions.
- **Expected Behavior:** Keep exact cosine scan for ~100-employee corpus (<10k chunks, <20ms exact recall) and document the exact partial expression HNSW DDL `CREATE INDEX ... USING hnsw ((embedding::vector(1024)) vector_cosine_ops) WHERE embedding_dimension = 1024` for >10k chunks.
- **Requirement Source:** ADR-0024; D-054
- **Related Components:** services/ai-agent/app/models.py:150; docs/database.md
- **Alternatives:** A) Lock column to fixed Vector(768) (breaks 1024d mxbai-embed-large migration!); B) Keep untyped Vector() + document partial expression HNSW index for >10k chunks.
- **Selected Decision:** Option B: Untyped Vector() + documented expression HNSW path.
- **Rationale:** Avoids breaking model upgrades while maintaining 100% exact recall at target corpus scale.
- **Required Changes:** Document expression HNSW index DDL and benchmark query latency on real 1024d vectors.
- **Acceptance Criteria:** 1024d retrieval runs <50ms on test corpus with 100% exact recall.
- **Verification Method:** Live Ollama retrieval benchmark.
- **Potential Regressions:** None.

### Q-159: How does the AI Agent prevent cross-user or cross-org confirmation hijacking of a PENDING Action?

- **ID:** `Q-159`
- **Question:** How does the AI Agent prevent cross-user or cross-org confirmation hijacking of a PENDING Action?
- **Current Behavior:** ai.actions stores organization_id, user_id, proposal_hash, and expires_at (30m); agents/service.py checks caller user_id == action.user_id, org_id match, proposal_hash match, and unexpired timestamp.
- **Expected Behavior:** Maintain all four server-side checks under Action FOR UPDATE lock so User B can never confirm User A's proposal, nor can User A confirm a modified or expired proposal.
- **Requirement Source:** ADR-0017; INV-SEC-07; State Machine #9
- **Related Components:** services/ai-agent/app/agents/service.py; app/models.py:216-239
- **Alternatives:** A) Allow any org member to confirm an action ID; B) Strictly bind confirmation to (org_id, user_id, proposal_hash, expires_at).
- **Selected Decision:** Option B: 4-factor confirmation binding.
- **Rationale:** Guarantees the exact user whose permissions will execute the tools reviewed the exact proposal parameters.
- **Required Changes:** Keep negative cross-user, wrong-hash, and expired-action confirmation tests green.
- **Acceptance Criteria:** Wrong user / wrong hash / expired action all fail cleanly with 403/404/409.
- **Verification Method:** services/ai-agent/tests/test_agent.py.
- **Potential Regressions:** None.

### Q-160: How does the AI Agent handle ambiguous user prompts (e.g. 'plan a team workshop with budget' without specifying amount or date)?

- **ID:** `Q-160`
- **Question:** How does the AI Agent handle ambiguous user prompts (e.g. 'plan a team workshop with budget' without specifying amount or date)?
- **Current Behavior:** docs/implementation-status.md:18 fixed a bug where missing budget was silently dropped; LangGraph transitions Run to NEEDS_INPUT asking clarifying questions.
- **Expected Behavior:** Verify real qwen3:4b-instruct reliably enters NEEDS_INPUT when mandatory parameters (date, time, budget amount, room) are missing rather than hallucinating fake numbers.
- **Requirement Source:** ADR-0017; E2E F; State Machine #8
- **Related Components:** services/ai-agent/app/agents/intent.py; app/agents/proposal.py; app/graphs/planner.py
- **Alternatives:** A) Invent default dates/budgets silently; B) Ask concise clarifying questions via NEEDS_INPUT.
- **Selected Decision:** Option B: Explicit NEEDS_INPUT clarification loop.
- **Rationale:** Prevents creating nonsense events or $0 expense requests.
- **Required Changes:** Test clarifying-question scenarios against live qwen3:4b-instruct in evaluations/run.py.
- **Acceptance Criteria:** Underspecified planning request transitions to NEEDS_INPUT and resumes cleanly on user follow-up.
- **Verification Method:** Real Ollama eval run.
- **Potential Regressions:** Small 4B model looping in NEEDS_INPUT >3 turns; enforce max clarification depth / helpful fallback.

### Q-161: How are LangGraph conversation checkpoints isolated per organization and user?

- **ID:** `Q-161`
- **Question:** How are LangGraph conversation checkpoints isolated per organization and user?
- **Current Behavior:** LangGraph threads are keyed by conversation_id owned by (organization_id, user_id) in ai.conversations, verified on every resume/confirm endpoint.
- **Expected Behavior:** Never accept a raw thread_id without verifying the caller owns the parent ai.conversations row in the current organization.
- **Requirement Source:** ADR-0017; INV-DAT-01
- **Related Components:** services/ai-agent/app/agents/service.py; app/api/ai.py
- **Alternatives:** A) Trust client-supplied thread_id directly; B) Verify Conversation(id, org_id, user_id) ownership before touching checkpointer.
- **Selected Decision:** Option B: Strict Conversation ownership gate.
- **Rationale:** Prevents cross-tenant or cross-user checkpoint hijacking.
- **Required Changes:** Keep cross-user conversation access tests returning 404.
- **Acceptance Criteria:** User B attempting to resume or read User A's conversation receives 404.
- **Verification Method:** services/ai-agent/tests/test_agent.py.
- **Potential Regressions:** None.

### Q-162: How does ai-agent ensure LangGraph checkpoint serialization cannot execute arbitrary code (pickle RCE)?

- **ID:** `Q-162`
- **Question:** How does ai-agent ensure LangGraph checkpoint serialization cannot execute arbitrary code (pickle RCE)?
- **Current Behavior:** checkpoints/saver.py:32 explicitly instantiates JsonPlusSerializer(pickle_fallback=False).
- **Expected Behavior:** Keep pickle_fallback=False permanently so untrusted or corrupted DB checkpoint blobs can never trigger Python pickle deserialization RCE.
- **Requirement Source:** ADR-0017
- **Related Components:** services/ai-agent/app/checkpoints/saver.py:32
- **Alternatives:** A) Allow pickle_fallback=True; B) Strictly enforce pickle_fallback=False.
- **Selected Decision:** Option B: Keep pickle_fallback=False.
- **Rationale:** Eliminates an entire class of critical Python deserialization vulnerabilities.
- **Required Changes:** Preserve JsonPlusSerializer(pickle_fallback=False) when adding close_pool() lifecycle teardown.
- **Acceptance Criteria:** Code inspection & unit test confirm pickle_fallback is False.
- **Verification Method:** test_saver.py.
- **Potential Regressions:** Non-JSON-serializable objects (like raw SQLAlchemy models) placed into graph state; keep graph state strictly plain dicts/Pydantic JSON types.

### Q-163: Can an employee trigger a DoS by submitting a 1 MB chat message to the AI service?

- **ID:** `Q-163`
- **Question:** Can an employee trigger a DoS by submitting a 1 MB chat message to the AI service?
- **Current Behavior:** config.py:57 caps max_message_chars = 4000.
- **Expected Behavior:** Enforce max_message_chars strictly in Pydantic request schemas so oversized prompts return 422 immediately before touching Ollama or PostgreSQL.
- **Requirement Source:** ADR-0017
- **Related Components:** services/ai-agent/app/config.py:57; app/api/ai.py
- **Alternatives:** A) Unbounded message length; B) Strict 4000-char cap.
- **Selected Decision:** Option B: Strict 4000-char cap.
- **Rationale:** Protects local 4B model context window and GPU latency from prompt-flooding.
- **Required Changes:** Verify >4000 char message returns 422.
- **Acceptance Criteria:** 4001-char prompt rejected with 422.
- **Verification Method:** test_agent.py.
- **Potential Regressions:** None.

### Q-164: How should AI evaluation metrics distinguish fake-LLM CI regression checks from real-Ollama quality benchmarks?

- **ID:** `Q-164`
- **Question:** How should AI evaluation metrics distinguish fake-LLM CI regression checks from real-Ollama quality benchmarks?
- **Current Behavior:** Baseline eval-ai runs only with LLM_PROVIDER=fake and outputs pass_rate=1.0 without recording provider/model/latency metadata clearly for release gates.
- **Expected Behavior:** Record provider, model, embedding_model, pass_rate, per-case outcomes, and p50/p95 latency in evaluation output; keep fast fake-LLM evals in standard CI and require verified real-Ollama eval report for production sign-off.
- **Requirement Source:** ADR-0024; D-047
- **Related Components:** services/ai-agent/app/evaluations/run.py
- **Alternatives:** A) Drop fake evals (breaks headless GitHub runners without GPU); B) Keep fast deterministic fake evals in CI + run and archive real Ollama eval report on GPU host.
- **Selected Decision:** Option B: Dual-tier evaluation (deterministic CI + real Ollama release gate).
- **Rationale:** Gives instant PR feedback on headless CI while proving genuine LLM/embedding quality on real hardware.
- **Required Changes:** Enhance eval output summary with provider, model, embedding_model, and latency stats; run against live local Ollama.
- **Acceptance Criteria:** Real Ollama eval run completes with documented pass rate, latency, and zero pool warnings.
- **Verification Method:** LLM_PROVIDER=ollama EMBEDDING_PROVIDER=ollama python -m app.evaluations.run.
- **Potential Regressions:** Minor phrasing variance on non-deterministic local models even at temperature=0; keep assertions semantic/structural rather than brittle exact-string matches.

### Q-165: How should ai-agent expose custom platform module tools (like inventory) safely?

- **ID:** `Q-165`
- **Question:** How should ai-agent expose custom platform module tools (like inventory) safely?
- **Current Behavior:** tools/catalog.py statically declares tools for events, booking, food, finance only.
- **Expected Behavior:** Support discovering read-only manifest tool descriptors from platform-api /api/v1/modules/manifest, validating each path against strict `/api/v1/<module>/` patterns and forwarding caller session cookies.
- **Requirement Source:** ADR-0021; D-050
- **Related Components:** services/ai-agent/app/tools/catalog.py; services/platform-api/app/core/api_platform.py
- **Alternatives:** A) Hardcode every new module inside ai-agent; B) Manifest-assisted validated read tool discovery.
- **Selected Decision:** Option B: Validated manifest tool binding.
- **Rationale:** Lets newly registered platform modules participate in AI workflows without coupling ai-agent code to every custom module.
- **Required Changes:** Add manifest tool descriptor support with strict GET-only allowlist validation and test with inventory module.
- **Acceptance Criteria:** Inventory read tool is discovered and executes strictly with caller permissions.
- **Verification Method:** services/ai-agent/tests/test_tools.py.
- **Potential Regressions:** Platform-api unreachable when refreshing manifest; fall back cleanly to built-in core tools.

### Q-166: How are AI observability metrics (LLM calls, latency, tool calls, abstentions) monitored for silent quality degradation?

- **ID:** `Q-166`
- **Question:** How are AI observability metrics (LLM calls, latency, tool calls, abstentions) monitored for silent quality degradation?
- **Current Behavior:** ai-agent/app/observability.py exposes LLM_CALLS, LLM_LATENCY, TOOL_CALLS to Prometheus and Grafana ai-service.json dashboard.
- **Expected Behavior:** Add Prometheus alert rules for high LLM error/timeout rates and sustained p95 inference latency spikes so admins spot GPU throttling or Ollama crashes immediately.
- **Requirement Source:** ADR-0019; D-067
- **Related Components:** services/ai-agent/app/observability.py; infrastructure/monitoring/prometheus/alerts.yml
- **Alternatives:** A) Dashboards only with no alerts; B) Add actionable Prometheus alerts for Ollama errors/timeouts.
- **Selected Decision:** Option B: Prometheus alerts for AI errors and latency.
- **Rationale:** Surfaces degraded local LLM hardware before employees complain.
- **Required Changes:** Add AI error-rate and latency alert rules to alerts.yml and validate with promtool.
- **Acceptance Criteria:** promtool check rules passes with new AI alerts loaded.
- **Verification Method:** promtool check rules infrastructure/monitoring/prometheus/alerts.yml.
- **Potential Regressions:** Noisy alerts during low-traffic nights; guard rate ratios with minimum sample count.

---

## 4.10 Automation & Integrations

### Q-167: Why do n8n's event-announcement and vendor-order-preparation workflows risk duplicate side effects under the 5s platform webhook timeout?

- **ID:** `Q-167`
- **Question:** Why do n8n's event-announcement and vendor-order-preparation workflows risk duplicate side effects under the 5s platform webhook timeout?
- **Current Behavior:** platform-api config.py:46 sets webhook_timeout_seconds=5.0, while both n8n workflows place respondToWebhook AFTER two multi-retry HTTP/SMTP nodes totaling up to 68 seconds (3x10s + 2x2-5s per node).
- **Expected Behavior:** Move Respond 202 Accepted immediately after HMAC signature verification + timestamp check + delivery-ID deduplication so n8n acks in <200ms before running downstream retries asynchronously.
- **Requirement Source:** ADR-0025; C-034; D-055
- **Related Components:** automation/n8n/workflows/event-announcement.json; vendor-order-preparation.json; platform-api/app/core/config.py
- **Alternatives:** A) Raise platform webhook timeout to 70s (starves workers and violates config le=30); B) Immediate 202 Accepted ack after HMAC/dedup in n8n.
- **Selected Decision:** Option B: Immediate 202 Accepted ack + delivery-ID dedup.
- **Rationale:** Eliminates duplicate Slack/chat announcements and duplicate catering procurement emails under transient downstream slowness.
- **Required Changes:** Rewire both webhook workflows so respondToWebhook executes right after HMAC & dedup, and add pytest regression guard in automation/n8n/tests/test_workflows.py.
- **Acceptance Criteria:** No webhook workflow has blocking multi-retry HTTP/SMTP nodes ahead of respondToWebhook; pytest n8n suite passes.
- **Verification Method:** pytest automation/n8n/tests/test_workflows.py.
- **Potential Regressions:** Downstream failure after 202 ack; handled by n8n node retries and surfaced via n8n error tracking + integration-failure-digest.

### Q-168: How do n8n webhook workflows prevent duplicate execution if OfficeFlow legitimately retries due to a network drop after n8n received the request?

- **ID:** `Q-168`
- **Question:** How do n8n webhook workflows prevent duplicate execution if OfficeFlow legitimately retries due to a network drop after n8n received the request?
- **Current Behavior:** Baseline n8n workflows do not inspect or deduplicate X-OfficeFlow-Delivery-Id (D-057).
- **Expected Behavior:** Check and record X-OfficeFlow-Delivery-Id (with bounded window in workflow static data) before posting announcements or sending vendor emails.
- **Requirement Source:** ADR-0025; D-057
- **Related Components:** automation/n8n/workflows/event-announcement.json; vendor-order-preparation.json
- **Alternatives:** A) Hope network drops never happen after ack; B) Bounded delivery-ID deduplication inside n8n verification node.
- **Selected Decision:** Option B: Delivery-ID deduplication.
- **Rationale:** Achieves true end-to-end idempotency across at-least-once webhook delivery.
- **Required Changes:** Add delivery-ID dedup check inside n8n HMAC verification code node and cover in JS harness tests.
- **Acceptance Criteria:** Replaying identical signed payload with same X-OfficeFlow-Delivery-Id triggers zero downstream chat/email calls.
- **Verification Method:** pytest automation/n8n/tests/test_workflows.py.
- **Potential Regressions:** Unbounded static data growth in n8n; cap stored delivery IDs (e.g. last 500 or 24h TTL).

### Q-169: How does outbound webhook dispatch avoid holding PostgreSQL row locks across slow HTTP calls?

- **ID:** `Q-169`
- **Question:** How does outbound webhook dispatch avoid holding PostgreSQL row locks across slow HTTP calls?
- **Current Behavior:** core/webhooks.py:352-390 explicitly holds FOR UPDATE lock open during the entire httpx POST.
- **Expected Behavior:** Claim due webhook rows in a short transaction setting locked_until lease, commit, send HTTP outside DB transaction, then persist DELIVERED/retry/DEAD in a second short transaction.
- **Requirement Source:** ADR-0025; C-025; D-056; INV-REL-04
- **Related Components:** services/platform-api/app/core/webhooks.py
- **Alternatives:** A) Keep lock across HTTP; B) Lease-based two-phase claim/update.
- **Selected Decision:** Option B: Lease-based claiming outside HTTP.
- **Rationale:** Prevents slow third-party receivers from exhausting PostgreSQL connection pools.
- **Required Changes:** Add locked_until column (migration) and refactor dispatch loop in core/webhooks.py.
- **Acceptance Criteria:** HTTP transport executes with zero active PostgreSQL transaction/row lock; parallel workers do not double-send within lease.
- **Verification Method:** test_webhooks.py::test_webhook_http_runs_outside_db_lock.
- **Potential Regressions:** Clock skew across worker hosts; compute lease strictly using PostgreSQL NOW() / UTC database time.

### Q-170: How do we close the DNS rebinding TOCTOU gap in outbound webhook SSRF protection?

- **ID:** `Q-170`
- **Question:** How do we close the DNS rebinding TOCTOU gap in outbound webhook SSRF protection?
- **Current Behavior:** core/webhooks.py:202-240 resolves DNS in check_url() prior to httpx opening a separate TCP connection (D-058).
- **Expected Behavior:** Resolve and validate IP once, then pin the validated IP or verify peer IP on connect while keeping follow_redirects=False.
- **Requirement Source:** ADR-0010; D-058
- **Related Components:** services/platform-api/app/core/webhooks.py
- **Alternatives:** A) Leave TOCTOU gap; B) Validate resolved IP and enforce pinned/post-connect check.
- **Selected Decision:** Option B: Close DNS rebinding gap while keeping existing allowlist for trusted internal targets (e.g. n8n).
- **Rationale:** Prevents an attacker-controlled DNS server from returning a public IP on check_url() and 169.254.169.254 on connect.
- **Required Changes:** Harden webhook transport in core/webhooks.py and add unit test covering private/link-local rejection.
- **Acceptance Criteria:** Private, loopback, and cloud metadata IPs (169.254.169.254) are blocked reliably.
- **Verification Method:** test_webhooks.py SSRF tests.
- **Potential Regressions:** HTTPS SNI mismatch if connecting directly to IP without setting sni_hostname; pass sni_hostname extension properly in TLS transport.

### Q-171: How does webhook secret rotation avoid dropping legitimate in-flight webhooks during a receiver secret rollover?

- **ID:** `Q-171`
- **Question:** How does webhook secret rotation avoid dropping legitimate in-flight webhooks during a receiver secret rollover?
- **Current Behavior:** core/webhooks.py:58,77-79 keeps previous_secret encrypted for PREVIOUS_SECRET_GRACE = 24 hours and signs with both secrets during grace.
- **Expected Behavior:** Preserve the 24-hour dual-signature grace window and ensure secrets.reencrypt covers both secret and previous_secret columns.
- **Requirement Source:** ADR-0010; ADR-0012
- **Related Components:** services/platform-api/app/core/webhooks.py; core/jobs.py
- **Alternatives:** A) Immediate single-secret swap (breaks in-flight receivers); B) Keep 24h dual-signature grace window.
- **Selected Decision:** Option B: Keep 24h dual-signature grace window.
- **Rationale:** Enables zero-downtime secret rotation for n8n and custom enterprise receivers.
- **Required Changes:** Verify n8n HMAC verification node handles multi-signature header during rotation.
- **Acceptance Criteria:** Receiver accepting old or new secret verifies cleanly during 24h grace window.
- **Verification Method:** test_webhooks.py + automation/n8n/tests/test_workflows.py.
- **Potential Regressions:** None.

### Q-172: How are DEAD outbox and webhook deliveries surfaced and replayed by operators?

- **ID:** `Q-172`
- **Question:** How are DEAD outbox and webhook deliveries surfaced and replayed by operators?
- **Current Behavior:** core/api_outbox.py and core/api_webhooks.py expose listing and replay endpoints, Integrations UI displays them, and n8n integration-failure-digest polls them.
- **Expected Behavior:** Preserve dead-letter visibility and manual replay (with audit logging), plus Prometheus alerts when DEAD count > 0.
- **Requirement Source:** ADR-0006; ADR-0010; INV-REL-02
- **Related Components:** services/platform-api/app/core/api_outbox.py; core/api_webhooks.py; infrastructure/monitoring/prometheus/alerts.yml
- **Alternatives:** A) Silently drop failed deliveries after 8 retries; B) Persistent DEAD queue + UI replay + Prometheus alert.
- **Selected Decision:** Option B: Persistent DEAD queue + replay + alert.
- **Rationale:** Zero silent data/notification loss during downstream outages.
- **Required Changes:** Keep replay idempotency tests green and verify alert rules load cleanly.
- **Acceptance Criteria:** Exhausted delivery transitions to DEAD, appears in UI/API, and replays cleanly back to DELIVERED.
- **Verification Method:** test_outbox.py + test_webhooks.py.
- **Potential Regressions:** None.

### Q-173: How does SMTP email delivery prevent spamming duplicate invitation or notification emails on worker retry?

- **ID:** `Q-173`
- **Question:** How does SMTP email delivery prevent spamming duplicate invitation or notification emails on worker retry?
- **Current Behavior:** integration.email_messages enforces UniqueConstraint(source_delivery_id, to_address) (core/mailer.py:52) and transitions PENDING -> SENT / DEAD.
- **Expected Behavior:** Maintain unique (source_delivery_id, to_address), TLS certificate verification (ssl.create_default_context()), and bounded retry backoff.
- **Requirement Source:** ADR-0016
- **Related Components:** services/platform-api/app/core/mailer.py
- **Alternatives:** A) Send SMTP directly inside HTTP request handler (blocks API); B) Transactional outbox -> email_messages -> worker SMTP dispatch.
- **Selected Decision:** Option B: Outbox-backed async SMTP dispatch.
- **Rationale:** Keeps API p95 fast and ensures SMTP outages never fail user mutations.
- **Required Changes:** Verify STARTTLS / SMTPS config validation fails fast outside dev when credentials are incomplete.
- **Acceptance Criteria:** Duplicate outbox delivery produces zero duplicate email_messages rows.
- **Verification Method:** test_email.py.
- **Potential Regressions:** None.

### Q-174: How does Telegram bot webhook verification prevent spoofed updates from unauthenticated internet callers?

- **ID:** `Q-174`
- **Question:** How does Telegram bot webhook verification prevent spoofed updates from unauthenticated internet callers?
- **Current Behavior:** core/config.py:61,103 requires a >=32-char telegram_webhook_secret echoed in X-Telegram-Bot-Api-Secret-Token and deduplicates update_id in integration.telegram_updates.
- **Expected Behavior:** Keep constant-time secret header verification, update_id deduplication, and active-membership check on every bot action.
- **Requirement Source:** ADR-0015
- **Related Components:** services/platform-api/app/core/api_telegram.py; core/telegram.py
- **Alternatives:** A) Unauthenticated webhook URL; B) Mandatory 32+ char secret header + update_id dedup.
- **Selected Decision:** Option B: Mandatory secret token + deduplication.
- **Rationale:** Blocks forged Telegram commands and replay attacks.
- **Required Changes:** Verify offboarded users' Telegram commands are rejected immediately.
- **Acceptance Criteria:** Missing/wrong X-Telegram-Bot-Api-Secret-Token returns 401/403; duplicate update_id is ignored.
- **Verification Method:** test_telegram.py.
- **Potential Regressions:** None.

### Q-175: What happens if an organization exceeds the 10-webhook-subscription limit or tries to subscribe to invalid event types?

- **ID:** `Q-175`
- **Question:** What happens if an organization exceeds the 10-webhook-subscription limit or tries to subscribe to invalid event types?
- **Current Behavior:** core/webhooks.py:55 enforces MAX_SUBSCRIPTIONS_PER_ORG = 10 and validates event names against registered business_events.
- **Expected Behavior:** Validate subscribed event types dynamically against all registered ModuleSpec.business_events (including custom modules like inventory) while keeping the 10-subscription abuse cap.
- **Requirement Source:** ADR-0010; ADR-0021
- **Related Components:** services/platform-api/app/core/webhooks.py; core/modules.py
- **Alternatives:** A) Allow arbitrary unvalidated event strings; B) Validate against registered ModuleSpec.business_events.
- **Selected Decision:** Option B: Validate against dynamic ModuleSpec.business_events.
- **Rationale:** Prevents silent typos in webhook subscriptions while letting custom modules emit subscribable events.
- **Required Changes:** Verify webhook subscription validator reads dynamically from modules.registered().
- **Acceptance Criteria:** Subscribing to an inventory.* event succeeds; subscribing to unknown.fake_event returns 422.
- **Verification Method:** test_webhooks.py + test_inventory.py.
- **Potential Regressions:** None.

### Q-176: How should n8n scheduled polling workflows (approval-reminder, food-deadline-reminder, integration-failure-digest) authenticate securely?

- **ID:** `Q-176`
- **Question:** How should n8n scheduled polling workflows (approval-reminder, food-deadline-reminder, integration-failure-digest) authenticate securely?
- **Current Behavior:** All 3 scheduled workflows call platform-api with an Organization API Token (Bearer) scoped to a least-privilege SERVICE membership.
- **Expected Behavior:** Document exact minimum permissions required for each n8n workflow's service account (never ORG_ADMIN) and rotate tokens cleanly via API token rotation.
- **Requirement Source:** ADR-0011; ADR-0016
- **Related Components:** automation/n8n/README.md; automation/n8n/workflows/*.json
- **Alternatives:** A) Give n8n an ORG_ADMIN token; B) Dedicated least-privilege SERVICE account token.
- **Selected Decision:** Option B: Least-privilege SERVICE account.
- **Rationale:** Minimizes blast radius if n8n credentials are compromised.
- **Required Changes:** Verify all 5 n8n workflows only invoke documented least-privilege endpoints.
- **Acceptance Criteria:** n8n pytest harness validates endpoints and required headers.
- **Verification Method:** pytest automation/n8n/tests/test_workflows.py.
- **Potential Regressions:** None.

### Q-177: How are outbound webhook payloads kept lean and free of PII/secret leakage?

- **ID:** `Q-177`
- **Question:** How are outbound webhook payloads kept lean and free of PII/secret leakage?
- **Current Behavior:** Outbox and webhook payloads emit compact IDs and metadata; n8n workflows fetch full authorized details via API token when needed.
- **Expected Behavior:** Keep thin event payloads (IDs, timestamps, status, org_id, correlation_id) and never include user passwords, tokens, or sensitive document text in webhook JSON.
- **Requirement Source:** ADR-0010; ADR-0016
- **Related Components:** services/platform-api/app/core/domain_events.py; core/webhooks.py
- **Alternatives:** A) Dump entire ORM rows into webhook JSON; B) Explicit compact typed payload schemas.
- **Selected Decision:** Option B: Compact typed event payloads.
- **Rationale:** Prevents accidental PII exposure to third-party webhook receivers.
- **Required Changes:** Audit new offboarding/adjustment/inventory domain events for minimal non-sensitive payloads.
- **Acceptance Criteria:** Webhook payloads contain zero secrets or raw PII beyond required display fields.
- **Verification Method:** test_webhooks.py.
- **Potential Regressions:** None.

### Q-178: What happens to webhook deliveries for an organization if the org is SUSPENDED or ARCHIVED?

- **ID:** `Q-178`
- **Question:** What happens to webhook deliveries for an organization if the org is SUSPENDED or ARCHIVED?
- **Current Behavior:** Organization status supports ACTIVE, SUSPENDED, ARCHIVED (core/models.py:83).
- **Expected Behavior:** Skip/pause outbound webhook dispatch for non-ACTIVE organizations so suspended tenants cannot continue generating outbound traffic.
- **Requirement Source:** ADR-0002; ADR-0010
- **Related Components:** services/platform-api/app/core/webhooks.py
- **Alternatives:** A) Keep blasting external URLs for suspended orgs; B) Gate dispatch on active subscription + active organization.
- **Selected Decision:** Option B: Enforce active org & subscription check on dispatch.
- **Rationale:** Prevents zombie traffic from archived tenants.
- **Required Changes:** Verify webhook dispatch checks subscription.active and org status.
- **Acceptance Criteria:** Deactivating subscription or suspending org halts further outbound HTTP calls.
- **Verification Method:** test_webhooks.py.
- **Potential Regressions:** None.

### Q-179: How is local n8n connectivity allowed when SSRF protection blocks private Docker bridge IPs by default?

- **ID:** `Q-179`
- **Question:** How is local n8n connectivity allowed when SSRF protection blocks private Docker bridge IPs by default?
- **Current Behavior:** core/config.py:49 provides OFFICEFLOW_WEBHOOK_INTERNAL_TARGETS (comma-separated operator-trusted host:port allowlist such as n8n:5678).
- **Expected Behavior:** Preserve strict default-deny on private IPs while allowing operators to explicitly whitelist n8n:5678 via OFFICEFLOW_WEBHOOK_INTERNAL_TARGETS (never enabling global webhook_allow_private_networks in production).
- **Requirement Source:** ADR-0010; ADR-0016
- **Related Components:** services/platform-api/app/core/config.py:49; core/webhooks.py
- **Alternatives:** A) Set webhook_allow_private_networks=true in production (exposes entire internal LAN/metadata!); B) Explicit host:port allowlist via OFFICEFLOW_WEBHOOK_INTERNAL_TARGETS.
- **Selected Decision:** Option B: Narrow host:port allowlist.
- **Rationale:** Lets internal Compose n8n receive webhooks while keeping AWS/GCP metadata and internal DB/Ollama ports unreachable to tenant admins.
- **Required Changes:** Keep config validation forbidding webhook_allow_private_networks=true in production.
- **Acceptance Criteria:** Allowlisted n8n:5678 succeeds while 127.0.0.1:11434 (Ollama) is blocked.
- **Verification Method:** test_webhooks.py.
- **Potential Regressions:** None.

### Q-180: How do we verify all 5 n8n workflows stay valid as platform-api schemas evolve?

- **ID:** `Q-180`
- **Question:** How do we verify all 5 n8n workflows stay valid as platform-api schemas evolve?
- **Current Behavior:** automation/n8n/tests/test_workflows.py validates JSON structure, HMAC JS harness, and mock_officeflow.py interactions (23 passing tests).
- **Expected Behavior:** Keep automation/n8n pytest in CI and add strict regression assertions for fast 202 ack placement, delivery-ID deduplication, and valid /api/v1 paths.
- **Requirement Source:** ADR-0016; ADR-0025
- **Related Components:** automation/n8n/tests/test_workflows.py; .github/workflows/platform.yml
- **Alternatives:** A) Manual n8n UI inspection; B) Automated pytest structural + JS harness checks in CI.
- **Selected Decision:** Option B: Automated pytest + JS harness.
- **Rationale:** Catches workflow timeout or contract regressions immediately in <2s.
- **Required Changes:** Add test_webhook_workflows_ack_before_blocking_retries and dedup test to test_workflows.py.
- **Acceptance Criteria:** All 25+ n8n pytest checks pass with exit 0.
- **Verification Method:** pytest automation/n8n/tests/test_workflows.py.
- **Potential Regressions:** None.

---

## 4.11 Frontend & UX

### Q-181: How should the Web SPA render navigation and routes dynamically when a custom module (like inventory) is enabled?

- **ID:** `Q-181`
- **Question:** How should the Web SPA render navigation and routes dynamically when a custom module (like inventory) is enabled?
- **Current Behavior:** apps/web/src/App.tsx:62-75 and AppShell.tsx:15-23 hardcode only events, booking, food, and finance routes/nav items (D-060).
- **Expected Behavior:** Fetch GET /api/v1/modules/manifest in session context, render sidebar navigation dynamically from enabled modules, keep rich bespoke pages for core modules, and provide a generic manifest-driven workspace route for custom modules like /inventory.
- **Requirement Source:** ADR-0021; C-026; D-060
- **Related Components:** apps/web/src/App.tsx; apps/web/src/layout/AppShell.tsx; apps/web/src/app/session.tsx
- **Alternatives:** A) Hardcode every module in React; B) Hybrid manifest-driven navigation + bespoke core pages + custom module workspace.
- **Selected Decision:** Option B: Hybrid manifest-driven navigation.
- **Rationale:** Proves true end-to-end extensibility from backend ModuleSpec to browser sidebar without losing bespoke UX quality on core modules.
- **Required Changes:** Update session.tsx to fetch /api/v1/modules/manifest, drive AppShell nav from manifest, and add Inventory/custom module route.
- **Acceptance Criteria:** Enabling/disabling inventory dynamically adds/removes it from sidebar and guards its route cleanly.
- **Verification Method:** apps/web Vitest tests (app.test.tsx).
- **Potential Regressions:** Flash of empty nav before manifest loads; reuse initial loading skeleton while session + manifest bootstrap.

### Q-182: How do we achieve and maintain 100% English/Ukrainian localization parity across the entire web app?

- **ID:** `Q-182`
- **Question:** How do we achieve and maintain 100% English/Ukrainian localization parity across the entire web app?
- **Current Behavior:** apps/web/src/i18n/uk.ts only translates navigation and common strings; domain pages fall back to English (docs/release-readiness.md:137; D-061).
- **Expected Behavior:** Translate every key in apps/web/src/i18n/en.ts into natural idiomatic Ukrainian in uk.ts and enforce exact key equality in Vitest so new untranslated keys fail CI.
- **Requirement Source:** C-027; D-061
- **Related Components:** apps/web/src/i18n/en.ts; apps/web/src/i18n/uk.ts; apps/web/src/test/app.test.tsx
- **Alternatives:** A) Leave Ukrainian half-translated; B) Complete uk.ts + automated Vitest key-parity test.
- **Selected Decision:** Option B: Complete uk.ts + automated CI key-parity guard.
- **Rationale:** Guarantees a polished bilingual experience for Ukrainian teams and prevents future drift.
- **Required Changes:** Complete all missing translations in uk.ts (including new Finance Admin, Offboarding, Tax, Inventory strings) and add parity test.
- **Acceptance Criteria:** Object.keys(uk) matches Object.keys(en) 100% with zero empty/English placeholder values.
- **Verification Method:** npm test (apps/web).
- **Potential Regressions:** Long Ukrainian strings wrapping awkwardly in compact nav or mobile buttons; verify CSS flex/wrap.

### Q-183: How should the Assistant UI handle 5-15 second real local Ollama inference latencies cleanly?

- **ID:** `Q-183`
- **Question:** How should the Assistant UI handle 5-15 second real local Ollama inference latencies cleanly?
- **Current Behavior:** apps/web/src/pages/ai/Assistant.tsx was built and tested only against 30ms fake-LLM responses (D-063).
- **Expected Behavior:** Display an explicit in-progress status indicator ('Thinking with local AI...'), prevent duplicate submit while running, and render clear actionable recovery states for llm_busy, llm_timeout, and unreachable AI service.
- **Requirement Source:** ADR-0024; C-022; D-063
- **Related Components:** apps/web/src/pages/ai/Assistant.tsx
- **Alternatives:** A) Blank freeze with no feedback for 10 seconds; B) Explicit loading indicator + disabled double-submit + clear busy/timeout recovery banner.
- **Selected Decision:** Option B: Clear loading & error-recovery UX.
- **Rationale:** Prevents impatient users from clicking Send 5 times and jamming the single-GPU semaphore.
- **Required Changes:** Enhance Assistant.tsx pending state and error banners for llm_busy / llm_timeout.
- **Acceptance Criteria:** Submitting a prompt shows clear pending indicator, blocks double-send, and recovers cleanly on llm_busy/timeout.
- **Verification Method:** apps/web/src/test/features.test.tsx.
- **Potential Regressions:** None.

### Q-184: How should Admin UI present the new atomic Employee Offboarding workflow safely?

- **ID:** `Q-184`
- **Question:** How should Admin UI present the new atomic Employee Offboarding workflow safely?
- **Current Behavior:** apps/web/src/pages/admin/Admin.tsx only has a plain status dropdown with no offboarding summary or confirmation guard (D-062).
- **Expected Behavior:** Add a dedicated 'Offboard Member' action with explicit confirmation modal explaining revocation impact (sessions, tokens, Telegram, delegations, future bookings, open food orders) and displaying the returned cleanup summary.
- **Requirement Source:** ADR-0022; D-062
- **Related Components:** apps/web/src/pages/admin/Admin.tsx
- **Alternatives:** A) Silent one-click status toggle; B) Explicit Offboard confirmation modal + result summary banner.
- **Selected Decision:** Option B: Explicit Offboard modal with summary feedback.
- **Rationale:** Prevents accidental offboarding clicks and gives HR/IT immediate proof of revoked credentials and cleaned bookings.
- **Required Changes:** Add Offboard button/modal in Admin.tsx calling POST /organizations/current/members/{id}/offboard and displaying counts.
- **Acceptance Criteria:** Admin can offboard a member via UI, sees clear confirmation & cleanup counts, and cannot offboard the sole org-wide ORG_ADMIN.
- **Verification Method:** apps/web/src/test/features.test.tsx.
- **Potential Regressions:** None.

### Q-185: How should Finance UI display tax/VAT breakdown, post-completion adjustments, and variance reports?

- **ID:** `Q-185`
- **Question:** How should Finance UI display tax/VAT breakdown, post-completion adjustments, and variance reports?
- **Current Behavior:** apps/web/src/pages/finance/Finance.tsx shows gross amounts only, has no adjustment entry UI, no variance report, and no admin screens for categories/policies/delegations (D-043).
- **Expected Behavior:** Add tax jurisdiction selector + net/tax/gross breakdown display on requests/records, post-completion Adjustment form for approvers, Variance Report table, and Finance Admin tabs for Categories, Policies, and Delegations.
- **Requirement Source:** ADR-0023; D-043
- **Related Components:** apps/web/src/pages/finance/Finance.tsx
- **Alternatives:** A) Leave API-only; B) Complete Finance UI covering tax, adjustments, variance, and admin policies/categories/delegations.
- **Selected Decision:** Option B: Complete role-gated Finance UI.
- **Rationale:** Delivers an end-to-end usable finance module for real office finance managers.
- **Required Changes:** Update Finance.tsx and generated platform.d.ts; add Vitest tests covering role visibility and form submission.
- **Acceptance Criteria:** Finance admin manages policies/categories/delegations and posts refund adjustment in UI; variance table displays accurate totals.
- **Verification Method:** apps/web/src/test/features.test.tsx.
- **Potential Regressions:** Overwhelming regular employees with admin panels; gate all admin/report tabs strictly behind s.can('finance.manage_policies') / s.can('finance.view_reports').

### Q-186: How does the frontend prevent CSRF failures or stale sessions when a cookie expires mid-session?

- **ID:** `Q-186`
- **Question:** How does the frontend prevent CSRF failures or stale sessions when a cookie expires mid-session?
- **Current Behavior:** apps/web/src/api/client.ts reads of_csrf cookie and attaches X-CSRF-Token; 401 redirects to Login with expired=true banner (App.tsx:28).
- **Expected Behavior:** Preserve automatic X-CSRF-Token injection, clean 401 session-expired recovery preserving return path awareness, and complete TanStack Query cache purge on logout/expiry.
- **Requirement Source:** ADR-0003; ADR-0018
- **Related Components:** apps/web/src/api/client.ts; apps/web/src/app/session.tsx
- **Alternatives:** A) Silently fail API mutations with raw 401/403 text; B) Unified client error interceptor + friendly session-expired login screen.
- **Selected Decision:** Option B: Unified client interceptor + friendly banner.
- **Rationale:** Prevents confusing errors when a user returns to an open browser tab the next morning.
- **Required Changes:** Keep client.ts 401 handling and CSRF header tests green.
- **Acceptance Criteria:** Expired session transitions cleanly to Login with 'Session expired' message and clears stale cache.
- **Verification Method:** apps/web/src/test/app.test.tsx.
- **Potential Regressions:** None.

### Q-187: How does the SPA explain disabled modules cleanly instead of showing 404 or blank screens?

- **ID:** `Q-187`
- **Question:** How does the SPA explain disabled modules cleanly instead of showing 404 or blank screens?
- **Current Behavior:** App.tsx:49 wraps module routes in <ModuleRoute module='...'> explaining when a module is disabled (verified in E2E G).
- **Expected Behavior:** Preserve <ModuleRoute> explanation pattern for both built-in and custom manifest modules so bookmarked URLs to a disabled module show a clear message.
- **Requirement Source:** ADR-0018; E2E G
- **Related Components:** apps/web/src/App.tsx
- **Alternatives:** A) Show generic 404; B) Explicit 'Module disabled for your organization' view.
- **Selected Decision:** Option B: Explicit disabled-module view.
- **Rationale:** Eliminates user confusion when an admin disables Food or Finance.
- **Required Changes:** Extend ModuleRoute to work cleanly for manifest-registered custom modules too.
- **Acceptance Criteria:** Navigating directly to /food when food is disabled shows localized explanation instead of crash/404.
- **Verification Method:** E2E G + app.test.tsx.
- **Potential Regressions:** None.

### Q-188: How are Web security headers (CSP, X-Content-Type-Options, frame-ancestors) enforced in production Nginx?

- **ID:** `Q-188`
- **Question:** How are Web security headers (CSP, X-Content-Type-Options, frame-ancestors) enforced in production Nginx?
- **Current Behavior:** docs/implementation-status.md:32 verified Nginx serves CSP and nosniff headers; Telegram Mini App needs Telegram frame compatibility on /mini.
- **Expected Behavior:** Keep strict CSP (no unsafe-inline scripts), X-Content-Type-Options: nosniff, Referrer-Policy, and route-appropriate framing headers (DENY on /, Telegram-only frame-ancestors on /mini).
- **Requirement Source:** ADR-0018
- **Related Components:** apps/web/nginx.conf (or Dockerfile/config)
- **Alternatives:** A) Omit CSP headers; B) Strict CSP + nosniff + route-scoped framing.
- **Selected Decision:** Option B: Strict security headers.
- **Rationale:** Mitigates XSS and clickjacking attacks against cookie-authenticated workplace sessions.
- **Required Changes:** Verify Nginx config stays valid and headers remain intact after frontend build updates.
- **Acceptance Criteria:** HTTP response headers include Content-Security-Policy and X-Content-Type-Options: nosniff.
- **Verification Method:** Compose Nginx header check.
- **Potential Regressions:** Blocking inline styles or Vite dev assets; keep production build asset hashes CSP-compliant.

### Q-189: How does the UI maintain usability at 390px mobile viewport for employees?

- **ID:** `Q-189`
- **Question:** How does the UI maintain usability at 390px mobile viewport for employees?
- **Current Behavior:** E2E K verifies mobile employee flows at 390px width; AppShell uses responsive collapsible menu.
- **Expected Behavior:** Ensure all new UI additions (Finance variance table, Offboarding modal, Ukrainian labels, Inventory view) wrap/scroll horizontally cleanly at 390px without broken overflow.
- **Requirement Source:** ADR-0018; E2E K
- **Related Components:** apps/web/src/styles.css; apps/web/src/pages/
- **Alternatives:** A) Desktop-only fixed-width tables; B) Responsive overflow containers and stacked form grids at <=640px.
- **Selected Decision:** Option B: Responsive tables and forms.
- **Rationale:** Employees frequently RSVP, order lunch, or check room bookings from phones.
- **Required Changes:** Wrap new Finance/Inventory tables in responsive scroll containers and test mobile render.
- **Acceptance Criteria:** No horizontal page overflow or clipped buttons at 390px viewport.
- **Verification Method:** E2E K + CSS review.
- **Potential Regressions:** None.

### Q-190: How is basic web accessibility (keyboard navigation, skip link, aria labels, focus management) preserved?

- **ID:** `Q-190`
- **Question:** How is basic web accessibility (keyboard navigation, skip link, aria labels, focus management) preserved?
- **Current Behavior:** AppShell.tsx:34 includes a skip-to-main link, semantic <nav aria-label=...>, and accessible form labels.
- **Expected Behavior:** Ensure every new modal (Offboarding confirmation), tab switcher (Finance Admin), and alert banner uses semantic HTML (`<button>`, `role='dialog'`, `role='alert'`, `<label>`).
- **Requirement Source:** ADR-0018
- **Related Components:** apps/web/src/layout/AppShell.tsx; apps/web/src/ui/ui.tsx
- **Alternatives:** A) Div soup click handlers; B) Semantic accessible HTML primitives via ui.tsx.
- **Selected Decision:** Option B: Reusable accessible UI primitives.
- **Rationale:** Improves keyboard speed for power users and ensures screen-reader compatibility.
- **Required Changes:** Use existing ui.tsx Button/Modal/Alert components for all new UI screens.
- **Acceptance Criteria:** ESLint + Vitest testing-library role queries (`getByRole`) pass across new UI tests.
- **Verification Method:** npm run lint && npm test.
- **Potential Regressions:** None.

### Q-191: How are monetary amounts formatted cleanly without floating-point errors in the browser?

- **ID:** `Q-191`
- **Question:** How are monetary amounts formatted cleanly without floating-point errors in the browser?
- **Current Behavior:** apps/web/src/ui/format.tsx formats integer minor units cleanly with currency codes.
- **Expected Behavior:** Always keep money as integer minor units in API payloads and format via formatMoney(minor, currency) in UI; convert user decimal input carefully with integer rounding (`Math.round(val * 100)`) and validation.
- **Requirement Source:** ADR-0007; ADR-0008
- **Related Components:** apps/web/src/ui/format.tsx
- **Alternatives:** A) Send floats to backend; B) Format/parse integer minor units cleanly at UI boundary.
- **Selected Decision:** Option B: Integer minor units everywhere.
- **Rationale:** Prevents JS IEEE-754 bugs like 19.99 * 100 = 1998.9999999999998.
- **Required Changes:** Verify negative adjustment deltas (e.g. -150.00 UAH) format cleanly with leading minus sign.
- **Acceptance Criteria:** formatMoney(-15000, 'UAH') renders '-150.00 UAH' accurately.
- **Verification Method:** apps/web Vitest unit tests.
- **Potential Regressions:** None.

### Q-192: How do TypeScript API types (platform.d.ts, ai.d.ts) stay strictly synchronized with backend OpenAPI schemas?

- **ID:** `Q-192`
- **Question:** How do TypeScript API types (platform.d.ts, ai.d.ts) stay strictly synchronized with backend OpenAPI schemas?
- **Current Behavior:** apps/web/src/api/platform.d.ts and ai.d.ts are generated from backend OpenAPI contracts and verified by tsc --noEmit and CI generated-types check.
- **Expected Behavior:** Regenerate platform.d.ts and ai.d.ts whenever backend contracts change so type mismatches fail tsc immediately.
- **Requirement Source:** ADR-0018
- **Related Components:** apps/web/src/api/platform.d.ts; apps/web/src/api/ai.d.ts
- **Alternatives:** A) Hand-edit TypeScript DTOs (drifts silently); B) Regenerate directly from OpenAPI.
- **Selected Decision:** Option B: Generated OpenAPI TypeScript types.
- **Rationale:** Eliminates entire classes of frontend/backend JSON field typos.
- **Required Changes:** Run OpenAPI generation + npm run typecheck after backend updates.
- **Acceptance Criteria:** tsc --noEmit exits 0 and generated types match OpenAPI.
- **Verification Method:** npm run typecheck + CI web.yml.
- **Potential Regressions:** None.

### Q-193: How does the UI handle raw backend error payloads safely without showing stack traces or internal codes?

- **ID:** `Q-193`
- **Question:** How does the UI handle raw backend error payloads safely without showing stack traces or internal codes?
- **Current Behavior:** docs/implementation-status.md:19 fixed raw AI server text leaking into UI; client.ts maps structured {error: {code, message}} responses.
- **Expected Behavior:** Map structured backend error codes (last_admin, booking_conflict, module_disabled, llm_busy, llm_timeout, currency_mismatch, overspend_exceeded) to localized EN/UK user-friendly messages.
- **Requirement Source:** ADR-0018; E2E D, G, H, I, J
- **Related Components:** apps/web/src/api/client.ts; apps/web/src/i18n/
- **Alternatives:** A) Render raw HTTP body or stack trace; B) Structured error-code localization map.
- **Selected Decision:** Option B: Localized structured error mapping.
- **Rationale:** Gives employees clear recovery guidance in their chosen language without leaking internals.
- **Required Changes:** Add localized messages for new error codes (last_admin, offboard errors, tax/adjustment errors, llm_busy).
- **Acceptance Criteria:** Every error code renders a clean localized message in EN and UK.
- **Verification Method:** apps/web Vitest tests.
- **Potential Regressions:** None.

### Q-194: How does the AI confirmation UI make multi-step proposals unmistakable before a user clicks Confirm?

- **ID:** `Q-194`
- **Question:** How does the AI confirmation UI make multi-step proposals unmistakable before a user clicks Confirm?
- **Current Behavior:** Assistant.tsx renders structured proposal steps (tool, parameters, target resource/amount), proposal expiration timer, Confirm/Reject buttons, and per-step execution results (verified in E2E F).
- **Expected Behavior:** Preserve explicit proposal preview cards with clear step summaries, expiration visibility, and disabled Confirm button once decided or expired.
- **Requirement Source:** ADR-0017; ADR-0018; E2E F
- **Related Components:** apps/web/src/pages/ai/Assistant.tsx
- **Alternatives:** A) Plain text confirmation prompt; B) Structured visual proposal card bound to proposal_hash.
- **Selected Decision:** Option B: Structured visual proposal card.
- **Rationale:** Ensures human-in-the-loop review is genuinely informed rather than rubber-stamped.
- **Required Changes:** Keep E2E F and features.test.tsx AI confirmation tests green.
- **Acceptance Criteria:** Proposal card displays all proposed steps, sends exact proposal_hash on confirm, and shows per-step outcomes.
- **Verification Method:** apps/web/src/test/features.test.tsx + E2E F.
- **Potential Regressions:** None.

---

## 4.12 Reliability, Deployment & Maintenance

### Q-195: Why adopt a Compose-first primary deployment strategy instead of Kubernetes-first for OfficeFlow v1?

- **ID:** `Q-195`
- **Question:** Why adopt a Compose-first primary deployment strategy instead of Kubernetes-first for OfficeFlow v1?
- **Current Behavior:** Helm chart was only linted/templated (never cluster-tested, docs/release-readiness.md:107), whereas Compose ran all 10 containers + 11 E2E scenarios cleanly locally.
- **Expected Behavior:** Standardize Docker Compose as the primary production-ready deployment target for ~100-employee self-hosted teams (with optional automation and observability profiles), while maintaining Helm as the validated scale-out path with an explicit live-cluster verification checklist.
- **Requirement Source:** ADR-0020; ADR-0025; C-030; D-066
- **Related Components:** infrastructure/compose/docker-compose.yml; infrastructure/kubernetes/helm/officeflow/; docs/operations.md
- **Alternatives:** A) Pretend untested Helm chart is production-proven; B) Compose-first primary + honest cluster-pending Helm checklist.
- **Selected Decision:** Option B: Compose-first primary + transparent Helm scale-out path.
- **Rationale:** Matches actual operational reality of a ~100-employee organization and refuses to claim unverified infrastructure readiness.
- **Required Changes:** Harden Compose defaults/docs (healthchecks, restart policies, Ollama wiring, DR script) and keep Helm lint/kubeconform passing in CI.
- **Acceptance Criteria:** docker compose config validates cleanly; Compose stack boots healthy; Helm lint/kubeconform pass.
- **Verification Method:** docker compose config + helm lint + kubeconform.
- **Potential Regressions:** None.

### Q-196: How do we guarantee repeatable, verifiable Disaster Recovery (backup & restore) for both PostgreSQL databases?

- **ID:** `Q-196`
- **Question:** How do we guarantee repeatable, verifiable Disaster Recovery (backup & restore) for both PostgreSQL databases?
- **Current Behavior:** Backup/restore was executed manually once in slice 16 with no repeatable script in scripts/ (D-064).
- **Expected Behavior:** Build a repeatable scripts/backup_restore_drill.py (or .sh) performing pg_dump -Fc on both officeflow and officeflow_ai, SHA-256 checksumming dumps, restoring into temporary scratch DBs, verifying Alembic heads + table row counts, and cleaning up.
- **Requirement Source:** ADR-0025; C-030; D-064; INV-REL-05
- **Related Components:** scripts/; docs/operations.md
- **Alternatives:** A) Document manual pg_dump commands only; B) Executable automated backup/restore drill script verified against live PG 16 + pgvector.
- **Selected Decision:** Option B: Automated executable DR drill script.
- **Rationale:** Untested backups are not backups; an automated script makes regular DR drills trivial (<2 minutes) and proves RPO <= 24h / RTO <= 15m.
- **Required Changes:** Write and execute backup_restore_drill against the running PostgreSQL 16 + pgvector instance.
- **Acceptance Criteria:** Drill dumps, checksums, restores both DBs, verifies identical Alembic heads & row counts, and exits 0.
- **Verification Method:** Run backup_restore_drill script against PostgreSQL 16.
- **Potential Regressions:** pg_dump/pg_restore binary not on PATH on Windows host; support running via docker exec on PG container or local binaries cleanly.

### Q-197: How do we close the CI gap where Playwright E2E tests (scenarios A-K) are never run in GitHub Actions?

- **ID:** `Q-197`
- **Question:** How do we close the CI gap where Playwright E2E tests (scenarios A-K) are never run in GitHub Actions?
- **Current Behavior:** .github/workflows/ contains platform.yml, ai.yml, web.yml, and deploy-config.yml, but zero E2E workflow (docs/release-readiness.md:106,126; D-065).
- **Expected Behavior:** Add a GitHub Actions E2E workflow (.github/workflows/e2e.yml) building/starting the Compose stack and executing the Playwright E2E suite on PRs/main.
- **Requirement Source:** ADR-0025; C-028; D-065
- **Related Components:** .github/workflows/; tests/e2e/
- **Alternatives:** A) Keep E2E manual-only; B) Add .github/workflows/e2e.yml validated with actionlint.
- **Selected Decision:** Option B: Automated E2E CI workflow.
- **Rationale:** Catches full-stack integration bugs (CORS, Nginx proxy, cookies, outbox worker, AI confirmation) before merge.
- **Required Changes:** Create .github/workflows/e2e.yml and validate syntax.
- **Acceptance Criteria:** Workflow passes actionlint and runs Playwright against Compose stack.
- **Verification Method:** actionlint + workflow dry-run review.
- **Potential Regressions:** CI runner duration (~5-8 min); run on main + PRs touching services/apps/infrastructure with Docker layer caching.

### Q-198: How are Prometheus alerts routed to real humans when failures occur?

- **ID:** `Q-198`
- **Question:** How are Prometheus alerts routed to real humans when failures occur?
- **Current Behavior:** infrastructure/monitoring/prometheus/alerts.yml defines 8 alert rules, but no Alertmanager config exists (docs/release-readiness.md:108; D-067).
- **Expected Behavior:** Add Alertmanager configuration template (supporting SMTP/webhook/Telegram bridge routing) plus new alerts for Ollama failures/latency and aged booking SYNC_ERROR / open CalendarSyncIssue.
- **Requirement Source:** ADR-0019; ADR-0025; D-067
- **Related Components:** infrastructure/monitoring/prometheus/alerts.yml; infrastructure/monitoring/
- **Alternatives:** A) Alerts fire silently inside Prometheus UI only; B) Add Alertmanager routing template + expanded production alert rules.
- **Selected Decision:** Option B: Alertmanager template + expanded alert rules.
- **Rationale:** Ensures dead-letter spikes, worker stops, or GPU crashes page the operator instead of sitting unseen.
- **Required Changes:** Update alerts.yml with AI/booking alerts, add alertmanager.yml template, and validate with promtool.
- **Acceptance Criteria:** promtool check rules passes with zero warnings.
- **Verification Method:** promtool check rules infrastructure/monitoring/prometheus/alerts.yml.
- **Potential Regressions:** None.

### Q-199: How are database connection pools sized across platform-api, platform-worker, and ai-agent to avoid exhausting PostgreSQL max_connections?

- **ID:** `Q-199`
- **Question:** How are database connection pools sized across platform-api, platform-worker, and ai-agent to avoid exhausting PostgreSQL max_connections?
- **Current Behavior:** Default PostgreSQL max_connections=100; platform-api, worker, and ai-agent each open SQLAlchemy pools, plus ai-agent's psycopg_pool for LangGraph checkpoints.
- **Expected Behavior:** Configure explicit bounded pool sizes (e.g. pool_size=10, max_overflow=10 on platform-api; pool_size=5 on worker; pool_size=5 + max_size=5 on ai-agent) and close pools cleanly on shutdown.
- **Requirement Source:** ADR-0024; INV-REL-05
- **Related Components:** services/platform-api/app/core/db.py; services/ai-agent/app/db.py; app/checkpoints/saver.py
- **Alternatives:** A) Unbounded default pools + leaked checkpoint pools; B) Explicit bounded pools well under PG max_connections=100 + clean teardown.
- **Selected Decision:** Option B: Bounded pools + clean shutdown teardown.
- **Rationale:** Total worst-case connections stay <50, leaving generous headroom for migrations, backups, and monitoring.
- **Required Changes:** Verify pool_pre_ping=True, bounded pool sizes, and saver.close_pool() teardown.
- **Acceptance Criteria:** Pool tests verify clean startup/shutdown with zero leaked connections.
- **Verification Method:** pytest + DB pg_stat_activity check.
- **Potential Regressions:** None.

### Q-200: How does PostgreSQL role isolation prevent a compromised ai-agent or n8n container from reading business data directly?

- **ID:** `Q-200`
- **Question:** How does PostgreSQL role isolation prevent a compromised ai-agent or n8n container from reading business data directly?
- **Current Behavior:** infrastructure/compose/postgres-init/10-n8n-database.sh and 20-ai-database.sh revoke CONNECT on officeflow DB from officeflow_ai and n8n roles.
- **Expected Behavior:** Preserve strict least-privilege DB role isolation in both Compose init scripts and Helm documentation, verifying with automated connection-denial check.
- **Requirement Source:** ADR-0017; INV-OWN-03
- **Related Components:** infrastructure/compose/postgres-init/
- **Alternatives:** A) Share postgres superuser across all containers; B) Dedicated per-service DB roles with explicit REVOKE CONNECT on officeflow.
- **Selected Decision:** Option B: Strict per-service DB roles.
- **Rationale:** Enforces hard defense-in-depth at the database authentication layer even if ai-agent or n8n suffers RCE.
- **Required Changes:** Keep postgres-init scripts intact and document external-DB role setup in docs/operations.md.
- **Acceptance Criteria:** Connecting to officeflow DB as officeflow_ai or n8n fails with permission denied.
- **Verification Method:** Compose DB role isolation check.
- **Potential Regressions:** Init scripts only run on fresh pgdata volume; document manual GRANT/REVOKE SQL for pre-existing external PostgreSQL.

### Q-201: How should zero-downtime upgrades and database migrations be sequenced in Compose and Helm?

- **ID:** `Q-201`
- **Question:** How should zero-downtime upgrades and database migrations be sequenced in Compose and Helm?
- **Current Behavior:** Compose runs dedicated one-shot migrate services (platform-migrate, ai-migrate) with depends_on condition: service_completed_successfully before API containers start; Helm uses pre-upgrade Job hook.
- **Expected Behavior:** Preserve migration-before-app sequencing and enforce strictly additive/backwards-compatible migrations (expand-and-contract) so rolling upgrades never crash old pods.
- **Requirement Source:** ADR-0020
- **Related Components:** infrastructure/compose/docker-compose.yml; infrastructure/kubernetes/helm/officeflow/templates/migrations.yaml
- **Alternatives:** A) Run alembic upgrade head inside API startup (races across replicas!); B) Dedicated one-shot migration job prior to app startup.
- **Selected Decision:** Option B: Dedicated one-shot migration job.
- **Rationale:** Prevents concurrent DDL races when scaling API replicas.
- **Required Changes:** Ensure every new migration is backwards-compatible with default values for new columns.
- **Acceptance Criteria:** Migration job exits 0 before platform-api and ai-agent become healthy.
- **Verification Method:** Compose startup + Alembic roundtrip check.
- **Potential Regressions:** None.

### Q-202: How are container security hardening practices (non-root user, read-only rootfs, no exposed /metrics) maintained?

- **ID:** `Q-202`
- **Question:** How are container security hardening practices (non-root user, read-only rootfs, no exposed /metrics) maintained?
- **Current Behavior:** Helm templates configure NetworkPolicies, keep /metrics and /healthz off Ingress, and run non-root; Compose binds Postgres to 127.0.0.1 only.
- **Expected Behavior:** Keep /metrics protected by optional bearer metrics_token and off public ingress, bind internal ports to localhost in Compose, and run application containers as non-root.
- **Requirement Source:** ADR-0019; ADR-0020
- **Related Components:** infrastructure/compose/docker-compose.yml; infrastructure/kubernetes/helm/officeflow/; services/*/Dockerfile
- **Alternatives:** A) Expose Postgres 0.0.0.0 and /metrics publicly; B) Bind DB locally, keep /metrics off public ingress, enforce non-root.
- **Selected Decision:** Option B: Defense-in-depth container hardening.
- **Rationale:** Prevents accidental internet exposure of metrics, database ports, or root containers.
- **Required Changes:** Verify Compose and Dockerfiles maintain non-root user and localhost port bindings.
- **Acceptance Criteria:** docker compose config shows DB bound to 127.0.0.1 and Dockerfiles use non-root USER.
- **Verification Method:** Config review + Helm kubeconform check.
- **Potential Regressions:** None.

### Q-203: How are ephemeral tables (sessions, idempotency_keys, outbox_events, webhook_deliveries, email_messages, telegram_auth_replays) prevented from growing unboundedly?

- **ID:** `Q-203`
- **Question:** How are ephemeral tables (sessions, idempotency_keys, outbox_events, webhook_deliveries, email_messages, telegram_auth_replays) prevented from growing unboundedly?
- **Current Behavior:** core/jobs.py runs hourly outbox.retention and core.cleanup jobs pruning old delivered/expired rows.
- **Expected Behavior:** Keep automated hourly retention jobs with bounded batch deletes (avoiding long table locks) and add stale expired-invitation cleanup so PostgreSQL bloat stays flat over multi-year operation.
- **Requirement Source:** ADR-0009; D-019
- **Related Components:** services/platform-api/app/core/jobs.py
- **Alternatives:** A) Unbounded table growth; B) Bounded batch retention jobs scheduled hourly.
- **Selected Decision:** Option B: Bounded hourly retention cleanup.
- **Rationale:** Keeps disk usage and index scan times stable over years without manual DBA chores.
- **Required Changes:** Ensure core.cleanup also handles expired invitations cleanly while never deleting audit_events or financial records.
- **Acceptance Criteria:** Retention jobs prune expired sessions/deliveries and preserve audit_events 100%.
- **Verification Method:** test_scheduler.py / test_outbox.py.
- **Potential Regressions:** Accidentally pruning DEAD deliveries before admin review; outbox.retention must only prune DELIVERED rows (or DEAD only after long explicit retention).

### Q-204: How are Python and Node dependency vulnerabilities tracked continuously?

- **ID:** `Q-204`
- **Question:** How are Python and Node dependency vulnerabilities tracked continuously?
- **Current Behavior:** CI already runs pip-audit for platform-api & ai-agent and npm audit for apps/web.
- **Expected Behavior:** Keep pip-audit and npm audit active in CI and avoid introducing unnecessary heavy third-party packages during v1 reengineering.
- **Requirement Source:** ADR-0020
- **Related Components:** .github/workflows/platform.yml; ai.yml; web.yml
- **Alternatives:** A) Skip vulnerability scanning; B) Maintain pip-audit and npm audit CI gates with lean dependency trees.
- **Selected Decision:** Option B: Keep audit gates and minimal dependencies.
- **Rationale:** Zero new external packages are needed for Module SDK, Offboarding, Tax Adapters, or DR scripts.
- **Required Changes:** Ensure all new v1 code relies solely on existing vetted dependencies (FastAPI, SQLAlchemy, Pydantic, cryptography, zoneinfo, langchain-ollama).
- **Acceptance Criteria:** Zero new unvetted dependencies added; pip-audit and npm audit stay clean.
- **Verification Method:** CI audit steps.
- **Potential Regressions:** None.

### Q-205: How should platform-worker and platform-api handle SIGTERM graceful shutdown during deploys?

- **ID:** `Q-205`
- **Question:** How should platform-worker and platform-api handle SIGTERM graceful shutdown during deploys?
- **Current Behavior:** Uvicorn drains active HTTP requests on SIGTERM; platform-worker checks stop flag between loop iterations.
- **Expected Behavior:** Ensure platform-worker finishes its current claimed outbox/webhook batch cleanly before exiting on SIGTERM, and ai-agent closes its psycopg ConnectionPool cleanly in FastAPI lifespan.
- **Requirement Source:** ADR-0009; ADR-0024
- **Related Components:** services/platform-api/app/worker.py; services/ai-agent/app/main.py
- **Alternatives:** A) Hard SIGKILL mid-transaction; B) Cooperative SIGTERM drain + clean pool teardown.
- **Selected Decision:** Option B: Cooperative drain + clean pool close.
- **Rationale:** Prevents half-processed deliveries and orphaned DB sessions during rolling deploys.
- **Required Changes:** Verify worker stop signal handling and ai-agent lifespan shutdown close_pool().
- **Acceptance Criteria:** Graceful shutdown exits 0 with zero pool/thread warnings.
- **Verification Method:** Unit tests for worker loop stop & ai-agent lifespan.
- **Potential Regressions:** None.

### Q-206: What runbook steps are required if an operator must recover from a corrupted or compromised OFFICEFLOW_SECRETS_KEYS keyring?

- **ID:** `Q-206`
- **Question:** What runbook steps are required if an operator must recover from a corrupted or compromised OFFICEFLOW_SECRETS_KEYS keyring?
- **Current Behavior:** ADR-0012 documents normal rotation (prepend new key, run secrets.reencrypt, drop old key), which previously broke Google Calendar credentials (C-032).
- **Expected Behavior:** Update docs/operations.md with the verified zero-downtime key rotation procedure covering BOTH WebhookSubscription and CalendarConnection credentials, plus emergency revocation steps if a key leaks.
- **Requirement Source:** ADR-0012; ADR-0022; C-032
- **Related Components:** docs/operations.md; services/platform-api/app/core/jobs.py
- **Alternatives:** A) Undocumented ad-hoc recovery; B) Verified step-by-step key rotation & compromise runbook.
- **Selected Decision:** Option B: Tested runbook backed by automated rotation test.
- **Rationale:** Operators under incident pressure need exact, verified commands.
- **Required Changes:** Document rotation commands and verification queries in docs/operations.md after fixing C-032.
- **Acceptance Criteria:** Rotation test proves zero-downtime rollover across webhooks AND calendar connections.
- **Verification Method:** test_booking.py::test_secret_rotation_reencrypts_calendar_credentials.
- **Potential Regressions:** None.

### Q-207: How do we verify that all 36 mypy-ignored modules, ruff lints, OpenAPI contracts, Vitest, n8n pytest, and real-Ollama evals pass together as one coherent release gate?

- **ID:** `Q-207`
- **Question:** How do we verify that all 36 mypy-ignored modules, ruff lints, OpenAPI contracts, Vitest, n8n pytest, and real-Ollama evals pass together as one coherent release gate?
- **Current Behavior:** Baseline checks ran independently with 36 mypy ignores, fake-only AI evals, and no E2E in CI.
- **Expected Behavior:** Execute a unified final verification gate running: platform-api pytest + ruff + mypy + OpenAPI; ai-agent pytest + ruff + mypy + OpenAPI + REAL Ollama eval; automation/n8n pytest; apps/web vitest + eslint + tsc + build; backup/restore DR drill; and AST boundary checks.
- **Requirement Source:** audit/BASELINE_TEST_RESULTS.json; ADR-0025
- **Related Components:** All services, apps, automation, scripts
- **Alternatives:** A) Spot-check one service; B) Full cross-stack verification matrix with recorded exact commands and outputs.
- **Selected Decision:** Option B: Full cross-stack verification matrix.
- **Rationale:** Guarantees zero cross-layer regressions before declaring v1 production readiness.
- **Required Changes:** Run every verification command after Phase 1-4 implementations complete and update audit/CONTRADICTION_REGISTER.csv statuses to VERIFIED.
- **Acceptance Criteria:** Every suite passes with exit code 0 and real observed evidence.
- **Verification Method:** Full command matrix execution.
- **Potential Regressions:** None.

### Q-208: What explicit post-v1 items remain out of scope and must be transparently documented in the final release readiness verdict?

- **ID:** `Q-208`
- **Question:** What explicit post-v1 items remain out of scope and must be transparently documented in the final release readiness verdict?
- **Current Behavior:** docs/release-readiness.md lists live Google Calendar/Telegram/SMTP staging credentials, live K8s cluster install, SAML/OIDC SSO, live FX rates, and OpenTelemetry tracing.
- **Expected Behavior:** Maintain radical engineering honesty: anything not executed against a live external SaaS (real Google Calendar OAuth, real Telegram Bot token, live production SMTP, live K8s cluster install) must remain explicitly labeled 'Staging-Credentials-Pending' rather than falsely marked verified.
- **Requirement Source:** docs/release-readiness.md; System Rules
- **Related Components:** docs/release-readiness.md; audit/
- **Alternatives:** A) Mark untested external SaaS integrations as verified (dishonest!); B) Distinguish code+local-Ollama+DR verified vs external-SaaS-credential-pending transparently.
- **Selected Decision:** Option B: 100% transparent, evidence-backed release readiness verdict.
- **Rationale:** Builds real operational trust and prevents production surprises during customer onboarding.
- **Required Changes:** Update docs/release-readiness.md and final audit report strictly from observed test/drill outputs.
- **Acceptance Criteria:** Every 'VERIFIED' claim maps directly to an executed command/test output in the session.
- **Verification Method:** Audit cross-check against recorded command logs.
- **Potential Regressions:** None.

---
