# Architecture

Decisions and their reasons are in the [ADRs](adr/README.md), rules that must always hold in
[invariants.md](invariants.md); this document is the map.
Every diagram shows what is implemented.

## System context

```mermaid
flowchart LR
  U[Employees, managers,<br/>finance, admins] -->|browser| OF[OfficeFlow]
  TG[Telegram] <-->|bot webhook, Mini App| OF
  OF -->|SMTP| MAIL[Mail server]
  OF <-->|Calendar API / ICS| CAL[Google Calendar]
  OF -->|signed webhooks| EXT[Customer systems, n8n]
  N8N[n8n workflows] -->|API token| OF
  OF -->|HTTP| LLM[Local LLM and embeddings<br/>Ollama]
```

Google Calendar, Telegram and SMTP have working adapters plus local mocks; only the mocks have
been exercised (see `docs/release-readiness.md`).

## Containers

```mermaid
flowchart TB
  subgraph Browser
    WEB[Web app, React 19<br/>also Telegram Mini App view]
  end
  WEB -->|/api/v1/*| NGINX[web: nginx<br/>static files + reverse proxy]
  NGINX -->|/api/v1/ai, /api/v1/knowledge| AI[ai-agent<br/>FastAPI + LangGraph]
  NGINX -->|/api/v1/*| API[platform-api<br/>FastAPI modular monolith]
  AI -->|user's own session,<br/>every tool call re-authorized| API
  API --> PG[(PostgreSQL<br/>platform database)]
  WORKER[outbox-worker<br/>python -m app.worker] --> PG
  AI --> AIPG[(PostgreSQL + pgvector<br/>AI database)]
  AI --> LLM[Ollama or fake test model]
  WORKER -->|notifications, webhooks,<br/>Telegram, e-mail, calendar sync| EXTS[External services]
  N8N[n8n] -->|API token| API
  PROM[Prometheus] -.scrape.-> API & WORKER & AI
  GRAF[Grafana] --> PROM
```

| Container | Code | Owns | Scales by |
|---|---|---|---|
| web | `apps/web` | nothing (static) | replicas |
| platform-api | `services/platform-api` | platform database | replicas (stateless; sessions in DB) |
| outbox-worker | same code, `app.worker` | delivery state in the platform database | replicas (`FOR UPDATE SKIP LOCKED`) |
| ai-agent | `services/ai-agent` | AI database (knowledge, conversations, runs, actions) | replicas; model calls limited per replica |
| n8n | `automation/n8n` | its own workflow store | single instance |
| Prometheus, Grafana | `infrastructure/monitoring` | metrics | single instance |

## Service boundaries and data ownership

The platform is a **modular monolith**: one deployable, one database, modules as packages with
their own schema. The AI service is a **separate service** with its own database and **no
platform credentials**: it acts only with the requesting person's session (ADR-0017).

| Database / schema | Owner | Content |
|---|---|---|
| platform `identity` | core | users, sessions, API tokens, Telegram accounts |
| platform `core` | core | organizations, departments, memberships, role assignments, invitations, module configuration, notifications |
| platform `audit` | core | append-only audit events |
| platform `events` | events module | templates, events, participants, series, reminders, attendance, sessions |
| platform `booking` | booking module | resources, bookings, calendar connections, sync issues, mock calendars |
| platform `food` | food module | vendors, menus, sessions, order lines, shared items, fulfillment groups |
| platform `finance` | finance module | categories, budgets, approval policies and steps, expense requests, delegations, expense records |
| platform `integration` | core | outbox events and deliveries, scheduled jobs, idempotency keys, webhooks, e-mail, Telegram messages |
| AI `knowledge` | ai-agent | documents, versions, chunks with embeddings |
| AI `ai` | ai-agent | conversations, messages, runs, actions (proposals), tool calls, LangGraph checkpoints |

Modules never import each other. They ask each other through the contracts in `app/core/contracts.py`
and react to in-process domain events inside one transaction (ADR-0005, ADR-0026); a test enforces it. External consumers see only the HTTP API and outbox events.

## API contracts

- Platform: `packages/api-contracts/openapi.json` (generated, checked in CI with
  `make contracts-check`), served live at `/api/v1/docs`.
- AI service: `packages/api-contracts/ai-openapi.json`.
- The web app's TypeScript types are generated from both (`apps/web/src/api/*.d.ts`).
- Outbox event payloads are versioned (`payload_version`); webhook signatures in ADR-0010.
- Conventions (errors, idempotency, ETags, pagination, money): root `README.md`.

## Main execution sequences

### Booking with calendar sync (ADR-0005, ADR-0006, ADR-0014)

```mermaid
sequenceDiagram
  participant U as User
  participant A as platform-api
  participant DB as PostgreSQL
  participant W as outbox-worker
  participant C as Calendar provider
  U->>A: POST /bookings (Idempotency-Key)
  A->>DB: INSERT booking (exclusion constraint)<br/>+ outbox event, one transaction
  alt overlap
    DB-->>A: 23P01
    A-->>U: 409 booking_conflict
  else ok
    A-->>U: 201 (CONFIRMED or PENDING_EXTERNAL)
    W->>DB: claim delivery (SKIP LOCKED)
    W->>C: create calendar event
    alt provider down
      W->>DB: attempts+1, next_attempt_at = backoff
    else ok
      W->>DB: booking CONFIRMED / SYNCED
    end
  end
```

