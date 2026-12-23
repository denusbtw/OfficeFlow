# ADR-0025: Compose-First Deployment, DR Drills, and n8n Hardening

**Status:** Accepted, updated for the release candidate
**Date:** 2026-12-21  
**Extends:** ADR-0010, ADR-0016, ADR-0020  
**Related Defects:** D-055, D-056, D-057, D-058, D-064, D-065, D-066, D-067

---

## Decision

Compose is the primary single-host deployment. The core runs without AI, n8n,
mail or monitoring. Helm validation does not establish a successful cluster deployment.

The platform outbox owns retry scheduling. The receiver verifies signed requests,
rejects stale timestamps and checks the delivery ID. The two webhook workflows
return HTTP 204 only after the required downstream operations succeed or a completed
delivery is recognized. The earlier proposal to acknowledge immediately was superseded.
The sender allows five seconds. Synchronous outbound calls use bounded attempts.
The scheduler, digest and error workflows remain optional integrations.

## Consequences

A failed response can cause another attempt. The last 1,000 handled IDs reduce
duplicates. A crash between an external effect and recording its ID can still
duplicate delivery. No exactly-once guarantee is implied. See [workflow documentation](../../automation/n8n/README.md).

Run scripts/dr_verify.py with --previous-root pointing to the trusted prior checkout
to test a populated upgrade, backup validation, separate-target recovery and
authenticated reads and writes. Timings are measurements of that drill. Backup
frequency and operational recovery targets require independent monitoring.
