# Testing

## Strategy

| Layer | Where | Runs against | Count (2026-12-21) |
|---|---|---|---|
| Platform unit and integration | `services/platform-api/tests` | real PostgreSQL; schema built by the Alembic migrations on every run | 297 |
| AI service unit and integration | `services/ai-agent/tests` | real PostgreSQL with pgvector, deterministic test model | 73 |
| AI evaluation (retrieval and agent) | `services/ai-agent/evals`, `make eval-ai` | scratch database, test model | 2 suites, pass rate 1.0 |
| n8n workflow checks | `automation/n8n/tests` | workflow JSON and a signed-webhook receiver | 32 |
| Web unit and component | `apps/web/src/test` (vitest, Testing Library) | mocked HTTP | 115 |
| Browser end-to-end | `tests/e2e` (Playwright) | the whole running stack | 11 (scenarios A to J, plus K at phone size) |
| Contracts | `make contracts-check` | generated OpenAPI vs `packages/api-contracts` | 2 |
| Static | `make lint` | ruff, mypy ratchet, ESLint, tsc, actionlint | |

Principles, applied throughout:

- **Real database, no SQLite.** Concurrency rules live in PostgreSQL (exclusion constraint,
  row locks, advisory locks); a fake database would test something else.
- **Tests go through the API.** Business rules, RBAC, audit and outbox are exercised as a
  client sees them. The demo seed and every E2E setup also use only the public API.
- **Negative paths are first-class.** Every scenario checks what must *not* happen: no second
  booking, no approval out of turn, no cross-tenant row, no model-invented answer.
- **The AI is tested without a model.** `LLM_PROVIDER=fake` is a labelled deterministic
  implementation (the UI shows "Test mode"); it is not evidence about a real model's quality.

## Running

```bash
OFFICEFLOW_TEST_ADMIN_URL=postgresql://postgres@localhost:5432/postgres make test     # platform
AI_TEST_ADMIN_URL=postgresql://postgres@localhost:5432/postgres make test-ai          # AI
make eval-ai test-n8n test-web lint contracts-check
make e2e                                   # stack must be running, see tests/e2e/README.md
make perf                                  # stack must be running and seeded
```

## Performance (spec 30)

`scripts/perf_probe.py` measures the main non-AI endpoints. Reads run against the seeded demo
company (30 people, 18 visible events, 6 resources); writes run in a scratch organization.

Recorded 2026-12-12: one uvicorn process (no `--workers`), PostgreSQL 16 on the same host,
4 vCPU Intel Xeon, 15 GB RAM, cloud sandbox. Client on the same host.

| Endpoint | p50 / p95 sequential | p50 / p95 at 10 concurrent | Throughput |
|---|---|---|---|
| `GET /events` | 5.9 / 8.8 ms | 70.5 / 82.5 ms | 141 req/s |
| `GET /resources` | 4.3 / 4.8 ms | 61.2 / 76.3 ms | 160 req/s |
| `GET /resources/availability` | 5.6 / 6.1 ms | 73.3 / 83.8 ms | 137 req/s |
| `GET /finance/requests` | 7.2 / 8.2 ms | 103.9 / 121.0 ms | 95 req/s |
| `GET /notifications` | 4.9 / 6.4 ms | 59.7 / 72.0 ms | 166 req/s |
| `POST /bookings` | 6.0 / 6.9 ms | 81.4 / 103.2 ms | 121 req/s |
| `POST /events` | 5.5 / 6.0 ms | 74.4 / 92.1 ms | 132 req/s |

Same-slot race: 50 concurrent attempts, 1 created, 49 rejected with 409. Zero errors elsewhere.

### Load test, 1 to 100 clients

`scripts/load_test.py` fills one synthetic company (500 people, 100 resources, 5,000 events,
20,000 bookings, 5,000 expense requests) and lets every client act as a different employee: about
85 % reads and 15 % writes on ten endpoints, some clients competing for the same slots. It checks
afterwards that every accepted write is stored exactly once and that nothing is booked twice.

Recorded 2026-12-22 on 4 virtual CPUs shared by the client, the API and PostgreSQL 16; latencies
in ms. "Pause 1 s" is an employee who does something every second; "no pause" is a machine.

