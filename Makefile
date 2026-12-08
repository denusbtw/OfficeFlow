API := services/platform-api
COMPOSE := docker compose -f infrastructure/compose/docker-compose.yml

.PHONY: install test lint migrate run up down

install:
	cd $(API) && uv sync

# Needs a PostgreSQL 14+ superuser URL; the suite creates and drops `officeflow_test`.
test:
	cd $(API) && OFFICEFLOW_TEST_ADMIN_URL=$${OFFICEFLOW_TEST_ADMIN_URL:-postgresql://postgres@localhost:5432/postgres} uv run pytest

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
