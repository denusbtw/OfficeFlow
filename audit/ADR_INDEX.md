# OfficeFlow Architecture Decision Record (ADR) Index

All ADRs live under [`docs/adr/`](../docs/adr/). ADRs 0001–0020 document the baseline architecture; ADRs 0021–0025 codify the v1 production-readiness reengineering decisions.

| ADR | Title | Status | Scope | File |
|---|---|---|---|---|
| ADR-0001 | Slice 1 scope and architecture | Accepted | Platform core & modular monolith | [0001-slice-1-scope-and-architecture.md](../docs/adr/0001-slice-1-scope-and-architecture.md) |
| ADR-0002 | Tenant isolation | Accepted | Shared-DB composite org keys (RLS roadmap) | [0002-tenant-isolation.md](../docs/adr/0002-tenant-isolation.md) |
| ADR-0003 | Browser authentication | Accepted | Argon2id + HttpOnly session + double-submit CSRF | [0003-authentication.md](../docs/adr/0003-authentication.md) |
| ADR-0004 | Roles and scoped permissions | Accepted | 6 roles, org & dept scope (extended by ADR-0021/0022) | [0004-rbac.md](../docs/adr/0004-rbac.md) |
| ADR-0005 | Consistency, concurrency and cross-module effects | Accepted | Row locks, GiST exclusions, outbox cascades | [0005-consistency-and-concurrency.md](../docs/adr/0005-consistency-and-concurrency.md) |
| ADR-0006 | Transactional outbox on PostgreSQL | Accepted | `FOR UPDATE SKIP LOCKED` outbox & DLQ replay | [0006-transactional-outbox.md](../docs/adr/0006-transactional-outbox.md) |
| ADR-0007 | Finance requests and approval policies | Accepted | Multi-stage approvals, delegations, budgets (extended by ADR-0023) | [0007-finance-approvals.md](../docs/adr/0007-finance-approvals.md) |
| ADR-0008 | Food orders, shared items and vendor eligibility | Accepted | Hamilton allocation, fulfillment groups (fee snapshot fixed in v1) | [0008-food-orders.md](../docs/adr/0008-food-orders.md) |
| ADR-0009 | Background jobs in the worker process | Accepted | PostgreSQL-coordinated scheduler | [0009-background-jobs.md](../docs/adr/0009-background-jobs.md) |
| ADR-0010 | Outbound webhooks | Accepted | HMAC signing, SSRF checks, retries (extended by ADR-0025) | [0010-outbound-webhooks.md](../docs/adr/0010-outbound-webhooks.md) |
| ADR-0011 | Organization API tokens and service accounts | Accepted | `SERVICE` memberships, rate limit, rotation | [0011-api-tokens.md](../docs/adr/0011-api-tokens.md) |
| ADR-0012 | Encryption of stored integration secrets | Accepted | AES-256-GCM keyring + AAD (extended by ADR-0022) | [0012-secret-encryption.md](../docs/adr/0012-secret-encryption.md) |
| ADR-0013 | Recurring event series, attendance, agenda | Accepted | Recurring events, detached occurrences, attendance | [0013-recurring-events.md](../docs/adr/0013-recurring-events.md) |
| ADR-0014 | Booking calendar modes and synchronization | Accepted | `INTERNAL`, `MIRROR`, `EXTERNAL` calendar modes | [0014-calendar-sync.md](../docs/adr/0014-calendar-sync.md) |
| ADR-0015 | Telegram bot, account linking, Mini App sign-in | Accepted | Bot webhooks, link codes, Mini App auth | [0015-telegram.md](../docs/adr/0015-telegram.md) |
| ADR-0016 | n8n integration workflows and e-mail delivery | Accepted | SMTP delivery + 5 n8n JSON workflows (extended by ADR-0025) | [0016-n8n-and-email.md](../docs/adr/0016-n8n-and-email.md) |
| ADR-0017 | AI service (knowledge assistant + workplace agent) | Accepted | Separate `ai-agent`, pgvector RAG, LangGraph (extended by ADR-0024) | [0017-ai-service.md](../docs/adr/0017-ai-service.md) |
| ADR-0018 | Web frontend and Telegram Mini App | Accepted | React/Vite SPA + Mini App (extended by ADR-0021) | [0018-web-frontend.md](../docs/adr/0018-web-frontend.md) |
| ADR-0019 | Observability (metrics, logs, alerts, dashboards) | Accepted | JSON logs, Prometheus `/metrics`, Grafana dashboards | [0019-observability.md](../docs/adr/0019-observability.md) |
| ADR-0020 | Kubernetes deployment (Helm) and continuous integration | Accepted | Helm chart + GitHub Actions (re-prioritized by ADR-0025) | [0020-deployment-and-ci.md](../docs/adr/0020-deployment-and-ci.md) |
| **ADR-0021** | **Extensible Module SDK and Lifecycle** | **Proposed / Active** | Plug-and-play module SDK, lifecycle hooks, manifest, boundary enforcement | [0021-extensible-module-sdk-and-lifecycle.md](../docs/adr/0021-extensible-module-sdk-and-lifecycle.md) |
| **ADR-0022** | **Employee Offboarding and RBAC Hardening** | **Proposed / Active** | Atomic offboarding workflow, last-admin guard fix, full secret rotation | [0022-employee-offboarding-and-rbac-hardening.md](../docs/adr/0022-employee-offboarding-and-rbac-hardening.md) |
| **ADR-0023** | **Finance Tax Adapters and Post-Completion Adjustments** | **Proposed / Active** | Jurisdiction VAT/tax adapters, append-only adjustments, variance reports | [0023-finance-tax-adapters-and-adjustments.md](../docs/adr/0023-finance-tax-adapters-and-adjustments.md) |
| **ADR-0024** | **Real Local LLM (Ollama) and RAG Lifecycle** | **Proposed / Active** | Qwen3 non-thinking JSON, mxbai-embed-large 1024d, pool teardown, soft-archive | [0024-real-local-llm-ollama-and-rag-lifecycle.md](../docs/adr/0024-real-local-llm-ollama-and-rag-lifecycle.md) |
| **ADR-0025** | **Compose-First Deployment, DR Drills, and n8n Hardening** | **Proposed / Active** | Compose-first ops, automated backup/restore drill, lease webhooks, async n8n ack | [0025-compose-first-dr-and-n8n-hardening.md](../docs/adr/0025-compose-first-dr-and-n8n-hardening.md) |
