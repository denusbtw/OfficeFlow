# OfficeFlow: independent final adversarial audit

- Date: 2026-12-22 (session clock). Branch `reengineering/v1-final-completion`, HEAD `a3b889d53c8ffe8c45f555b7393e73f1e3a20861`.
- **The audited tree is not HEAD.** Uncommitted: `app/core/{config,db,middleware}.py`, `app/main.py`, `tests/test_fix_concurrency_limit.py`.
- Auditor: a separate agent context that did not write the code. It is the same model family as the implementation agents, not an external human review and not a penetration test.
- Matrix: [QUALITY_MATRIX_200.csv](QUALITY_MATRIX_200.csv). All numbers below are computed from it.

## Verdict (spec section 37)

**NOT RELEASE READY.** Neither engineering nor operational readiness can be declared.

| Gate | State | Basis |
|---|---|---|
| No unresolved P0/P1 defects | **Fails** | No license (NEW-9); the team's closure matrices still list P0/P1 items OPEN or PARTIAL (for example D-033, D-038, D-055, C-002, C-011) |
| Critical end-to-end tests pass | Partly | 10 browser scenarios pass, J skipped; the spec asks for 25 |
| Module independence verified | **Fails** | Peer imports and cross-schema FKs remain; full single-module matrix not recorded |
| Financial invariants | Holds in probes | Overspend, self-approval, requester adjustment, duplicate reference all refused |
| No invalid double booking | Holds | 20 concurrent requests: one 201, nineteen 409 |
| Authorization correct | Holds in probes | New endpoints returned 403/404 to unauthorized callers; D-013, D-014 accepted by the team but open |
| AI never reports unverified success | Holds with fake model only | No real model available |
| Automation loses no events | Partly | Outbox tests pass; live n8n outage and catch-up not exercised |
| No critical nonfunctional UI | **Fails** (P2) | NEW-3, NEW-4 |
| Deployment profiles verified | **Fails** | Helm never installed on a cluster |
| Backup and restore verified | Holds for a minimal dataset | `dr_verify.py` passed |
| Documentation matches implementation | **Fails** | NEW-8 |
| Critical criteria not NOT VERIFIED | **Fails** | P0 AI-17 is BLOCKED |
| Independent review has no open defects | **Fails** | Defects below |

Absent and disclosed: organizational pilot, legal verification of tax rules, live Telegram, Google Calendar and SMTP credentials, real LLM, representative workload, external review, production deployment.

## Scores

Statuses: PASS 85, PARTIAL 73, FAIL 26, BLOCKED 4, NOT VERIFIED 12, NOT APPLICABLE 0.
Aggregate: **12,705 / 20,000 = 63.5 / 100**. NOT VERIFIED and BLOCKED score 0.

| Category | N | PASS | PARTIAL | FAIL | BLOCKED | NOT VERIFIED | Mean |
|---|---|---|---|---|---|---|---|
| Product & Requirements | 10 | 0 | 4 | 5 | 0 | 1 | 27.5 |
| Architecture & Modularity | 20 | 9 | 8 | 3 | 0 | 0 | 70.8 |
| Core & Organization | 15 | 9 | 5 | 0 | 0 | 1 | 78.7 |
| Database & Integrity | 15 | 9 | 3 | 1 | 0 | 2 | 68.7 |
| Events | 15 | 6 | 6 | 3 | 0 | 0 | 62.7 |
| Booking | 12 | 8 | 4 | 0 | 0 | 0 | 83.3 |
| Food | 12 | 6 | 5 | 1 | 0 | 0 | 75.0 |
| Finance | 16 | 8 | 3 | 4 | 0 | 1 | 58.8 |
| AI & RAG | 20 | 8 | 9 | 1 | 2 | 0 | 64.5 |
| Automation & Integrations | 12 | 7 | 2 | 0 | 2 | 1 | 64.6 |
| Frontend & UX | 15 | 4 | 8 | 2 | 0 | 1 | 63.3 |
| Security & Privacy | 12 | 6 | 4 | 0 | 0 | 2 | 67.1 |
| DevOps & Reliability | 10 | 3 | 6 | 0 | 0 | 1 | 61.0 |
| Testing & Quality | 10 | 2 | 4 | 2 | 0 | 2 | 42.5 |
| Documentation & Open Source | 6 | 0 | 2 | 4 | 0 | 0 | 28.3 |

| Derived measure | Definition | Value |
|---|---|---|
| Implementation completeness | mean of PR, CO, EV, BK, FD, FN, AI, AU, FE | 65.0 |
| Architecture quality | mean of AR, DB | 69.9 |
| Functional correctness | mean over PASS, PARTIAL, FAIL rows (184) | 69.0 |
| Verification completeness | share of rows that are PASS, PARTIAL or FAIL (PASS share 42.5%) | 92.0% |
| Engineering release readiness | mean of all 200 | 63.5 |
| Operational readiness | mean of SE, DO, AU | 64.4 |

Verification completeness counts rows where the auditor could reach a judgement, often by code reading; it is not test coverage.

## Confirmed defects

New means not found in the team's closure matrices in this form. No new P0.

### P1

**NEW-9. No license.** The repository root has no `LICENSE` (also no `CONTRIBUTING`, `SECURITY`, `CHANGELOG`). Reproduce: list the root. An open-source product without a license grants no rights. The owner must choose it.

### P2

