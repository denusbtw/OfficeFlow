# OfficeFlow Helm chart

Design and trade-offs: [ADR-0020](../../../../docs/adr/0020-deployment-and-ci.md).

```bash
# Secrets first (keys are listed in values.yaml next to each existingSecret)
kubectl -n officeflow create secret generic officeflow-platform \
  --from-literal=OFFICEFLOW_DATABASE_URL='postgresql+psycopg://...' \
  --from-literal=OFFICEFLOW_SECRETS_KEYS='k1:<base64 32 bytes>'
kubectl -n officeflow create secret generic officeflow-ai \
  --from-literal=AI_DATABASE_URL='postgresql+psycopg://...'

helm upgrade --install officeflow . -n officeflow -f values-production.yaml \
  --set image.registry=ghcr.io/<owner> --set image.digest=sha256:...   # or image.tag
```

Local (kind/k3d): build the three images, tag them `officeflow-<name>:local`, load them into the
cluster, then `helm upgrade --install officeflow . -f values-local.yaml`. The local profile
creates its own secrets and uses the deterministic test model.

Check without a cluster:

```bash
helm lint . -f values-production.yaml --strict
helm template of . -f values-production.yaml | kubeconform -strict -summary
```

| Value | Default | Meaning |
|---|---|---|
| `global.environment` | production | development, staging or production (enables guard rails) |
| `image.registry` / `image.tag` / `image.digest` | ghcr.io/example / appVersion / - | digest wins |
| `ingress.host`, `ingress.tls.*` | officeflow.example.com, TLS on | TLS is mandatory in production |
| `platformApi.config.*` | see values.yaml | non-secret settings, `OFFICEFLOW_` prefix added |
| `aiAgent.config.*` | Ollama in cluster | LLM and embedding endpoints |
| `worker.replicas` | 1 | safe to scale (SKIP LOCKED + advisory locks) |
| `networkPolicy.*` | on | ingress controller and monitoring namespaces |
| `n8n.enabled` | false | internal only, port-forward for the editor |
| `migrations.enabled` | true | pre-install/pre-upgrade hook Jobs |
