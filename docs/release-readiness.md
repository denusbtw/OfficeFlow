# Release readiness (spec 35)

Assessed 2026-12-12 after slice 16; rows and lists below re-checked 2026-12-21 on
`reengineering/v1-final-completion`. **Verdict: feature-complete for a local or classroom
deployment with the test model; not production-ready.** The gaps below are verification gaps
(things built but never run against the real service or infrastructure) plus a short list of
missing product pieces. Nothing here was declared verified without a test or a recorded run.

Legend: **Verified** = automated test or recorded run in this repository. **Partial** = built,
verified only in part. **Not verified** = built, never run against the real dependency.

## Platform

| Criterion | Status | Evidence |
|---|---|---|
| Users can authenticate | Verified | `test_auth.py`; every E2E scenario signs in |
| Organizations are isolated | Verified | `test_isolation.py`, composite keys, E2E H |
| Roles and permissions work | Verified | `test_tenancy.py`, approval tests, E2E A, E, G |
| Departments are supported | Verified | department scoping in events, finance, food; E2E B |
| Modules can be enabled and disabled | Verified | `test_modules.py`, E2E G |
| Administrative configuration persists | Verified | E2E G (module re-enabled keeps data), tenancy tests |

## Events

| Criterion | Status | Evidence |
|---|---|---|
| Universal event creation | Verified | E2E A, B, F |
| Templates are functional | Verified | builder steps follow template capabilities (E2E A, B, G) |
| Event lifecycle | Verified | `test_events.py`, E2E A (to COMPLETED) |
| RSVP | Verified | capacity under concurrency in platform tests; E2E A, K |
| Cancellation | Verified | platform tests (cancel cascades to bookings and requests) |
| Associated modules are optional | Verified | E2E B, G |
| Recurring events and exceptions | Verified | `test_recurrence.py`, `test_series.py` |

## Booking

| Criterion | Status | Evidence |
|---|---|---|
| Resources registered | Verified | `test_booking.py`, E2E D, F |
| Availability checked | Verified | `test_booking.py`, perf probe |
| Conflicts prevented | Verified | exclusion constraint; E2E D (6 concurrent, 1 wins); perf probe (50 concurrent, 1 wins) |
| Reservations cancelled | Verified | `test_booking.py` |
| External sync failures represented accurately | Verified (mock provider) | E2E I; real Google Calendar not verified |

## Food

| Criterion | Status | Evidence |
|---|---|---|
| Sessions opened, orders created | Verified | `test_food.py`, E2E C, K |
| Shared items | Verified | `test_allocation.py`, E2E C |
| Totals correct | Verified | allocation tests (rounding), E2E C |
| Deadlines enforced | Verified | E2E C (409 after lock), deadline job tests |
| Vendor grouping | Verified | E2E C |
| Independent sessions | Verified | E2E C (no event) |

## Finance

| Criterion | Status | Evidence |
|---|---|---|
| Expense requests valid | Verified | `test_finance.py` |
| Approval rules enforced, multi-stage | Verified | `test_finance.py`, E2E E |
| Unauthorized approvals rejected | Verified | E2E E (requester, peer, out-of-turn), token tests |
| Reports use correct data | Verified | report endpoints tested; estimated-versus-actual view in Finance, Reports |

## Automation

| Criterion | Status | Evidence |
|---|---|---|
| Events trigger workflows | Verified | `test_outbox.py`, n8n checks, slice 7 and 8 live runs |
| Notifications dispatched | Verified (in-app, local SMTP, mock Telegram) | `test_email.py`, `test_telegram.py`; real Telegram and real SMTP provider not verified |
| Retries | Verified | outbox backoff tests, E2E I |
| Duplicate execution controlled | Verified | unique delivery per consumer, idempotency keys, AI step keys |
| Failures visible | Verified | DEAD deliveries API and UI, sync issues, alerts |
| State consistent when integrations fail | Verified | E2E I, J |

## AI

