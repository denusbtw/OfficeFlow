# CI

Workflows and the reasons behind them: [ADR-0020](../docs/adr/0020-deployment-and-ci.md).
[Release checks](../audit/final-release/TEST_EXECUTION_RESULTS.json) link to the individual GitHub Actions runs.

| Workflow | Triggers on | Checks |
|---|---|---|
| `platform.yml` | platform, n8n, demo data, contract | ruff, format, mypy, OpenAPI drift, pytest, migration roundtrip, n8n checks, pip-audit, image build |
| `ai.yml` | AI service, its contract | ruff, format, mypy, OpenAPI drift, pytest (pgvector), evaluation suite (test model), pip-audit, image build |
| `web.yml` | web app, contracts | ESLint, generated types up to date, typecheck, vitest, build, npm audit, image build |
| `deploy-config.yml` | infrastructure, workflows | helm lint/template + kubeconform (3 profiles), guard-rail negatives, compose config, promtool, actionlint |
| `e2e.yml` | eligible PRs, weekly, manual | core and full Compose browser tests, n8n delivery, upgrade and recovery |

Images are built but never pushed. To publish later: a tag-triggered release workflow with
`permissions: packages: write`, `docker/login-action` to `ghcr.io`, push by digest, sign with
cosign, attach an SBOM, then deploy the chart with `--set image.digest=...`.

Reproduce locally: `make lint`, `make test`, `make test-ai`, `make test-web`, and
`uv run --project services/platform-api python scripts/export_openapi.py platform --check`.
