# ADR-0025: Compose-First Deployment, DR Drills, and n8n Hardening

**Status:** Proposed / Active  
**Date:** 2026-12-21  
**Extends:** ADR-0010, ADR-0016, ADR-0020  
**Related Defects:** D-055, D-056, D-057, D-058, D-064, D-065, D-066, D-067

---

## Context

Phase Zero operational review uncovered three major reliability and deployment mismatches:

1. **5s Webhook Timeout vs. 68s n8n Sync Retry Contradiction (`D-055`):** `platform-api` sets `webhook_timeout_seconds = 5.0` (`app/core/config.py:46`). Meanwhile `automation/n8n/workflows/event-announcement.json` and `vendor-order-preparation.json` use `responseMode: "responseNode"` placed *after* two downstream HTTP/email nodes configured with `timeout: 10000ms`, `maxTries: 3`, `waitBetweenTries: 2000–5000ms` (up to 68s total). Any downstream hiccup exceeds 5s, causing OfficeFlow to mark the attempt timed out and retry — resulting in duplicate company chat announcements or duplicate vendor procurement emails.
2. **DB Row Lock Held During Outbound HTTP (`D-056`):** `app/core/webhooks.py:352-390` holds a PostgreSQL `FOR UPDATE` row lock open across the entire outbound `httpx` call, tying up DB connections under slow or adversarial receivers.
3. **Deployment & DR Priorities (`D-064`–`D-066`):** The Helm chart has never been installed on a real cluster, while the target ~100-employee deployment runs cleanly on Docker Compose — yet Compose lacks a repeatable backup/restore DR script and Playwright E2E is absent from CI.

## Decision

1. **Compose-First Primary Deployment, Helm as Validated Scale-Out Option:**
   - Formally designate Docker Compose (`infrastructure/compose/docker-compose.yml`) as the primary production-ready deployment path for single-organization / ~100-employee self-hosted installations (with optional `--profile automation` for n8n and `--profile observability` for Prometheus/Grafana).
   - Keep the Helm chart linted and kubeconform-validated in CI, explicitly documenting the live-cluster smoke checklist required before production K8s rollout.
2. **Automated Backup & Restore DR Drill (`scripts/backup_restore_drill.py`):**
   - Provide a repeatable, zero-manual-step DR drill script that runs `pg_dump -Fc` on both `officeflow` and `officeflow_ai`, verifies dump checksums, restores into scratch databases, validates Alembic heads + key table row counts, and cleans up — enforcing measurable `RPO <= 24h` (daily scheduled dumps) and `RTO <= 15m`.
3. **Lease-Based Webhook Dispatch (No DB Lock Across HTTP):**
   - Refactor `app/core/webhooks.py` delivery dispatch to: (a) claim due rows in a short transaction by setting a lease (`locked_until = now + lease_ttl`) and committing immediately; (b) execute SSRF-checked `httpx` POST outside any DB transaction; (c) update delivery outcome (`DELIVERED`, retry backoff, or `DEAD`) in a second short transaction.
   - Pin/verify resolved peer IP on connect to close DNS rebinding TOCTOU (`D-058`).
4. **Hardened n8n Webhook Workflows (Fast `202 Accepted` + Delivery-ID Deduplication):**
   - Move `Respond 202` immediately after HMAC signature verification + timestamp freshness check + delivery-ID (`X-OfficeFlow-Delivery-Id`) deduplication, so n8n acknowledges OfficeFlow in <200ms (well under the 5s timeout) before running downstream retries asynchronously.
   - Add automated n8n pytest assertions enforcing that no webhook workflow places blocking multi-retry HTTP/SMTP nodes ahead of `respondToWebhook` and that delivery-ID deduplication is present.
5. **CI & Alerting Completeness:**
   - Wire the Playwright E2E suite (or Compose smoke + E2E workflow) into `.github/workflows/`.
   - Provide an Alertmanager routing template and Prometheus alerts for Ollama timeouts/latency and aged `booking.calendar_sync_issues` / `SYNC_ERROR` reservations.

## Consequences

- **Positive:** Eliminates duplicate webhook side effects, removes DB pool exhaustion under slow webhook receivers, guarantees repeatable disaster recovery, and aligns operational complexity with a ~100-employee team.
- **Negative:** Fast `202 Accepted` in n8n means downstream chat/SMTP failures are tracked inside n8n's error workflow + `integration-failure-digest` rather than as HTTP 5xx back to OfficeFlow's webhook sender — which is cleaner and prevents blind replay storms.
