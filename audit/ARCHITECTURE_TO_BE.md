# OfficeFlow Target Architecture (To-Be)

**Baseline Commit:** `cb59e7813165b5b5b93f422aae2f6a71c83a42c8`  
**Target Scale:** ~100 employees per organization (single company or multi-org deployment up to ~1,000 concurrent users), self-hosted on a single Linux/Windows host or compact VM with optional 4–8 GB local GPU (Ollama), with clean architectural runway for multi-tenant SaaS.

---

## 1. Guiding Principle: Minimal-Sufficient Production Architecture

Rather than introducing operational sprawl (microservices, Kafka, Redis, Elasticsearch, mandatory Kubernetes), the To-Be architecture **doubles down on the proven two-service core + PostgreSQL 16/pgvector** while eliminating every verified coupling violation, security gap, and runtime defect.

```mermaid
flowchart TB
    subgraph Client["Clients"]
        Web["Web SPA + Telegram Mini App<br/>(Manifest-Driven Navigation + Complete EN/UK i18n)"]
    end

    subgraph Platform["platform-api (Modular Monolith + Extensible Module SDK)"]
        Core["Core Kernel<br/>Auth/RBAC/Offboarding • Module SDK & Manifest •<br/>Secret Rotation Registry • Metric Hook Registry •<br/>Transactional Outbox • Domain Reference Facade"]
        ModEvents["Module: events"]
        ModBooking["Module: booking"]
        ModFood["Module: food"]
        ModFinance["Module: finance (+ Tax Adapters & Adjustments)"]
        ModCustom["Custom Module Example: inventory<br/>(Zero Core Edits Required)"]
        Core --- ModEvents
        Core --- ModBooking
        Core --- ModFood
        Core --- ModFinance
        Core --- ModCustom
    end

    subgraph Worker["platform-worker"]
        OutboxLoop["Outbox + Lease-Based Webhook Dispatcher<br/>(No DB Lock Across HTTP)"]
        Sched["Scheduler (Deadlines, Secret Rotation, Retention, Offboard Cleanup)"]
    end

    subgraph AISvc["ai-agent (Separate AI & RAG Service)"]
        RAG["ACL-Prefiltered Hybrid RAG<br/>(mxbai-embed-large 1024d + FTS + Soft Archive)"]
        Agent["LangGraph Planner + Human Confirmation<br/>(Clean Pool Lifespan + Qwen3 Non-Thinking JSON)"]
        Tools["Allowlisted + Manifest-Aware Tool Catalog"]
    end

    subgraph Data["PostgreSQL 16 + pgvector (Automated DR Backup/Restore)"]
        DBMain[("officeflow DB<br/>(identity, core, audit, integration, domain schemas)")]
        DBAI[("officeflow_ai DB<br/>(knowledge, ai, checkpoints)")]
    end

    subgraph LocalAI["Local LLM Runtime"]
        Ollama["Ollama<br/>qwen3:4b-instruct + mxbai-embed-large:latest"]
    end

    subgraph Optional["Optional Profiles"]
        N8N["n8n (Async 202 Ack + Idempotent Delivery)"]
        Obs["Prometheus + Alertmanager + Grafana"]
    end

    Web --> Platform
    Web --> AISvc
    Platform --> DBMain
    Worker --> DBMain
    AISvc --> DBAI
    AISvc -->|Caller Session HTTP| Platform
    AISvc --> Ollama
    Worker -.->|HMAC Webhook| N8N
    Obs -.-> Platform
    Obs -.-> Worker
    Obs -.-> AISvc
```

---

## 2. Explicit Architectural Decision Comparisons

### 2.1 Modular Monolith + Separate AI Service vs. Full Microservices