| API processes | Clients | Pause | Requests/s | Read p50 / p95 | Write p50 / p95 | p99 of all |
|---|---|---|---|---|---|---|
| 1 | 1 | none | 84 | 11 / 18 | 13 / 15 | 20 |
| 1 | 10 | none | 104 | 94 / 128 | 110 / 142 | 149 |
| 1 | 25 | none | 110 | 221 / 302 | 254 / 325 | 358 |
| 1 | 50 | none | 109 | 447 / 579 | 482 / 612 | 650 |
| 1 | 100 | none | 106 | 928 / 1069 | 980 / 1107 | 1152 |
| 1 | 25 | 1 s | 24 | 16 / 46 | 16 / 32 | 211 |
| 1 | 50 | 1 s | 47 | 18 / 56 | 21 / 58 | 411 |
| 1 | 100 | 1 s | 88 | 71 / 279 | 83 / 328 | 824 |
| 3 | 50 | none | 270 | 178 / 261 | 196 / 283 | 365 |
| 3 | 100 | none | 249 | 390 / 557 | 433 / 594 | 657 |
| 3 | 100 | 1 s | 94 | 16 / 45 | 18 / 46 | 465 |

No 5xx, no lost or duplicated write, no double booking in any run; one keep-alive connection was
closed under a request (1 of 2,957). Memory of a process stayed between 140 and 175 MB. The full
output is in `audit/final-release/PERFORMANCE_RESULTS.json`.

Reading the numbers against the targets (read p95 250 ms, write p95 500 ms, p99 1,000 ms):

- One process is bound by one CPU core at about 110 requests per second. The profile is flat
  (framework and ORM work, no slow query), so more clients only queue longer.
- One process meets the targets for up to 50 active employees, and with 100 it misses the read
  target slightly (279 ms). Three processes serve 100 active employees with a p95 of 45 ms.
- 100 clients that never pause need more CPU than this machine has: three processes reach 250 to
  270 requests per second and miss the read target.
- Scale with replicas (Helm `replicas`), one uvicorn process each: metrics and the per-IP sign-in
  limit live in the process, so `--workers` would split them.
- `fsync` was off in this PostgreSQL; writes on a real disk take longer.

In production the Prometheus rules (ADR-0019) alert at a 5xx ratio above 5 % and at an overall p95
above 1 s. The alert threshold is deliberately looser than the objective: it pages on an outage,
while the objective is what a dashboard review should hold the service to.

**AI latency is measured separately.** With the test model, a chat turn (retrieval, graph,
persistence, platform calls) took p50 28.8 ms, p95 33.2 ms over 20 sequential turns. That is
the service's own overhead only. A real model on a 4 GB VRAM GPU will dominate this by orders of
magnitude; it has not been measured here because no GPU or model was available. The AI service
serialises model calls (`LLM_MAX_CONCURRENT_REQUESTS`, default 1) and times them out (`LLM_TIMEOUT`) for that reason.

## Evidence of verification (slice 16)

- E2E A to J: all 10 passed in three consecutive full runs (2 and 4 workers), 42 to 48 s per run,
  against local processes: platform API and worker, AI service with the test model, a second AI
  service with an unreachable LLM, Vite dev server, PostgreSQL 16 with pgvector.
- Platform tests unchanged since slice 15 (221 passed); AI 40 passed; web 35 passed; typecheck,
  ESLint, ruff, OpenAPI contract checks clean.
- The same 11 scenarios, three consecutive runs, against the complete `docker compose up` stack
  (all profiles) through the nginx web container; perf probe inside containers: p95 77 to 134 ms
  at 10 concurrent clients, 95 to 160 requests per second, same-slot race 1 of 50.
- Backup and restore: `pg_dump -Fc` of both databases restored into fresh databases with
  matching row counts (events, bookings, expense requests, knowledge chunks, AI runs) and the
  same Alembic revision; the API started on the restored database and served the demo login.

Defects the E2E suite found and that were fixed in slice 16:

1. The test model did not recognise "colleagues" as a head count (Demo 4 sentence).
2. "Prepare an estimated budget" without an amount was silently ignored; the agent now asks for
   the budget before proposing a plan.
3. A failed model call (`llm_error`) was shown with the raw server text; the UI now says the
   model is unreachable and that nothing was changed.

## Known limitations of the test evidence

- One run with a real local model is recorded in `audit/`; its dataset is small.
- The browser E2E workflow runs weekly, manually and on `reengineering/*` pull requests, not on
  every pull request (label `run-e2e` adds one).
- No Kubernetes cluster install; Helm is validated by lint, template and kubeconform only.
- Google Calendar, Telegram and SMTP are verified against mocks and local receivers only.
- E2E runs in Chrome only (Chromium engine); no Firefox or Safari. Phone size is covered by one
  scenario (K), not by running every scenario at phone size.
