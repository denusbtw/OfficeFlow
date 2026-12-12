# ADR-0019: Observability (metrics, logs, alerts, dashboards)

Status: accepted (slice 15)

## Context

Operators need to know, without reading code, whether the API answers, whether the outbox and
webhook queues drain, whether scheduled jobs and calendar sync keep up, and whether the LLM is
reachable. The system already has a correlation id per request (ADR-0001) and stores delivery
state in PostgreSQL. It must stay deployable on a laptop (compose) and on Kubernetes (ADR-0020).

## Decision

- **Metrics:** `prometheus-client` (0.26) in the platform API, the outbox worker and the AI
  service, each with its own registry, exposed as `/metrics` outside `/api/v1`.
  - HTTP: `officeflow_http_requests_total{method,route,status}` and a latency histogram. `route`
    is the **route template** (`/events/{event_id}`), never the raw path, so cardinality is bounded
    and no ids or personal data end up in labels. Unmatched paths are labelled `unmatched`.
  - Business: error codes (`officeflow_business_errors_total{code}`), failed logins, booking
    conflicts, outbox/webhook/channel delivery results, job runs. The AI service adds runs by kind
    and status, LLM calls and latency, tool calls by tool name, indexing results.
  - Backlog gauges (pending/dead deliveries, failed jobs, open calendar sync issues) are read at
    scrape time with a 2 s statement timeout; a DB problem logs a warning and drops these series
    instead of failing the scrape.
  - LLM health: `/llmz` and `officeflow_ai_llm_up` (probe cached 30 s). It is deliberately **not**
    the readiness probe: an LLM outage must not take knowledge search and history down.
- **Protection of /metrics:** optional bearer token (`OFFICEFLOW_METRICS_TOKEN`,
  `AI_METRICS_TOKEN`, compared in constant time). In Kubernetes the Ingress does not route it and a
  NetworkPolicy limits scraping to the monitoring namespace.
- **Logs:** JSON lines on stdout (`OFFICEFLOW_LOG_FORMAT=json|text`), with `correlation_id` taken
  from a contextvar set by the correlation middleware. No request bodies, no cookies, no tokens.
- **Alerts** (`infrastructure/monitoring/prometheus/alerts.yml`, checked with promtool): API 5xx
  ratio, p95 latency, outbox backlog, dead deliveries, failing jobs, calendar sync issues, login
  failure spike, LLM down.
- **Dashboards:** three provisioned Grafana dashboards (API, integrations, AI service).
- Compose profile `observability` runs Prometheus 3.17 and Grafana 13.4 on localhost only.

## Consequences

- Metrics are per process; with several replicas, Prometheus aggregates (the dashboards use
  `sum by`). Backlog gauges are global and identical across replicas - use `max`, not `sum`.
- No tracing yet. OpenTelemetry is the natural next step; the correlation id already crosses
  platform -> AI service -> n8n.
- Not verified here: scraping inside a real cluster (the chart is validated with helm lint,
  helm template and kubeconform only, see ADR-0020).
