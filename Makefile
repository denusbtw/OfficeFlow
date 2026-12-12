API := services/platform-api
AI := services/ai-agent
WEB := apps/web
COMPOSE := docker compose -f infrastructure/compose/docker-compose.yml

.PHONY: setup seed obs-up e2e perf contracts contracts-check install test test-n8n e2e-n8n test-ai eval-ai e2e-ai test-web build-web run-web lint migrate run up down

# First-time local setup: dependencies + platform schema.
setup: install migrate

install:
	cd $(API) && uv sync
	cd $(AI) && uv sync
	cd $(WEB) && npm ci

# Needs a PostgreSQL 14+ superuser URL; the suite creates and drops `officeflow_test`.
test:
	cd $(API) && OFFICEFLOW_TEST_ADMIN_URL=$${OFFICEFLOW_TEST_ADMIN_URL:-postgresql://postgres@localhost:5432/postgres} uv run pytest

# n8n workflow checks (structure, secrets, Code nodes under Node.js).
test-n8n:
	cd $(API) && uv run pytest ../../automation/n8n/tests -q

# Runs the event-announcement workflow in the real n8n image (needs Docker).
e2e-n8n:
	cd $(API) && uv run python ../../automation/n8n/tests/e2e.py

# AI service: needs PostgreSQL 16 with pgvector (see services/ai-agent/README.md).
test-ai:
	cd $(AI) && AI_TEST_ADMIN_URL=$${AI_TEST_ADMIN_URL:-postgresql://postgres@localhost:5433/postgres} uv run pytest

# Eval suite with the configured LLM_PROVIDER (fake = deterministic test implementation).
eval-ai:
	cd $(AI) && uv run python -m app.evaluations.run

# Platform + AI service must be running (PLATFORM_URL, AI_URL).
e2e-ai:
	cd $(AI) && uv run python scripts/e2e_platform.py

# Web app: unit/component tests, typecheck + production build, dev server.
test-web:
	cd $(WEB) && npm test

build-web:
	cd $(WEB) && npm run build

run-web:
	cd $(WEB) && npm run dev

# Browser end-to-end scenarios A-J against a running stack (tests/e2e/README.md).
# Not part of CI: it needs the whole stack and, for J, a second AI instance with an offline LLM.
e2e:
	cd tests/e2e && npm ci && npx playwright test

# Latency of the main non-AI endpoints against a running, seeded stack (docs/testing.md).
perf:
	uv run --project $(API) python scripts/perf_probe.py $(ARGS)

# Same checks as CI (.github/workflows), minus tests.
lint:
	cd $(API) && uv run ruff check . ../../data/seed ../../automation/n8n/tests ../../scripts/export_openapi.py ../../scripts/perf_probe.py
	cd $(API) && uv run ruff format --check . ../../data/seed ../../automation/n8n/tests ../../scripts/export_openapi.py ../../scripts/perf_probe.py
	cd $(API) && uv run mypy
	cd $(AI) && uv run ruff check app tests migrations scripts
	cd $(AI) && uv run ruff format --check app tests migrations scripts
	cd $(AI) && uv run mypy
	cd $(WEB) && npm run lint && npm run typecheck
	$(MAKE) contracts-check

# OpenAPI documents in packages/api-contracts (regenerate, or fail on drift).
contracts:
	uv run --project $(API) python scripts/export_openapi.py platform
	uv run --project $(AI) python scripts/export_openapi.py ai
	cd $(WEB) && npm run gen:api

contracts-check:
	uv run --project $(API) python scripts/export_openapi.py platform --check
	uv run --project $(AI) python scripts/export_openapi.py ai --check

migrate:
	cd $(API) && uv run alembic upgrade head

run:
	cd $(API) && OFFICEFLOW_COOKIE_SECURE=false uv run uvicorn app.main:app --reload

# Synthetic demo companies through the API (see data/README.md). Platform must be running.
seed:
	uv run --project $(API) python data/seed/seed_demo.py $(ARGS)

up:
	$(COMPOSE) up --build

# Prometheus (:9090) + Grafana (:3000) next to the stack.
obs-up:
	$(COMPOSE) --profile observability up -d prometheus grafana

down:
	$(COMPOSE) down
