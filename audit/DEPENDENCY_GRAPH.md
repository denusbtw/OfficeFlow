# OfficeFlow Dependency Graph & Coupling Audit (As-Is Baseline)

**Baseline Commit:** `cb59e7813165b5b5b93f422aae2f6a71c83a42c8`

This document maps service-level, module-level, and database-schema dependencies in the baseline repository and highlights every verified boundary violation that undermines modularity, plug-and-play extensibility, or independent module evolution.

---

## 1. Service & Infrastructure Dependency Graph

```mermaid
flowchart LR
    Browser["Web SPA + Telegram Mini App<br/>(apps/web, React/TS)"] -->|HTTPS /api/v1/*| API["platform-api<br/>(FastAPI, Modular Monolith)"]
    Browser -->|HTTPS /ai/v1/*| AI["ai-agent<br/>(FastAPI + LangGraph)"]
    Telegram["Telegram Bot API"] -->|Webhook /api/v1/telegram/webhook| API

    API -->|SQLAlchemy / psycopg| PG_MAIN[("PostgreSQL: officeflow<br/>identity, core, audit, integration,<br/>events, booking, food, finance")]
    Worker["platform-worker<br/>(Outbox + Scheduler)"] -->|SKIP LOCKED| PG_MAIN
    Worker -->|HTTP POST HMAC| Webhooks["External Receivers & n8n"]
    Worker -->|SMTP| SMTP["SMTP Server"]
    Worker -->|Bot API| Telegram
    Worker -->|Google API| GCal["Google Calendar"]

    AI -->|SQLAlchemy + pgvector + LangGraph| PG_AI[("PostgreSQL: officeflow_ai<br/>knowledge, ai, public(checkpoints)")]
    AI -->|Session-forwarded HTTP /api/v1/*| API
    AI -->|HTTP /api/chat & /api/embed| Ollama["Ollama Local LLM<br/>(qwen3:4b-instruct,<br/>mxbai-embed-large)"]

    N8N["n8n Workflows (5)"] -->|API Token HTTP /api/v1/*| API
    N8N -->|SQL| PG_N8N[("PostgreSQL: n8n")]

    Prom["Prometheus"] -->|Scrape /metrics| API
    Prom -->|Scrape /metrics| Worker
    Prom -->|Scrape /metrics| AI
    Graf["Grafana"] -->|PromQL| Prom
```

---

## 2. Platform-API Internal Module & Schema Dependency Graph

```mermaid
flowchart TD
    Core["app/core/*<br/>(identity, core, audit, integration)"]
    Events["app/modules/events/*<br/>(schema: events)"]
    Booking["app/modules/booking/*<br/>(schema: booking)"]
    Food["app/modules/food/*<br/>(schema: food)"]
    Finance["app/modules/finance/*<br/>(schema: finance)"]

    Events --> Core
    Booking --> Core
    Food --> Core
    Finance --> Core

    Booking -. "service import (booking/service.py:156) +<br/>cross-schema FK booking.bookings -> events.events" .-> Events
    Finance -. "service import (finance/service.py:559) +<br/>cross-schema FK finance.expense_requests -> events.events" .-> Events
    Food -. "service import (food/service.py:275) +<br/>cross-schema FK food.sessions -> events.events" .-> Events

    Food ==>|"VIOLATION: private fn + ORM import<br/>food/service.py:247,799,800,896,897<br/>+ cross-schema FK food.sessions -> finance.expense_requests"| Finance
    Core ==>|"VIOLATION: raw SQL into booking schema<br/>core/observability.py:112"| Booking
    Core ==>|"VIOLATION: hardcoded module permissions & events<br/>core/permissions.py:16-39, core/telegram.py:627"| Events
    Core ==>|"VIOLATION: secrets.reencrypt omits booking<br/>core/jobs.py:92-113 vs booking/calendar_admin.py:98"| Booking
```

---

## 3. Verified Dependency & Coupling Violation Register

