# OfficeFlow 1.0 — Architecture Decisions Summary

OfficeFlow preserves all 26 Architecture Decision Records in [`docs/adr/`](../../docs/adr/) and resolves the final release-candidate architectural contradictions across Core, Modules, Database, AI/RAG, Frontend, and Operations.

## Core ADR Index (0001–0026)

| ADR | Topic | Final Status in v1.0 |
|---|---|---|
| ADR-0001 | Modular monolith scope & architecture | Implemented & verified |
| ADR-0002 | Multi-tenant isolation | Implemented + enhanced with PostgreSQL RLS across 36 tables (Migration `0016`) |
| ADR-0003 | Cookie + CSRF authentication & sessions | Implemented + password change/reset, rate limiting, offboarding revocation |
| ADR-0004 | RBAC & department scoping | Implemented + dynamic module permission registration + last-admin guard |
| ADR-0005 | Transactional consistency & concurrency | Implemented + GiST exclusion, row locks, optimistic locking (`If-Match`), idempotency keys |
| ADR-0006 | Transactional outbox | Implemented + DLQ replay/discard, retention cleanup |
| ADR-0007 | Finance multi-stage approvals | Implemented + cost centers, projects, invoices, reconciliation, FX, tax snapshots |
| ADR-0008 | Corporate food ordering | Implemented + corporate canteen, dietary notes, CSV import, fee snapshots, offboarding handover |
| ADR-0009 | Background jobs & scheduler | Implemented + module-aware skipping, Prometheus job metrics |
| ADR-0010 | Outbound webhooks | Implemented + lock-free delivery, DNS-pinned SSRF guard, secret rotation |
| ADR-0011 | Organization API tokens | Implemented + scoped service accounts, rotation grace window, rate limiting |
| ADR-0012 | Secret encryption keyring | Implemented + AES-GCM + module `secret_reencryptors` (covers CalendarConnection & Email) |
| ADR-0013 | Recurring events | Implemented + DST wall-clock stability, `from_date` ("this & following"), exceptions |
| ADR-0014 | External calendar sync | Implemented (Mock + Google Calendar provider code); live Google credentials remain external |
| ADR-0015 | Telegram integration & Mini App | Implemented + dynamic module group event registration + localized bot/UI |
| ADR-0016 | n8n & Email integration | Implemented + bounded SMTP timeouts + in-flight deduplication across all webhook/DLQ flows |
| ADR-0017 | AI Assistant & RAG service | Implemented + dynamic module AI tools + genuine token streaming + async ingestion + HNSW |
| ADR-0018 | Web Frontend & Design System | Implemented + enterprise visual identity + dynamic manifest-driven `DynamicModulePage` + EN/UK parity |
| ADR-0019 | Observability | Implemented + Prometheus, Grafana, Alertmanager routing, W3C `traceparent`, GPU queue gauge |
| ADR-0020 | Deployment & CI | Implemented + Compose-first stack (`POSTGRES_PORT` configurable), strict mypy (0 ignores), Helm templates |
| ADR-0021 | Extensible Module SDK & Lifecycle | Implemented + `GET /api/v1/modules/manifest`, semver `depends_on_versions`, `health_check`, 2 custom plugins |
| ADR-0022 | Employee offboarding & RBAC hardening | Implemented + atomic cascade across Core, Events, Booking, Food, Finance, Telegram |
| ADR-0023 | Finance tax adapters & adjustments | Implemented + persisted tax snapshots + legal-verification guardrail (`403` on unverified filing) |
| ADR-0024 | Real local Ollama & RAG lifecycle | Implemented + 200-scenario eval on `qwen3:4b-instruct` + `mxbai-embed-large` (RTX 3050 4GB), async ingestion, HNSW |
| ADR-0025 | Compose-first DR & n8n hardening | Implemented + verified `backup`/`restore` drill post-0016/0003, n8n dedupe & timeouts |
| ADR-0026 | Module contracts & cross-schema foreign keys | Implemented & audited: zero cross-module peer imports; 5 composite cross-schema FKs intentionally retained for referential & tenant integrity; destructive table drop intentionally unsupported |

## Key Release-Candidate Architectural Resolutions
1. **ADR-0026 Rigorous Evaluation**: Retaining the 5 composite tenant-aware cross-schema FKs (`booking.bookings -> events.events`, `food.sessions -> events.events`, `food.sessions -> finance.categories/expense_requests`, `finance.expense_requests -> events.events`) is strictly superior to soft-ID strings inside a modular monolith because it guarantees zero orphaned cross-module references under concurrent mutations while `app/core/contracts.py` eliminates all peer Python coupling. Because of these FKs and audit retention requirements, OfficeFlow formally supports `DISABLED` and `ARCHIVED` lifecycles with full historical preservation, and explicitly documents that destructive physical table drops are unsupported.
2. **Manifest-Driven Frontend & AI Extensibility**: `GET /api/v1/modules/manifest` serves as the single source of truth for both `apps/web` (`DynamicModulePage` + sidebar extensions) and `services/ai-agent` (`discover_dynamic_tools`), proving that independent custom modules (`inventory_module`, `visitor_log_module`) integrate end-to-end across DB, API, UI, RBAC, Events, and AI with zero edits to Core.
3. **Single-Host Observability & Concurrency Sizing**: Keeping `platform-api` single-process with 2.0 vCPU / 1 GiB RAM and SQLAlchemy pool `15 + 25` avoids Prometheus multiprocess metric fragmentation while supporting 100-employee peak workloads cleanly within PostgreSQL's default 100 `max_connections`.
