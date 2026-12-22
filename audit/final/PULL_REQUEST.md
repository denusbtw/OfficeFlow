OfficeFlow 1.0 completion: fixes, screens and verification (not release ready)

## Changes
- Core: offboarding, Module SDK validation, rate-limit and webhook fixes, request cap below the database pool; migrations 0013 (repaired) and 0014.
- Modules: double booking, refund and substitution accounting, event rescheduling, recurring bookings across DST.
- AI: works against the real booking module; unknown outcomes are reported as unknown; resume endpoint.
- Ops: n8n works under the shipped settings; restore verifies checksums and keeps ownership.
- Web and Mini App: screens for the four modules in English and Ukrainian.

## Verification (local)
platform-api 292, ai-agent 69, web 114, n8n 32 tests pass; 11 browser scenarios pass, 1 skipped; no axe violations in 77 views; 100 concurrent clients without errors.

## Release readiness
Not release ready. Independent AI audit: 63.5/100 (before its P2 findings were fixed, not rescored). No license file, module boundaries still crossed, real LLM not re-run, Helm not installed on a cluster, GitHub Actions not yet run. Details: `audit/final/FINAL_RELEASE_READINESS.md` and `REMAINING_BLOCKERS.md`.

🤖 Generated with [Claude Code](https://claude.com/claude-code)