| # | Violation Type | Source File & Line | Target | Concrete Evidence & Impact |
|---|---|---|---|---|
| V-01 | **Cross-module ORM & private helper import** | `services/platform-api/app/modules/food/service.py:247, 799-800, 896-897` | `app.modules.finance` (`_category`, `_cancel`, `ExpenseRequest`, `RequestCreate`) | Food directly queries and row-locks `finance.ExpenseRequest` (`db.get(ExpenseRequest, ..., with_for_update=True)`) and calls Finance private functions `_category()` and `_cancel()`. Disabling or refactoring Finance internals directly breaks Food. |
| V-02 | **Core-to-module raw SQL leak** | `services/platform-api/app/core/observability.py:112` | `booking.calendar_sync_issues` | Core metrics collector executes hardcoded `SELECT count(*) FROM booking.calendar_sync_issues WHERE status = 'OPEN'`. Core breaks or errors if `booking` schema/module is removed or replaced; custom modules cannot contribute metrics. |
| V-03 | **Cross-schema domain Foreign Keys** | `booking/models.py:88-92`, `finance/models.py` (`event_id`), `food/models.py:149` (`finance.expense_requests.id`) | `events.events`, `finance.expense_requests` | Domain modules hold hard PostgreSQL FKs across peer domain schemas (`booking -> events`, `finance -> events`, `food -> events`, `food -> finance`). Prevents independent module uninstall/migration or clean schema extraction. |
| V-04 | **Direct peer module service imports** | `booking/service.py:156`, `finance/service.py:559`, `food/service.py:275` | `app.modules.events.service` | Peer modules import `events.service` directly inside function bodies to validate event references instead of using a Core-provided domain reference / contract registry. |
| V-05 | **Hardcoded module permissions in Core enum** | `services/platform-api/app/core/permissions.py:16-39` | `events`, `booking`, `food`, `finance`, `knowledge` | All module permissions are hardcoded into `class Perm(StrEnum)` and `ROLE_PERMISSIONS` inside `app/core/permissions.py`. Adding a new module (e.g., `inventory`) requires editing Core source files. |
| V-06 | **Hardcoded module business events in Core Telegram** | `services/platform-api/app/core/telegram.py:627` | `events.event_published`, `events.event_cancelled` | `DEFAULT_GROUP_EVENTS` hardcodes `events.*` event names inside Core Telegram routing instead of reading module-declared default notification events. |
| V-07 | **Incomplete secret rotation coupling** | `services/platform-api/app/core/jobs.py:92-113` | `booking/calendar_admin.py:98` (`CalendarConnection.credentials`) | Core `reencrypt_secrets` hardcodes `WebhookSubscription` only and has no registry for module-owned encrypted fields. Rotating `OFFICEFLOW_SECRETS_KEYS` corrupts/breaks Google Calendar connections once the old key is retired. |
| V-08 | **Hardcoded AI tool catalog** | `services/ai-agent/app/tools/catalog.py:63-263` | Fixed `/api/v1/events`, `/resources`, `/food`, `/finance` routes | AI tools are statically declared in `TOOLS: dict[str, Tool]`. New platform modules cannot advertise read/write tools dynamically or be discovered via a module manifest/contract. |
| V-09 | **Hardcoded frontend routes & navigation** | `apps/web/src/App.tsx:62-75`, `apps/web/src/layout/AppShell.tsx:15-23` | `events`, `booking`, `food`, `finance` | Sidebar nav items and `<ModuleRoute>` entries are hardcoded in React source. Enabling a new backend module (e.g., `inventory`) does not surface navigation or routes unless frontend code is manually updated or driven by a module manifest. |
| V-10 | **Central ORM registration coupling** | `services/platform-api/app/db_models.py:11-14` | `booking`, `events`, `finance`, `food` models | `db_models.py` statically imports all four modules' `models.py` for Alembic autogenerate instead of discovering models from registered `ModuleSpec` entries. |

---

## 4. Schema Ownership Summary (As-Is)

| PostgreSQL Database | Schema | Owner Component | Tables | Cross-Schema Incoming FKs |
|---|---|---|---:|---|
| `officeflow` | `identity` | `platform-api/core` | 7 (`users`, `sessions`, `api_tokens`, `api_token_usage`, `telegram_accounts`, `telegram_link_codes`, `telegram_auth_replays`) | Referenced by `core`, `events`, `booking`, `food`, `finance` (acceptable kernel dependency) |
| `officeflow` | `core` | `platform-api/core` | 8 (`organizations`, `departments`, `memberships`, `role_assignments`, `invitations`, `module_configurations`, `idempotency_keys`, `notifications`) | Referenced by all domain modules (acceptable kernel dependency) |
| `officeflow` | `audit` | `platform-api/core` | 1 (`audit_events`) | None (append-only log) |
| `officeflow` | `integration` | `platform-api/core` | 9 (`outbox_events`, `outbox_deliveries`, `scheduled_jobs`, `webhook_subscriptions`, `webhook_deliveries`, `email_messages`, `telegram_updates`, `telegram_destinations`, `telegram_messages`) | None |
| `officeflow` | `events` | `modules/events` | 6 (`event_templates`, `events`, `event_participants`, `event_series`, `event_attendance`, `event_sessions`) | **Incoming FKs from `booking`, `food`, `finance`** (coupling smell) |
| `officeflow` | `booking` | `modules/booking` | 6 (`resources`, `bookings`, `calendar_connections`, `calendar_sync_issues`, `calendar_sync_state`, `calendar_freebusy_cache`) | **Raw SQL read from `core/observability.py`** (violation) |
| `officeflow` | `food` | `modules/food` | 8 (`vendors`, `menu_items`, `sessions`, `session_vendors`, `order_lines`, `shared_items`, `shared_item_shares`, `fulfillment_groups`) | None |
| `officeflow` | `finance` | `modules/finance` | 8 (`categories`, `approval_policies`, `approval_policy_steps`, `budgets`, `expense_requests`, `approval_steps`, `delegations`, `expense_records`) | **Incoming FK + direct ORM write from `food`** (violation) |
| `officeflow_ai` | `knowledge` | `services/ai-agent` | 3 (`documents`, `document_versions`, `chunks`) | None (isolated DB) |
| `officeflow_ai` | `ai` | `services/ai-agent` | 5 (`conversations`, `messages`, `runs`, `actions`, `tool_calls`) | None (isolated DB) |
| `officeflow_ai` | `public` | `langgraph-checkpoint-postgres` | LangGraph checkpoint tables | None (managed by checkpointer) |
