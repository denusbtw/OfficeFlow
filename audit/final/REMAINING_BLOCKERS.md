# Remaining blockers and gaps (2026-12-22)

## Needs the owner

- **License.** The repository has no LICENSE file (audit NEW-9, P1). Without one it is not open source.
- **Product decisions.** May an event be started weeks early (D-025)? How should a company-funded
  food order without a finance category be booked (NB-19)? Should sign-up keep revealing that an
  e-mail is registered, and members see each other's e-mails (D-013, D-014)?
- **Legal.** Ukrainian tax rules are not verified; tax fields are not stored on requests (D-038).
- **Live credentials.** Telegram initData, Google Calendar, real SMTP.

## Engineering, open

- Module boundaries: modules still import each other's services (D-027, D-033, D-034, D-041, AR-16).
- Real local LLM not re-run after the AI fixes; evaluation is 26 cases, not 200; answers are not
  streamed from the model; document ingestion is synchronous.
- Missing features: cost centres, projects, invoices, reconciliation, exchange rates, CSV import
  for finance and food, QR check-in, event archiving and reports, booking approvals and
  department quotas, password change/reset, module-supplied UI and AI tools.
- Notifications and status reasons are English only.
- Helm was rendered but never installed on a cluster. No production-mode boot.
- Four of six n8n workflows were not run in real n8n; one e-mail step has no timeout.
- GitHub Actions has not run on this branch.
- Lower-severity items: see the closure matrices and `INDEPENDENT_FINAL_AUDIT.md`.

## Evidence required by the mission and not produced

Second-order set of 300 questions; requirements traceability matrix; domain ownership, invariant and
state machine registers for the final code (earlier versions are in `audit/`); architecture and ADR
index updates; cross-module E2E, concurrency, RAG, module-independence, localization, deployment and
recovery result files; dependency license review; before/after comparison; evidence manifest.
159 of the 208 earlier questions were never re-verified, and most of the 25 mandatory end-to-end
scenarios are covered only by API-level tests or not at all.
