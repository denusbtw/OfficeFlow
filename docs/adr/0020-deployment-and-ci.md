# ADR-0020: Kubernetes deployment (Helm) and continuous integration

Status: accepted (slice 15)

## Context

Compose (ADR-0001) covers a laptop. A company deployment needs rolling updates, migrations that
run once before new code, health-based traffic, secrets kept out of the chart, and a repeatable
quality gate on every change. There is no remote repository or registry yet; nothing may be
pushed from this work.

## Decision

### Helm chart (`infrastructure/kubernetes/helm/officeflow`)

- Workloads: `web` (nginx, static files only), `platform-api`, `outbox-worker` (same image,
  `python -m app.worker`), `ai-agent`, optional `n8n` (internal, PVC, `Recreate`).
- **PostgreSQL and the LLM are external.** Running a stateful database inside the app chart mixes
  lifecycles; use a managed service or an operator. The AI database must already have the `vector`
  extension (created by the DBA).
- **Migrations are `pre-install,pre-upgrade` hook Jobs** (alembic; `app.manage migrate`). A failed
  migration fails the release before any new pod starts. Expand/contract migrations remain the
  authors' responsibility so old pods keep working during a rollout.
- **Routing:** one Ingress, one origin: `/api/v1/ai` and `/api/v1/knowledge` -> AI service,
  `/api/v1` -> platform, `/` -> web. `/metrics`, `/healthz`, `/readyz` are outside `/api/v1` and
  are never routed. The web pod gets a ConfigMap `default.conf` without the API proxy blocks that
  the image carries for compose; security headers and CSP are the same.
- **Secrets:** each workload reads an `existingSecret` via `envFrom` (platform, AI and n8n secrets
  are separate, so the AI pod never sees platform keys). `localSecrets.create` exists for laptop
  clusters only and is rejected in production.
- **Safety defaults:** non-root, read-only root filesystem, all capabilities dropped,
  `RuntimeDefault` seccomp, no service-account token, resource requests and memory limits,
  `maxUnavailable: 0` rolling updates, PDBs when replicas > 1, NetworkPolicies (API reachable from
  the ingress namespace, the AI service and n8n; metrics only from the monitoring namespace).
- **Guard rails in templates:** production refuses `LLM_PROVIDER=fake`, cookies without `Secure`,
  an Ingress without TLS, and chart-created secrets.
- Profiles: `values-local.yaml` (kind/k3d, local images, fake model), `values-staging.yaml`,
  `values-production.yaml` (digest-pinned images expected from the release pipeline).
- Scraping uses `prometheus.io/*` pod annotations. A `ServiceMonitor` is not shipped to avoid a
  hard dependency on the Prometheus Operator CRDs.

### CI (`.github/workflows`)

One workflow per component with path filters, `contents: read` permissions, concurrency
cancellation, and job timeouts:

- `platform-api`: ruff check + `ruff format --check`, mypy, OpenAPI drift check, pytest on
  PostgreSQL 16, Alembic upgrade -> downgrade base -> upgrade, n8n workflow checks, pip-audit on
  the hashed lock export, image build.
- `ai-agent`: the same on pgvector, plus the deterministic evaluation suite.
- `web`: ESLint, regenerated API types must match the contracts, typecheck, vitest, build,
  `npm audit --audit-level=high`, image build.
- `deploy-config`: helm lint/template + kubeconform for all three profiles, negative tests for the
  production guard rails, compose config for all profiles, promtool, actionlint.

**mypy is a ratchet:** it was introduced with 85 (platform) and 71 (AI) existing errors, mostly
`Optional` narrowing and SQLAlchemy typing. Modules that had errors are listed under
`[[tool.mypy.overrides]] ignore_errors`; every other module, and every new one, is checked. The
list may only shrink.

**Images are built, not pushed.** Publishing to GHCR (`ghcr.io/<owner>/officeflow-*`) needs a
repository, `packages: write`, and a decision on signing (cosign) and SBOM attestation; it belongs
in a release workflow triggered by tags, deploying by digest.

## Consequences

- The chart was validated with `helm lint --strict`, `helm template` and kubeconform (Kubernetes
  1.31 schemas), and the images were run under the same restrictions with plain Docker
  (read-only root, uid 10001/101, no capabilities). A real cluster install was **not** done: kind
  could not start inside the sandbox container (kubeadm init failed).
- Workflows were checked with actionlint only; they have never run on GitHub.
- Action versions are pinned to major tags. Pinning to commit SHAs (with Dependabot) is the
  stricter supply-chain option once the repository exists.