### AI-assisted event (ADR-0017)

```mermaid
sequenceDiagram
  participant U as User
  participant AI as ai-agent
  participant M as Model
  participant P as platform-api
  U->>AI: message
  AI->>P: my-access (cookie forwarded)
  AI->>M: extract intent (schema-validated)
  AI->>AI: retrieve authorized chunks
  AI->>P: list rooms, availability (read tools)
  AI-->>U: questions, or proposal + hash (nothing written)
  U->>AI: confirm(action id, hash)
  AI->>AI: PENDING -> CONFIRMED (atomic, owner, expiry)
  AI->>P: re-check availability, then draft event, booking,<br/>expense request, submit (Idempotency-Key per step)
  P-->>AI: results (platform enforces RBAC and approvals)
  AI-->>U: step-by-step outcome
```

### Expense approval (ADR-0007)

Submit resolves the policy for (category, amount) into ordered steps; each step names a role
(optionally the requester's department manager). Approve checks: caller is not the requester,
holds the step's role (or a delegation), and the step is current; the budget is checked under a
row lock at the final step. With reserve_pending enabled, submission also locks all matching
budgets in ID order. Approval replaces the estimate with the approved amount. Reject requires a comment and ends the request; only the requester
can revise it, which starts a new round.

## Deployment architecture

- **Local**: `make up` (Docker Compose, `infrastructure/compose/docker-compose.yml`) or local
  processes (root `README.md`).
- **Kubernetes**: Helm chart `infrastructure/kubernetes/helm/officeflow` (ADR-0020):
  Deployments for web, platform-api, worker, ai-agent and n8n; a migration Job (pre-install and
  pre-upgrade hook); Ingress with TLS; NetworkPolicies (default deny, explicit allow);
  non-root, read-only root filesystem, no capabilities. PostgreSQL is expected as a managed
  service or a separate chart; secrets come from existing Secrets. Values files for local,
  staging and production; production refuses the fake LLM, non-Secure cookies and Ingress
  without TLS.

The default Compose graph starts PostgreSQL, migrations, the API, worker and web.
The web proxy resolves the AI host on demand through Compose DNS. Helm supplies its own
routing configuration. Optional services do not own business transactions.

## AI agent architecture

LangGraph `StateGraph`: `understand -> answer | find_rooms | module_tool | plan`, and from
`module_tool` or `plan` to `confirm -> execute`; checkpointed in PostgreSQL. Only `understand` (intent extraction into a validated schema) and
`answer` call the model; rooms, prices, totals and availability always come from the platform.
`confirm` is an interrupt: the proposal is hashed and stored with a 30-minute expiry; only the
owner can confirm the exact hash, once. Tools are an allowlist of platform API calls, plus those that
enabled modules declare, made with the user's session; there is no generic HTTP, SQL, shell or file tool. Missing information
(time, head count, budget when one was requested) is asked for instead of guessed.

## Telegram

Core owns the transport and identity, business modules never see Telegram:

| Part of `services/platform-api/app` | Role |
|---|---|
| `core/telegram.py` | Trust in updates and Mini App sign-ins, linking, the delivery queue |
| `core/telegram_bot.py` | Private commands, menus, connecting a group; dispatch tables that channels fill |
| `core/telegram_callbacks.py` | What every button shares: person, organization, signature, single use |
| `channels/` | The bot screens of each module, registered in `channels/register.py` |
| `core/telegram_ai_*.py`, `telegram_ai_worker.py` | Optional [assistant in private chats](../infrastructure/compose/telegram-ai.md) |

## Optional bridges

`automation/finance-sheets` copies approved finance data to a workbook and `automation/catering` sends
submitted orders to a caterer. Both are separate processes that receive signed webhooks and read the
API with a scoped token; both providers are mocks. A
client for a cloud workbook exists and was never run against one.

## RAG architecture

```mermaid
flowchart LR
  UP[Upload TXT/MD/PDF/DOCX<br/>signature + size checks] --> EX[Extract text] --> CH[Heading-aware chunks<br/>1200 chars, overlap 150]
  CH --> EM[Embeddings<br/>model + dimension stored per chunk] --> ST[(pgvector)]
  Q[Question] --> FIL[SQL filter: organization, active version,<br/>visibility vs caller's roles and departments]
  ST --> FIL --> RANK[Cosine + full text,<br/>reciprocal rank fusion] --> GATE{Evidence gate}
  GATE -- weak --> ABS[Abstain, no model call]
  GATE -- ok --> GEN[Model: answer from sources only] --> CIT{Citations valid?}
  CIT -- no --> WH[Answer withheld]
  CIT -- yes --> ANS[Answer + cited snippets]
```

Authorization is applied in the SQL query that retrieves chunks, before ranking, so an
unauthorized chunk can never reach the model or the ranking.
