# Release readiness (spec 35)

Assessed 2026-12-12 after slice 16. **Verdict: feature-complete for a local or classroom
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
| Reports use correct data | Partial | report endpoints tested; no estimated-versus-actual variance view |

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
| Quality with a real local model | **Not verified** | no GPU or model registry access in the build environment |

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
| Docker Compose environment works | **Partial** | compose runs in slices 8 and 13 (platform, worker, AI) and the web image run separately in slice 14; the complete stack including `web` has not been brought up together in one `docker compose up` |
| Migrations run | Verified | test suites build schemas from migrations; roundtrips recorded |
| Synthetic data seeded | Verified | `make seed`, idempotent (slice 15) |
| Unit and integration tests run | Verified | 221 + 40 + 23 + 35 |
| E2E tests run | Verified locally | 11 scenarios, three consecutive green runs; not in CI |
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

1. Run the AI service against a real local model and re-run `make eval-ai`; tune the evidence
   thresholds on real embeddings.
2. Install the Helm chart on a real cluster; verify Ingress, TLS, NetworkPolicies, the migration
   hook and rolling upgrades.
3. Bring up the complete Compose stack once in one go and run the E2E suite against it.
4. Run the GitHub workflows on GitHub and add the E2E suite as a workflow with service
   containers.
5. Connect Google Calendar, Telegram and an SMTP provider with real credentials in a staging
   organization.
6. External security review or penetration test; red-team the AI with a real model.
7. Decide on PostgreSQL row-level security before any managed SaaS offering (ADR-0002).

## Known limitations (product)

- Finance policies, categories and delegations have no admin screens (API only).
- No estimated-versus-actual variance view in finance reports.
- Ukrainian translation covers navigation and common strings only.
- Offset pagination; member list visible to every member; signup reveals registered e-mails.
- Recurring series cannot change frequency in place; no "this and following" edits.
- No tracing (OpenTelemetry), no Alertmanager routing.
- Typing debt tracked by the mypy ratchet (24 platform and 12 AI modules).
