# OfficeFlow AI service

Knowledge assistant (RAG on pgvector) and the workplace agent (LangGraph, human
confirmation). Design: [ADR-0017](../../docs/adr/0017-ai-service.md).

```bash
uv sync
# PostgreSQL 16 with pgvector, e.g.:
docker run -d --name of-ai-pg -p 127.0.0.1:5433:5432 -e POSTGRES_HOST_AUTH_METHOD=trust pgvector/pgvector:pg16
export AI_DATABASE_URL=postgresql+psycopg://postgres@localhost:5433/officeflow_ai
uv run python -m app.manage migrate            # Alembic + LangGraph checkpoint tables
LLM_PROVIDER=fake EMBEDDING_PROVIDER=fake EMBEDDING_DIMENSION=256 \
  uv run uvicorn app.main:app --port 8100       # the platform API must run on :8000
```

With a real model (Ollama on the GPU host):

```bash
ollama pull qwen3:4b-instruct && ollama pull mxbai-embed-large
export LLM_PROVIDER=ollama LLM_MODEL=qwen3:4b-instruct LLM_BASE_URL=http://gpu-host:11434 \
       EMBEDDING_PROVIDER=ollama EMBEDDING_MODEL=mxbai-embed-large \
       EMBEDDING_BASE_URL=http://gpu-host:11434 EMBEDDING_DIMENSION=1024
```

Do not expose Ollama publicly: bind it to a private network or put it behind an
authenticating reverse proxy.

- Tests: `AI_TEST_ADMIN_URL=postgresql://postgres@localhost:5433/postgres uv run pytest`
- Evals: `uv run python -m app.evaluations.run --out report.json` (reports the provider)
- End to end against a running platform: `uv run python scripts/e2e_platform.py`

Endpoints (prefix `/api/v1`): `POST/GET /ai/conversations`, `GET /ai/conversations/{id}`,
`POST /ai/conversations/{id}/messages`, `GET /ai/runs/{id}`, `POST /ai/runs/{id}/cancel`,
`POST /ai/actions/{id}/confirm|reject`, `GET /ai/status`, `POST/GET /knowledge/documents`,
`GET/PATCH/DELETE /knowledge/documents/{id}`, `POST /knowledge/documents/{id}/versions`,
`POST /knowledge/documents/{id}/reindex`, `POST /knowledge/reindex`.
