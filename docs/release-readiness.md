# Release status

**OfficeFlow 1.0 is not released and is not ready for production.** It is suitable for a supervised
demonstration with synthetic data and controlled providers. This page is the only list of open
limitations; other documents link here. What each requirement is checked by is in
[requirements-traceability.csv](requirements-traceability.csv), how to run the checks in
[testing.md](testing.md).

## Needs an owner or an outside party

| Blocker | What is missing |
|---|---|
| License | No `LICENSE` file, so nobody may legally reuse the code ([options](licensing-decision.md)) |
| Live providers | Google Calendar, SMTP and Telegram ran only against mocks and local receivers |
| Tax rules | No qualified person has checked them; the platform refuses them for official filing |
| Security | Only an [internal review](../audit/security-review.md); no independent penetration test |
| Kubernetes | The chart passes lint, template and schema checks; it was never installed on a cluster |
| Pilot | No organization has used the product |
| Signup | Anybody can create an organization, and signup tells whether an address is registered. Invitation-only signup would be a product change |

## Known failures and gaps

**Assistant**

- The last run against a real model (Qwen3 4B, commit `a243e12`) passed 196 of 200 cases. Failed:
  `kr-09` and `kr-30` (right source found, answer declined), `kr-22` (required acronym missing) and
  `ap-01` (a manager's approval limit attributed to Finance). The command requires every case to
  pass, so that run failed. Treat answers about policies as advisory.
- The AI service has changed since that run. It has to be repeated before the numbers describe the
  current code. CI runs the same cases with a deterministic test model, which says nothing about
  the quality of a real one.
- Settling the result of an interrupted run needs the permission the person has now, not the one
  they had when they confirmed.

**Telegram**

- When a group becomes a supergroup its chat id changes, and the group has to be connected again.
- The bot and the Mini App were never run inside Telegram.

**Catering and finance**

- `finance.approval_policy_steps` has no `organization_id` of its own and no row-level security
  policy; it is reached only through its policy, which has both.
- A budget milestone can be announced again after spending falls below it and rises.

**Calendar**

- `outlook_graph.py` is a client tested against a simulated service, without a way to switch it on ([ADR-0028](adr/0028-outlook-calendar-review.md)).

**Web app**

- Choosing a person offers the first 200 people of an organization only.
- Tables scroll sideways on a phone. Accessibility was checked automatically in Chromium only: no
  screen reader, no manual audit, no Firefox or Safari.

**Performance**

- An earlier load test failed its limit of 4 s at 100 clients: p95 was 5.4 s for resources and
  7.2 s for bookings ([record](https://github.com/denusbtw/OfficeFlow/blob/3854d9effeb66852bfa0a2e30975fdd74a16ac93/audit/final-release/CONCURRENCY_RESULTS.json)).
  Its script is gone and the code has changed since. A 20-second run of
  `scripts/load_test.py` at 100 clients gave p95 1.5 s without errors or double bookings
  (24 December 2026, one API replica, 4 CPUs shared with the database and the client). A subsequent
  20-second run against the 2-worker Docker Compose stack (`WEB_CONCURRENCY=2`, `500` people,
  `5,000` events, `20,000` bookings, `5,000` requests, `think=0`, shared Windows Docker Desktop VM)
  completed with `0.0%` unexpected errors, `0` lost/duplicated writes, `0` double bookings,
  `db_connections_max=66`, read p95 `3.25 s`, write p95 `3.49 s`, and `GET /resources/availability`
  p95 `3.17 s` (25 December 2026). These are different workloads from the retired script, so they do
  not close the earlier failure retroactively. No sustained multi-hour soak test exists.
