API := services/platform-api
AI := services/ai-agent
WEB := apps/web
COMPOSE := docker compose -f infrastructure/compose/docker-compose.yml

.PHONY: setup seed obs-up e2e perf contracts contracts-check install test test-n8n e2e-n8n test-ai eval-ai e2e-ai test-web build-web run-web lint migrate run up down backup restore dr-verify license-check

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
	cd $(API) && uv run ruff check . ../../data/seed ../../automation/n8n/tests ../../scripts/export_openapi.py ../../scripts/perf_probe.py ../../scripts/dr_verify.py ../../scripts/rotate_secrets.py
	cd $(API) && uv run ruff format --check . ../../data/seed ../../automation/n8n/tests ../../scripts/export_openapi.py ../../scripts/perf_probe.py ../../scripts/dr_verify.py ../../scripts/rotate_secrets.py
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

# Audit Python and npm dependencies against OSI-approved licenses (+ n8n SUL notice).
license-check:
	@echo "NOTICE: Optional automation runtime n8nio/n8n uses Sustainable Use License (SUL, non-OSI)."
	cd $(API) && uv run python -c "import importlib.metadata as m, re, sys; A={'MIT','MIT-0','MIT LICENSE','APACHE-2.0','APACHE 2.0','APACHE LICENSE, VERSION 2.0','BSD-2-CLAUSE','BSD-3-CLAUSE','BSD LICENSE','ISC','PSF-2.0','PYTHON-2.0','MPL-2.0','LGPL-3.0-ONLY','LGPL-3.0-OR-LATER','LGPL-2.1-ONLY','LGPL-2.1-OR-LATER','UNLICENSE','0BSD','CC0-1.0','CNRI-PYTHON','ZLIB','HPND'}; bad=[(d.metadata['Name'], (d.metadata.get('License-Expression') or d.metadata.get('License') or 'UNKNOWN').splitlines()[0]) for d in m.distributions() if d.metadata['Name']!='officeflow-platform-api' and not (all(t.strip(' ()') in A for t in re.split(r'\b(?:AND|OR)\b', (d.metadata.get('License-Expression') or d.metadata.get('License') or '').splitlines()[0].upper()) if t.strip(' ()')) if (d.metadata.get('License-Expression') or d.metadata.get('License') or '').strip() else any('OSI Approved' in c for c in (d.metadata.get_all('Classifier') or [])))]; sys.exit(print('FAIL platform-api:', bad) or 1) if bad else print('OK: platform-api licenses')"
	cd $(AI) && uv run python -c "import importlib.metadata as m, re, sys; A={'MIT','MIT-0','MIT LICENSE','APACHE-2.0','APACHE 2.0','APACHE LICENSE, VERSION 2.0','BSD-2-CLAUSE','BSD-3-CLAUSE','BSD LICENSE','ISC','PSF-2.0','PYTHON-2.0','MPL-2.0','LGPL-3.0-ONLY','LGPL-3.0-OR-LATER','LGPL-2.1-ONLY','LGPL-2.1-OR-LATER','UNLICENSE','0BSD','CC0-1.0','CNRI-PYTHON','ZLIB','HPND'}; bad=[(d.metadata['Name'], (d.metadata.get('License-Expression') or d.metadata.get('License') or 'UNKNOWN').splitlines()[0]) for d in m.distributions() if d.metadata['Name']!='officeflow-ai-agent' and not (all(t.strip(' ()') in A for t in re.split(r'\b(?:AND|OR)\b', (d.metadata.get('License-Expression') or d.metadata.get('License') or '').splitlines()[0].upper()) if t.strip(' ()')) if (d.metadata.get('License-Expression') or d.metadata.get('License') or '').strip() else any('OSI Approved' in c for c in (d.metadata.get_all('Classifier') or [])))]; sys.exit(print('FAIL ai-agent:', bad) or 1) if bad else print('OK: ai-agent licenses')"
	cd $(WEB) && node -e "const lock=require('./package-lock.json');const A=new Set(['MIT','ISC','Apache-2.0','BSD-2-Clause','BSD-3-Clause','MPL-2.0','Python-2.0','0BSD','Unlicense','CC0-1.0','BlueOak-1.0.0','CC-BY-4.0','Zlib']);const bad=Object.entries(lock.packages||{}).filter(([k,v])=>k&&!((v.license||'').includes(' OR ')?(v.license||'').replace(/[()]/g,' ').split(/\b(?:OR|AND)\b/i).some(t=>A.has(t.trim())):(v.license||'').replace(/[()]/g,' ').split(/\b(?:OR|AND)\b/i).filter(t=>t.trim()).every(t=>A.has(t.trim()))));if(bad.length){console.error('FAIL web:',bad);process.exit(1)}console.log('OK: web licenses')"