**NEW-1. Rescheduling an event cancels its own back-to-back booking.**
`services/platform-api/app/modules/booking/service.py:1081-1150` (`on_event_rescheduled`) moves bookings one at a time in start order, so the first collides with the not-yet-moved second.
Reproduce: exclusive room; event 10:00-12:00; book 10:00-11:00 and 11:00-12:00 for it; publish; `POST /events/{id}/reschedule` to 11:00-13:00. Observed: first booking `CANCELLED`, "event rescheduled: slot unavailable"; second moved to 12:00. The slot was free after the move.

**NEW-2. Food sessions ignore event reschedule.**
`app/modules/food/__init__.py:27-29` subscribes to cancellation but not `events.event_rescheduled`.
Reproduce: link a session (`delivery_at` 11:00) to an event and reschedule the event. Observed: `delivery_at` and status unchanged; the food organizer gets no food-specific warning.

**NEW-3. "Record adjustment / refund" is offered to the requester, who is always refused.**
`apps/web/src/pages/finance/Request.tsx:36,84` shows it when `mine || financeAdmin`; `finance/service.py:1378` forbids the requester and requires org-wide `finance.manage_policies`.
Reproduce: as an employee, record an expense on your approved request, then post the adjustment. Observed: 403 `permission_denied`. The web unit test mocks the POST, so it cannot catch this.

**NEW-4. A published or approved event cannot be rescheduled in the product.**
The API has `POST /events/{id}/reschedule`; no web code calls it. `EventDetail.tsx:30,114` offers editing only for DRAFT and REJECTED, and `PATCH` on SCHEDULED returns 409.

**NEW-8. Documentation contradicts the implementation.**
- `docs/release-readiness.md:135` says finance admin screens do not exist; `pages/finance/Settings.tsx` exists.
- `:136` says there is no variance view; `pages/finance/Reports.tsx` calls `reports/variance`.
- `:137` and `docs/implementation-status.md:316` say Ukrainian is partial; `i18n/uk` is typed to full key parity.
- `docs/release-readiness.md:106`, `implementation-status.md:327`, `tests/e2e/README.md:54` say E2E is not in CI; `.github/workflows/e2e.yml` exists.
- `README.md` states 221 tests and migrations 0001-0012; head is 0014.

### P3

**NEW-5.** "Cancel request" is shown on APPROVED requests with recorded spend (`Request.tsx:88`); the API answers 409 (`finance/service.py` `_cancel`).

**NEW-6.** Notification titles and bodies are hard-coded English (`modules/{booking,finance,food}/notifications.py`), so the Ukrainian UI shows mixed language (spec 23).

**NEW-7.** The uncommitted pool default is 10+30 per process. The production values run 3 API and 2 worker replicas, up to 200 connections against PostgreSQL's usual 100. `OFFICEFLOW_DB_POOL_SIZE` and `_MAX_OVERFLOW` are not documented. Not reproduced under load; arithmetic only.

**Observation (known as D-017).** With the default `OFFICEFLOW_TRUSTED_PROXY_HOPS=1`, a client that reaches the API port directly can rotate `X-Forwarded-For` and avoid the IP limit (75 attempts, no 429). Through nginx the limit applied. Compose binds the port to localhost.

## Missing scope (spec features not implemented)

Listed as FAIL rows rather than defects: cost centers and projects, invoices, reconciled transaction state, historical exchange rates, finance and food CSV import, QR check-in, event archiving and reports, module-supplied UI and AI tools, 200-scenario evaluation set, traceability matrix and most of the section 38 evidence package.

## What was executed

| Check | Result |
|---|---|
| Playwright against the running `ofe2e` stack | 10 passed, J skipped (no offline AI instance) |
| platform-api targeted: fix_*, modules, custom_module, isolation, allocation, concurrency | 57 passed |
| platform-api targeted: finance, booking, telegram, outbox, recurrence, series | reached 100% with no failure lines; exit status was masked by a pipe and no count was printed |
| platform-api full suite | **not run** (another run was in progress, by instruction) |
| Alembic upgrade, downgrade base, upgrade; `alembic check` | clean, no drift (empty database) |
| ai-agent tests; evals with fake model | 69 passed; evals run, about 26 cases |
| web eslint, tsc, vitest | clean; 114 passed |
| n8n tests; real n8n end to end | 32 passed; passed |
| ruff, format, mypy, OpenAPI and TS type drift | clean |
| pip-audit (both services), npm audit | no known vulnerabilities |
| `scripts/dr_verify.py` | passed, row counts and heads equal |
| helm lint, template, kubeconform; promtool; actionlint; compose config | passed |
| Read load through nginx, 400 requests per level | all 200; p95 17 ms at 1, 315 ms at 10, 1.0 s at 50, 2.4 s at 100 clients |

The load probe is a small read-only laboratory measurement on one developer machine, not a performance result. Probes created test organizations and records (prefixed `AUDIT`, `audit-`, `E2E`) in the `ofe2e` stack; they were left in place. The auditor's own PostgreSQL container was removed. Ad hoc probe scripts were kept only in the session scratch directory.

## Before a release

1. Choose and add a license.
2. Fix NEW-1 to NEW-4 with tests that hit the real API; correct the documents (NEW-8).
3. Commit the concurrency change and size the pool for the Helm replicas.
4. Run the full platform suite and CI on the final commit.
5. Decide, in writing and with the owner, which missing spec features are out of scope; do not drop them silently.
6. Run a real model, install the chart on a cluster, verify live integrations, and obtain external security and tax review.
