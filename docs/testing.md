# Testing

## Strategy

Results of a commit are on its GitHub Actions run; [release status](release-readiness.md) lists what
is not verified. Platform and AI tests use isolated PostgreSQL databases. The AI suite also requires
pgvector. Browser checks run against Compose before and after AI starts. Unit tests
for the web portal mock HTTP. n8n runtime tests use a controlled API and Mailpit.

Principles, applied throughout:

- **Real database, no SQLite.** Concurrency rules live in PostgreSQL (exclusion constraint,
  row locks, advisory locks); a fake database would test something else.
- **Tests go through the API.** Business rules, RBAC, audit and outbox are exercised as a
  client sees them. The demo seed and every E2E setup also use only the public API.
- **Negative paths are first-class.** Every scenario checks what must *not* happen: no second
  booking, no approval out of turn, no cross-tenant row, no model-invented answer.
- **Deterministic CI evaluation.** `LLM_PROVIDER=fake` is a labelled deterministic
  implementation (the UI shows "Test mode"); it is not evidence about a real model's quality.

## Running

```bash
OFFICEFLOW_TEST_ADMIN_URL=postgresql://postgres@localhost:5432/postgres make test     # platform
AI_TEST_ADMIN_URL=postgresql://postgres@localhost:5432/postgres make test-ai          # AI
make eval-ai test-automation test-web lint contracts-check
make e2e                                   # stack must be running, see tests/e2e/README.md
make perf                                  # stack must be running and seeded
```

## Reproducible checks

Use a disposable Compose project with a fresh database. Start the core first and
run browser scenarios A–E before enabling the AI profile. The full browser suite
also needs a model-unavailable instance. The [CI workflow](../.github/workflows/e2e.yml)
defines the exact service order, environment and artifact paths.

For a populated upgrade, create a separate checkout of the prior candidate
and run the drill from the repository root.

```bash
git worktree add --detach ../officeflow-previous f19bf106351a053fc841d8e9423f307ffd6e284f
uv run --project services/platform-api python scripts/dr_verify.py --previous-root ../officeflow-previous
```

Use a dedicated empty pgvector database for the model evaluation. Set AI_DATABASE_URL
to this database and configure a reachable Ollama endpoint. Run from services/ai-agent.

```bash
export LLM_PROVIDER=ollama EMBEDDING_PROVIDER=ollama
export LLM_BASE_URL=http://127.0.0.1:11434 EMBEDDING_BASE_URL=http://127.0.0.1:11434
export LLM_MODEL=qwen3:4b-instruct EMBEDDING_MODEL=mxbai-embed-large
export EMBEDDING_DIMENSION=1024
uv run python -m app.manage migrate
uv run python -m app.evaluations.run --progress cases.jsonl --out evaluation.json --rag-out rag.json --quiet
```

Use a fresh output path on each run. The progress file appends completed cases.
For diagnosis, `--only` accepts comma-separated case IDs. Never pool results across
incompatible revisions, datasets or model configurations.

## Performance

Use `scripts/perf_probe.py` with a seeded local organization for endpoint timings.
`scripts/load_test.py` runs ordinary reads and writes at 1 to 100 clients against a disposable stack,
looks for lost writes and double bookings, and creates synthetic records. A short run says nothing about
sustained load. Results: [release status](release-readiness.md).

## What the tests do not cover

- `LLM_PROVIDER=fake` results describe the code around the model, not a model. The last live run is in
  [audit/](../audit/README.md).
- The browser workflow runs weekly, manually and on pull requests from `release/*` and
  `reengineering/*` branches, not on every pull request (label `run-e2e` adds one).
- Browser tests run in Chromium. Phone size has one scenario (K).
- Helm is checked by lint, template and kubeconform only. Google Calendar, Telegram and SMTP are checked
  against mocks and local receivers.
