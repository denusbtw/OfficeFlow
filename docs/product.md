# Product

## Release boundary

Four standard modules cover events, booking, catering and finance. Administrative
requests are limited to domain workflows such as expense and booking approvals.
Activity, notifications and integrations support operational communication. Neither
a general employee ticket queue nor a staff messaging product is specified for 1.0.

## Vision

OfficeFlow automates the internal coordination work of a small or medium company (10 to 100
people, no hard limit): events, room and equipment booking, group food orders, expense requests
and approvals, notifications, and questions about internal policies. It replaces chasing people
in chats and spreadsheets with workflows that are auditable and keep a human in charge of every
decision that costs money or exceeds someone's authority.

AI is one capability among others, not the engine. Every business rule lives in the platform and
applies equally to the web app, the Telegram bot, n8n workflows, API tokens and the AI agent.

There is no production customer. All data is synthetic (`data/README.md`); nothing in this
repository is evidence of adoption or savings.

## Target users

| Role (`app/core/permissions.py`) | Typical person | Main jobs |
|---|---|---|
| `employee` | everyone | answer invitations, book rooms, order lunch, file expenses, ask the assistant |
| `event_organizer` | HR, people team | plan events from templates, invite departments, publish, upload policies |
| `office_manager` | office or admin manager | manage rooms and equipment, vendors and menus, run group orders |
| `department_manager` (scoped to a department) | team lead | approve department events and expenses, see department events |
| `finance_approver` | finance | approve expenses, manage budgets and approval policies, reports |
| `org_admin` | owner or administrator | organization settings, people and roles, modules, integrations |

Departments belong to an organization; one person can have several roles. Nothing assumes the
company has an HR department, an office, a canteen or meal benefits: every module can be off.

## Business processes

### AS-IS (assumed, typical for the segment; not measured at a real company)

- An event is announced in a chat; the organizer counts replies by hand, books the room in a
  separate calendar and asks finance for money by e-mail.
- Rooms are double-booked because the calendar is checked, then booked, by different people.
- Lunch orders are collected in a spreadsheet; someone totals per restaurant and splits shared
  items by hand; latecomers are added after the order was placed.
- Expense approval runs through e-mail threads; nobody can tell who must approve next or whether
  the budget still covers it.
- Policies live in documents that few people find.

### TO-BE (implemented)

```mermaid
flowchart LR
  T[Template] --> D[Draft event] --> R{Needs approval?}
  R -- yes --> A[Approvers] --> P[Approved] --> S[Scheduled]
  R -- no --> S
  D --> B[Room booking<br/>conflicts impossible]
  D --> F[Expense request<br/>policy-driven steps]
  S --> I[Invitations<br/>by person or department] --> V[RSVP with capacity]
  S --> L[Optional food session] --> C[Per-vendor consolidation]
  S --> X[Start -> Complete -> summary]
```

- **Events**: templates decide which capabilities an event has (RSVP, room, food, budget,
  approval). Lifecycle `DRAFT -> PENDING_APPROVAL -> APPROVED -> SCHEDULED -> ACTIVE ->
  COMPLETED`, with `REJECTED -> DRAFT` (revise) and `CANCELLED` from any open state
  (`app/modules/events/state.py`); recurring series with exceptions.
- **Booking**: availability search; overlaps rejected by the database; cancellation and
  rescheduling; optional calendar sync where a failure leaves the booking visibly
  `PENDING_EXTERNAL` instead of pretending it succeeded.
- **Food**: sessions with or without an event; one or several vendors; company, employee or
  mixed funding with an allowance; shared items split between named colleagues; a deadline after
  which orders are locked; per-vendor consolidation and a summary.
- **Finance**: categories, budgets with limits, approval policies with ordered steps by role
  and amount threshold; nobody approves their own request or out of turn; rejection needs a
  comment and stops everything downstream; revise and resubmit.
- **Automation**: every business event goes through a transactional outbox to in-app
  notifications, e-mail, Telegram, signed webhooks and n8n, with retries and visible failures.
- **AI**: a knowledge assistant answering from authorized documents with citations, and an agent
  that drafts events, bookings, food sessions and expenses and executes them only after the user
  confirms the exact proposal, with the user's own permissions.

## Scope and exclusions

In scope and implemented: everything above, the web app (including a Telegram Mini App view),
Telegram bot backend, e-mail over SMTP, Google Calendar adapter and a mock calendar provider,
n8n workflows, Docker Compose, Helm chart, observability, CI workflows.

Out of scope (deliberately): payments or payroll, procurement, real vendor ordering APIs,
single sign-on (SAML/OIDC), tenant-defined custom roles (roles are code, ADR-0004), native mobile
apps, multi-currency conversion within one organization, OCR of scanned documents.

Implemented but not verified against the real service: Google Calendar, Telegram, SMTP to a real
provider, a real local LLM (Ollama). See `docs/release-readiness.md`.

## User stories and acceptance criteria

Each story's acceptance is checked by the named automated test.

| # | Story | Acceptance (verified by) |
|---|---|---|
| 1 | As an HR organizer I create a corporate event from a template, with a room and a budget, so that approvals and booking happen in one flow. | Event pending approval with one booking and one expense request; only approvers can approve; after publish, invitees can RSVP (E2E A) |
| 2 | As a team lead I set up a department meeting without food or budget. | No food or finance objects exist; other departments cannot see it (E2E B) |
| 3 | As an office manager I run a group lunch unrelated to any event. | Shared items, allowance split, deadline lock, per-vendor totals add up (E2E C) |
| 4 | As an employee I book a room and am told immediately if someone was faster. | Exactly one of concurrent overlapping bookings succeeds (E2E D, platform tests) |
| 5 | As a finance approver I reject a request and trust that nothing proceeds on it. | No further approval, no expense record, budget unchanged (E2E E) |
| 6 | As an organizer I ask the assistant to organize a team building, review the plan, and confirm it. | Nothing exists before confirmation; the event and expense still need human approval (E2E F) |
| 7 | As an administrator I switch off modules we do not use. | UI and API both refuse the module; data survives re-enabling (E2E G) |
| 8 | As a company I never see another company's data. | 404 for foreign ids on every module, AI retrieval included (E2E H, `tests/test_isolation.py`) |
| 9 | As a user I keep working when the calendar provider is down. | Booking stays pending, conflicts still enforced, syncs later (E2E I) |
| 10 | As a user I keep working when the language model is down. | AI reports unavailability, the rest works (E2E J) |
| 11 | As an employee I use OfficeFlow from my phone. | Navigation, RSVP and ordering at 390 px without horizontal scrolling (E2E K) |
| 12 | As an organizer I ask where a policy is written. | Answer cites only documents I may read, or abstains (AI tests and evals) |
