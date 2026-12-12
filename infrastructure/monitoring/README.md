# Monitoring

Design: [ADR-0019](../../docs/adr/0019-observability.md).

```bash
make obs-up    # Prometheus http://localhost:9090, Grafana http://localhost:3000 (admin / $GRAFANA_ADMIN_PASSWORD)
```

| Path | What |
|---|---|
| `prometheus/prometheus.yml` | Scrapes platform-api:8000, outbox-worker:9101, ai-agent:8100 (`/metrics`) |
| `prometheus/alerts.yml` | 8 rules: API 5xx ratio, p95 latency, outbox backlog, dead deliveries, failing jobs, calendar sync issues, login failure spike, LLM down |
| `grafana/dashboards/*.json` | Platform API, Integrations (outbox/webhooks/jobs/channels), AI service |

If `OFFICEFLOW_METRICS_TOKEN` / `AI_METRICS_TOKEN` are set, add
`authorization: {credentials: <token>}` to the scrape jobs. Alertmanager is not configured:
routing (e-mail, Telegram, on-call) is an operator decision. Validate with
`promtool check config prometheus/prometheus.yml`.
