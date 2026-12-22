# Next actions, in order

1. Owner: choose a license.
2. Open the pull request from `reengineering/v1-final-completion` and get the workflows green.
3. Replace cross-module imports with facades in core, with a boundary test (D-027/033/034/041).
4. Re-run `make eval-ai` and `scripts/e2e_platform.py` with a real local model.
5. Install the Helm chart on a throwaway cluster in production mode.
6. Build the missing finance and events features listed in `REMAINING_BLOCKERS.md`.
7. Re-run the independent audit; the current scores predate the last fixes.

To resume: tests need PostgreSQL (`OFFICEFLOW_TEST_ADMIN_URL`, `AI_TEST_ADMIN_URL`); the stack runs
with `infrastructure/compose/docker-compose.yml`.