| Dimension | Option A: Modular Monolith (`platform-api`) + Separate `ai-agent` (**Selected**) | Option B: Microservices (1 service per domain: Identity, Events, Booking, Food, Finance, AI) |
|---|---|---|
| Transactional integrity | Single PostgreSQL transaction spans domain mutation + audit + outbox (`INV-REL-01`); zero distributed saga overhead for intra-org workflows | Requires 2PC or complex distributed sagas across 5+ databases for simple event-booking-finance flows |
| Deployment footprint (~100 staff) | 3 app containers (`platform-api`, `platform-worker`, `ai-agent`) + `web` + `postgres` (~1.5 GB RAM excl. Ollama) | 8–12 services + API gateway + service discovery + tracing mandatory (~6+ GB RAM) |
| Failure & security isolation | Heavy/unpredictable LLM runtime (`ai-agent`) isolated in its own process and DB (`officeflow_ai` role cannot connect to `officeflow`) | Maximum isolation, but unnecessary blast-radius partitioning for 100-employee internal ops |
| Extensibility | Enforced via Module SDK (ADR-0021): dynamic permissions, lifecycle hooks, metric hooks, secret-rotation hooks, manifest-driven UI & AI tools | High boilerplate per new module (new repo/CI/image/Helm/DB per module) |
| **Verdict** | **Wins decisively** — delivers strict module boundaries inside `platform-api` while isolating the GPU/LLM boundary in `ai-agent`. | Over-engineered for target scale; slows iteration and multiplies failure modes. |

### 2.2 Compose-First vs. Kubernetes-First Deployment

| Dimension | Option A: Compose-First Primary + Optional Helm (`ADR-0025`) (**Selected**) | Option B: Kubernetes-First Only |
|---|---|---|
| Target company ops maturity (~100 employees) | Single-host / VM Docker Compose with systemd/cron automated `pg_dump` + verified restore drill (`RPO <= 24h`, `RTO <= 15m`) | Requires managed K8s cluster, ingress controller, cert-manager, external DB operator, on-call SRE |
| Local GPU / Ollama integration | Trivial host/container Ollama access over Compose network | GPU node scheduling, device plugins, PVC affinity complexity |
| Enterprise upgrade path | Existing Helm chart retained and kept valid via CI (`helm lint`/`kubeconform`) for multi-org staging/cloud deployments | Locks small teams out of simple self-hosting |
| **Verdict** | **Wins decisively** — Compose-first matches the ~100-employee self-hosted reality; Helm remains the documented enterprise scale-out path. | Premature infrastructure complexity without verified cluster ops. |

### 2.3 Optional n8n vs. Embedded Worker

| Dimension | Option A: Embedded `platform-worker` for Core Reliability + Optional n8n Profile (**Selected**) | Option B: n8n Required for Core Workflows | Option C: Remove n8n Completely |
|---|---|---|---|
| Core domain reliability | Core notifications, deadlines, outbox, email, Telegram, calendar sync run in `platform-worker` with zero n8n dependency | Core notifications break if n8n fails or hits Sustainable Use License limits | Works, but forces code deploys for bespoke customer webhook/chat glue |
| Timeout & idempotency safety | Hardened n8n workflows return `202 Accepted` immediately after HMAC + delivery-ID dedup (`ADR-0025`), eliminating 5s vs 68s duplicate bursts | Vulnerable to workflow pauses & sync timeout loops | No visual low-code customization for office admins |
| **Verdict** | **Wins decisively** — core platform is 100% functional with n8n off; n8n acts as an optional, hardened, idempotent automation edge. | Single point of failure + licensing risk (`docs/n8n-licensing.md`). | Sacrifices easy third-party integration customization. |

### 2.4 PostgreSQL 16 + `pgvector` vs. Adding Redis + Kafka + Elasticsearch

