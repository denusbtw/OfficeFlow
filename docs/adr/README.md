# Architecture decisions

A record describes the decision at its date; later records refine earlier ones. The current system is
described in [architecture.md](../architecture.md). Number 0027 was never used. "Slice" in the early
records means a step of the original build order. Ids such as `D-027` are explained in
[audit/README.md](../../audit/README.md).

| Record | Subject |
|---|---|
| [0001](0001-slice-1-scope-and-architecture.md) | Slice 1 scope and architecture |
| [0002](0002-tenant-isolation.md) | Tenant isolation |
| [0003](0003-authentication.md) | Browser authentication |
| [0004](0004-rbac.md) | Roles and scoped permissions |
| [0005](0005-consistency-and-concurrency.md) | Consistency, concurrency and cross-module effects |
| [0006](0006-transactional-outbox.md) | Transactional outbox on PostgreSQL |
| [0007](0007-finance-approvals.md) | Finance requests and approval policies |
| [0008](0008-food-orders.md) | Food orders, shared items and vendor eligibility |
| [0009](0009-background-jobs.md) | Background jobs in the worker process |
| [0010](0010-outbound-webhooks.md) | Outbound webhooks |
| [0011](0011-api-tokens.md) | Organization API tokens and service accounts |
| [0012](0012-secret-encryption.md) | Encryption of stored integration secrets |
| [0013](0013-recurring-events.md) | Recurring event series, attendance, agenda |
| [0014](0014-calendar-sync.md) | Booking calendar modes and synchronization |
| [0015](0015-telegram.md) | Telegram bot, account linking, Mini App sign-in |
| [0016](0016-n8n-and-email.md) | n8n integration workflows and e-mail delivery |
| [0017](0017-ai-service.md) | AI service (knowledge assistant + workplace agent) |
| [0018](0018-web-frontend.md) | Web frontend and Telegram Mini App |
| [0019](0019-observability.md) | Observability (metrics, logs, alerts, dashboards) |
| [0020](0020-deployment-and-ci.md) | Kubernetes deployment (Helm) and continuous integration |
| [0021](0021-extensible-module-sdk-and-lifecycle.md) | Extensible Module SDK and Lifecycle |
| [0022](0022-employee-offboarding-and-rbac-hardening.md) | Employee Offboarding and RBAC Hardening |
| [0023](0023-finance-tax-adapters-and-adjustments.md) | Finance Tax Adapters and Post-Completion Adjustments |
| [0024](0024-real-local-llm-ollama-and-rag-lifecycle.md) | Real Local LLM (Ollama) and RAG Lifecycle |
| [0025](0025-compose-first-dr-and-n8n-hardening.md) | Compose-First Deployment, DR Drills, and n8n Hardening |
| [0026](0026-module-contracts-and-foreign-keys.md) | Module contracts in core, foreign keys between module schemas kept |
| [0028](0028-outlook-calendar-review.md) | Outlook calendar adapter: restricted review candidate |