| Criterion | Status | Evidence |
|---|---|---|
| RAG retrieves authorized documents | Verified (test embeddings) | `test_knowledge.py`, evals, E2E H |
| Answers include sources | Verified | citation validation tests, E2E F |
| Tool calls use permitted interfaces | Verified | allowlist test, user-session forwarding |
| Draft creation, human confirmation | Verified | `test_agent.py`, E2E F |
| Approval boundaries respected | Verified | E2E F (results wait for approvers; organizer cannot approve) |
| AI unavailability does not disable the platform | Verified | E2E J |
| Quality with a real local model | Recorded once | `audit/AI_EVALUATION_RESULTS.json`: qwen3:4b-instruct with mxbai-embed-large, pass rate 1.0 on the small built-in dataset; not reproduced in CI |

## Frontend

| Criterion | Status | Evidence |
|---|---|---|
| Principal workflows usable | Verified | E2E A to K drive the UI |
| Forms save real data | Verified | E2E assertions read back through the API |
| Role-specific navigation | Verified | E2E A (no Approve for organizer), G (module hidden), component tests |
| Employee interface responsive | Verified (Chromium, 390 px) | E2E K; no Safari or Firefox runs |
| AI action confirmation understandable | Verified | E2E F: questions, proposal, confirmation, step results |
| Important error states represented | Verified | conflict (D), module off (G), not found (H), sync pending (I), model down (J) |

## Infrastructure

| Criterion | Status | Evidence |
|---|---|---|
| Docker Compose environment works | Verified | one `docker compose up` with all profiles: 10 services healthy; seed and the 11 E2E scenarios passed against it (`docs/implementation-status.md`) |
| Migrations run | Verified | test suites build schemas from migrations; roundtrips recorded |
| Synthetic data seeded | Verified | `make seed`, idempotent (slice 15) |
| Unit and integration tests run | Verified locally | see `audit/final/FINAL_RELEASE_READINESS.md` for current counts |
| E2E tests run | Verified locally | `tests/e2e` against the Compose stack; `.github/workflows/e2e.yml` runs them on `reengineering/*` pull requests |
| Helm templates validate | Verified | helm lint, template, kubeconform for three profiles; **no cluster install** |
| Observability operational | Verified locally | Prometheus and Grafana runs in slice 15; no Alertmanager routing, no tracing |

## Documentation

| Criterion | Status | Where |
|---|---|---|
| Setup instructions match reality | Verified for local processes | `README.md`, `docs/operations.md` (commands used in slice 16) |
| Architecture diagrams reflect service boundaries | Yes | `docs/architecture.md` |
| API documentation exists | Yes | OpenAPI contracts, `/api/v1/docs` |
| Known limitations listed | Yes | below, `docs/implementation-status.md`, `docs/testing.md` |
| Implemented versus unimplemented distinguished | Yes | `docs/implementation-status.md` |

## Blocking before any production use

1. Widen the AI evaluation dataset: one recorded run of a real local model passes the built-in
   cases, which is too few to speak about quality.
2. Install the Helm chart on a real cluster; verify Ingress, TLS, NetworkPolicies, the migration
   hook and rolling upgrades.
3. Keep the E2E workflow (`.github/workflows/e2e.yml`) required for merges to `main`.
4. Connect Google Calendar, Telegram and an SMTP provider with real credentials in a staging
   organization.
5. External security review or penetration test; red-team the AI with a real model.
6. Decide on PostgreSQL row-level security before any managed SaaS offering (ADR-0002).

## Known limitations (product)

- No cost centres, projects, invoices, reconciliation or exchange rates; no CSV import.
- Tax fields are not stored on finance requests; tax rules are not legally verified.
- Server-written texts (notifications, status reasons) are English only.
- Recurring series cannot change frequency in place.
- Offset pagination: pages can skip or repeat rows while others write.
- Every member sees the names and e-mails of active colleagues (roles and deactivated accounts
  are visible to administrators and organizers only).
- Signup reveals registered e-mails (409), and a locked account answers 429 where an unknown
  e-mail answers 401. Closing this needs e-mail verification at signup.
- The per-IP limit on sign-in is kept in each API process, so N processes allow N times as much.
- Module descriptions from the API are English only; the rest of the interface is translated.
- No tracing (OpenTelemetry), no Alertmanager routing.
- Typing debt tracked by the mypy ratchet (24 platform and 12 AI modules).
