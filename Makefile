API := services/platform-api
AI := services/ai-agent
WEB := apps/web
COMPOSE := docker compose -f infrastructure/compose/docker-compose.yml

.PHONY: setup seed obs-up e2e perf contracts contracts-check install test test-automation e2e-n8n test-ai eval-ai e2e-ai test-web build-web run-web lint migrate run up down backup restore dr-verify license-check

# First-time local setup: dependencies + platform schema.
setup: install migrate

install:
	cd $(API) && uv sync
	cd $(AI) && uv sync
	cd $(WEB) && npm ci

# Needs a PostgreSQL 14+ superuser URL; the suite creates and drops `officeflow_test`.
test:
	cd $(API) && OFFICEFLOW_TEST_ADMIN_URL=$${OFFICEFLOW_TEST_ADMIN_URL:-postgresql://postgres@localhost:5432/postgres} uv run pytest

# n8n workflows (structure, secrets, Code nodes under Node.js) and the Python bridges.
test-automation:
	cd $(API) && uv run pytest ../../automation -q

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

# Browser end-to-end scenarios against a running stack (tests/e2e/README.md).
# Needs the whole stack and, for J, a second AI instance with an offline LLM.
e2e:
	cd tests/e2e && npm ci && npx playwright test

# Latency of the main non-AI endpoints against a running, seeded stack (docs/testing.md).
perf:
	uv run --project $(API) python scripts/perf_probe.py $(ARGS)

# Same checks as CI (.github/workflows), minus tests.
lint:
	cd $(API) && uv run ruff check . ../../automation ../../data ../../infrastructure ../../scripts
	cd $(API) && uv run ruff format --check . ../../automation ../../data ../../infrastructure ../../scripts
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

# Dump PostgreSQL databases + non-secret config manifests with SHA-256 manifest.json.
backup:
	bash scripts/backup.sh $(BACKUP_ROOT)

# Validate SHA-256 manifest and restore databases (pass BACKUP_DIR=...; optional ARGS=--clean).
restore:
	@test -n "$(BACKUP_DIR)" || (echo "Usage: make restore BACKUP_DIR=backups/officeflow-backup-..." >&2; exit 2)
	bash scripts/restore.sh "$(BACKUP_DIR)" $(ARGS)

# Disaster Recovery drill: backup.sh + restore.sh against a throwaway PostgreSQL container.
dr-verify:
	uv run --project $(API) python scripts/dr_verify.py $(ARGS)

# Dependency licences of both services and the web app.
license-check:
	uv run --project $(API) python scripts/check_licenses.py python
	uv run --project $(AI) python scripts/check_licenses.py python
	python3 scripts/check_licenses.py npm $(WEB)/package-lock.json
