API := services/platform-api
COMPOSE := docker compose -f infrastructure/compose/docker-compose.yml

.PHONY: install test test-n8n e2e-n8n lint migrate run up down

install:
	cd $(API) && uv sync

# Needs a PostgreSQL 14+ superuser URL; the suite creates and drops `officeflow_test`.
test:
	cd $(API) && OFFICEFLOW_TEST_ADMIN_URL=$${OFFICEFLOW_TEST_ADMIN_URL:-postgresql://postgres@localhost:5432/postgres} uv run pytest

# n8n workflow checks (structure, secrets, Code nodes under Node.js).
test-n8n:
	cd $(API) && uv run pytest ../../automation/n8n/tests -q

# Runs the event-announcement workflow in the real n8n image (needs Docker).
e2e-n8n:
	cd $(API) && uv run python ../../automation/n8n/tests/e2e.py

lint:
	cd $(API) && uv run ruff check .

migrate:
	cd $(API) && uv run alembic upgrade head

run:
	cd $(API) && OFFICEFLOW_COOKIE_SECURE=false uv run uvicorn app.main:app --reload

up:
	$(COMPOSE) up --build

down:
	$(COMPOSE) down
