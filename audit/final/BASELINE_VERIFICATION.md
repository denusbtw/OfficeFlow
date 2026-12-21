# Baseline verification

Date: 2026-12-21. Branch `reengineering/v1-final-completion`, created from
`origin/reengineering/v1-production-readiness` (`a918f3f`, one squashed commit on top of
`cb59e78`) with local `main` (`02dbfb9`, Mailpit profile) merged in: `9d80b59`.
The reengineering work is pushed; it is not in `main`.

## Environment

Windows 11, Python 3.13.15 (host), uv 0.13.8, Node 22.23.5, Docker 29.8.0 (12 CPU, 7.9 GB).
Test database: throwaway `pgvector/pgvector:pg16` container on `127.0.0.1:55432`.
Not installed on this host: `gh`, `helm`, `ollama`.

## Results at `9d80b59`

| Check | Command (in its service directory) | Result |
|---|---|---|
| platform-api tests | `uv run pytest` | **FAIL**, exit 1: `test_scenario_01_corporate_event_full_lifecycle` (`KeyError: 'present'`); ~590 s |
| platform-api ruff check | as in `Makefile lint` | **FAIL**: 17 E501 errors |
| platform-api ruff format | `ruff format --check` | **FAIL**: 2 files (one is in CI's list scope) |
| platform-api mypy | `uv run mypy` | pass (70 files) |
| platform OpenAPI drift | `export_openapi.py platform --check` | pass |
| n8n workflow tests | `uv run pytest ../../automation/n8n/tests` | 29 passed |
| ai-agent tests | `uv run pytest` | 61 passed (fake LLM and embeddings) |
| ai-agent ruff / format / mypy / OpenAPI | | pass |
| web lint, typecheck, build | `npm run ...` | pass |
| web unit tests | `npm test` | 35 passed (3 files) |

## Claims from the previous report

- "240/240 platform-api tests": **false** at the pushed commit. The failing assertion reads a key
  the endpoint has never returned. Fixed in `e29ba5a`; the scenario file then passes.
- "61/61 ai-agent", "29/29 n8n": reproduced.
- Real-model AI evaluation (Qwen3): **not verified**; Ollama is not installed on this host.
- Helm: **not verified**; `helm` is not installed on this host.
- `audit/CONTRADICTION_REGISTER.csv` entries are still marked `IN_PROGRESS`.
