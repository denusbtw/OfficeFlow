# OfficeFlow 1.0 — Execution Next Actions

1. Finalize Phase 0 baseline report once `platform-api` full pytest completes.
2. Execute Workstreams 1 & 2 (`services/platform-api`):
   - Core/SDK: `DEFAULT_GROUP_EVENTS` move (D-004), `/modules/manifest`, module-to-module semver compat, `health_check` hook, second example module (`visitor_log_module`), `org_units` (branches/offices/floors/teams), append-only audit trigger, RLS defense-in-depth, mypy strict cleanup, module independence matrix test.
   - Events: QR check-in token/verify workflow (`EV-06`), ICS export (`EV-15`).
   - Booking: Booking approval workflow (`PENDING_APPROVAL`, approve/reject), department quotas & priorities (`BK-07`).
   - Food: Per-line dietary notes + session timezone (`D-037`), offboarding session handover (`CO-09`).
   - Finance: Cost centers & projects (`FN-02`), Invoices (`FN-09`), Paid/Reconciled lifecycle (`FN-10`, `FN-11`), Historical exchange rates (`FN-12`), Tax snapshot persistence on requests (`FN-13`, `D-038`), Pending budget pipeline (`D-044`).
   - Migration `0016` + upgrade-with-data test + OpenAPI contract export.
3. Integrate Agent D deliverables (`services/ai-agent` dynamic tools, real streaming, async ingestion + HNSW, 200-scenario real Ollama eval, n8n hardening).
4. Execute Workstream 4 (`apps/web`): dynamic custom-module UI, all new feature UIs, full enterprise visual design system polish, EN/UK parity, Playwright visual + axe WCAG 2.2 AA verification.
5. Execute Workstream 5: full Docker Compose stack boot, real n8n 6-workflow E2E, 40 acceptance scenarios, concurrency & performance benchmarks, DR backup/restore drill, docs alignment, fresh-context independent review, final commit & GitHub PR.