| Dimension | Option A: Single Engine PostgreSQL 16 + `pgvector` (**Selected**) | Option B: PostgreSQL + Redis + Kafka + Elasticsearch |
|---|---|---|
| Concurrency & locking | GiST exclusion constraints (`ex_bookings_no_overlap`), `FOR UPDATE SKIP LOCKED` outbox queue, lease-based webhook claims, DB-backed rate limits | Spreads state across 4 engines with cross-system inconsistency windows |
| Search & RAG (<50k chunks) | `pgvector` cosine distance + PostgreSQL `TSVECTOR` GIN + RRF fusion in one transactional query with pre-filter ACLs (`visible_documents`) | Requires CDC sync pipeline to keep Elasticsearch ACLs consistent with Postgres (high ACL-leak risk!) |
| Backup & Disaster Recovery | Single atomic `pg_dump -Fc` per database (`officeflow`, `officeflow_ai`); verified point-in-time recovery | Coordinated multi-store snapshots; complex DR testing |
| Performance headroom | Verified 95–166 req/s on 4 vCPU, p95 4.8–8.8 ms sequential, 50 concurrent bookings -> 1 winner (`docs/implementation-status.md`) | Unnecessary throughput ceiling for ~100–1,000 employees |
| **Verdict** | **Wins decisively** — PostgreSQL 16 + `pgvector` eliminates 3 entire infrastructure failure domains while preserving transactional ACL & outbox guarantees. | Massive operational tax with negative security/consistency ROI at target scale. |

---

## 3. Key Target Enhancements (Phase 1–5 Roadmap)

1. **Extensible Module SDK & Decoupling (`ADR-0021`):**
   - `ModuleSpec` adds `lifecycle` hooks (`on_enable`, `on_disable`), `metric_providers`, `secret_rotators`, `ui_manifest`, `ai_tools`, and dynamic permission registration.
   - Eliminate all cross-module private/ORM imports (`food -> finance` replaced by Finance public facade; `core/observability -> booking` replaced by metric hook registry).
   - Prove plug-and-play extensibility by adding a reference custom module (`inventory` — office asset/equipment inventory) with **zero modifications to `app/core/*`**.
2. **Atomic Offboarding & RBAC Hardening (`ADR-0022`):**
   - Fix `_admin_count()` to enforce `department_id IS NULL` and forbid department-scoped `ORG_ADMIN`.
   - Implement atomic `POST /organizations/current/members/{id}/offboard` (revokes sessions, API tokens, Telegram links, emits `core.member_offboarded` to reassign/escalate finance approvals, cancel future bookings, and drop open food orders).
   - Register `booking.CalendarConnection.credentials` in `secrets.reencrypt`.
3. **Finance Tax Adapters, Adjustments & Variance (`ADR-0023`):**
   - Add jurisdiction tax adapters (`NONE`, `UA_VAT_20`, `EU_VAT`, `US_SALES_TAX`) storing `net_amount_minor`, `tax_amount_minor`, `tax_rate_bps`.
   - Add append-only `ExpenseAdjustment` (`REFUND`, `CORRECTION`, `TAX_ADJUSTMENT`) for post-`COMPLETED` reconciliation.
   - Add `/finance/reports/variance` and Finance Admin UI tabs (policies, categories, delegations, variance).
4. **Food Fee Snapshotting:**
   - Freeze `delivery_fee_minor` and `min_order_minor` onto `SessionVendor`/`FulfillmentGroup` so vendor edits never retroactively mutate open/locked sessions.
5. **Real Local Ollama & RAG Hardening (`ADR-0024`):**
   - Configure `qwen3:4b-instruct` (thinking disabled / defensive `<think>` stripping + JSON retry) and `mxbai-embed-large:latest` (1024d).
   - Close `psycopg_pool.ConnectionPool` cleanly on FastAPI lifespan / CLI exit.
   - Implement soft-archive document deletion (`ARCHIVED`) preserving historical citation integrity, and execute real-Ollama evaluation suite.
6. **Automation, Frontend, CI & DR Hardening (`ADR-0025`):**
   - Decouple webhook HTTP sends from PostgreSQL `FOR UPDATE` locks via lease timestamps.
   - Refactor n8n webhook workflows to fast `202 Accepted` async ack + delivery-ID deduplication.
   - Complete Ukrainian i18n parity, manifest-driven frontend navigation, automated `backup_restore_drill` script, mypy burn-down, and CI E2E workflow.
