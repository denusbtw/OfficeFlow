# Catering API (private MOCK)

The Food module remains the source of truth. Submitting a fulfillment group through
the normal API emits `food.group_submitted`. A tenant-scoped OfficeFlow webhook
delivers the signed event to the bridge. The bridge reads the group's actual CSV
export and organization currency, validates the totals, and submits only the vendor,
delivery time, aggregated dishes, quantities, and prices to the local mock. Session
titles, account identifiers, free-text order notes and dietary notes are excluded.
No real vendor, payment, SMTP or Telegram call is made by this integration.

## Running an opt-in demonstration

Use the existing Platform API Python environment (FastAPI, httpx, Pydantic and
Uvicorn) and start each factory in a separate process from this directory.
Both default examples bind to loopback. To run inside a private Docker network use
internal-only service names, **without published ports or tunnel routes**.

1. Choose a synthetic tenant and an organization-scoped OfficeFlow API token with
   only `food.manage_session`: the existing CSV export requires organizer/manager
   access. Do not use a global admin or end-user password.
2. As the tenant administrator, create a webhook subscription using
   `POST /api/v1/webhooks` with event type `food.group_submitted` and the exact private
   URL of the bridge ending in `/webhooks/catering`. Use the existing internal-target
   allowlist for that single host and port if required; keep public target restrictions
   enabled. Store the returned signing secret privately. The existing n8n procurement
   email workflow is separate and unmodified; never point its email at a real vendor
   for a synthetic demonstration.
3. Keep the config, credentials and ledger **outside the checkout**, in an
   operator-only directory, using restricted OS permissions. Set
   `CATERING_KEYS_FILE` to a JSON file mapping each authorized synthetic organization
   UUID to `{"submit": "<unique random secret>", "operator": "<different random secret>"}`.
   Generate at least 32 random bytes for each credential; never reuse a credential
   between organizations. Set `CATERING_LEDGER_PATH` to a persistent SQLite file.
   Start `python -m uvicorn catering_mock:factory --factory --host 127.0.0.1 --port 8761 --no-access-log`.
4. Set `CATERING_BRIDGE_CONFIG_FILE` to a separate private JSON file with:
   `organization_id`, `webhook_secret`, `officeflow_api` (includes `/api/v1`),
   `officeflow_token`, `provider_url`, and `provider_submit_token`. The bridge never
   receives the operator credential. Allowed hosts are loopback or the dedicated
   private service names `platform-api` and `catering-mock`. Start
   `python -m uvicorn catering_bridge:factory --factory --host 127.0.0.1 --port 8762 --no-access-log`.
   Loopback refers to the calling process's network namespace; for a containerized
   OfficeFlow use internal service-to-service networking instead of localhost.
5. For a clean end-to-end demonstration choose a **MANUAL** synthetic vendor. Place
   an employee food order in OfficeFlow, close and finalize the session, then submit
   that vendor's fulfillment group. Allow the existing outbox worker to process
   it. Confirm the OfficeFlow subscription reports DELIVERED and check the
   provider receipt/history below. Do not confuse a webhook delivery with food
   delivery. The Food module's pre-existing `SIMULATED` adapter is independent.

## Vendor HTTP contract

All routes use tenant-specific bearer authentication. Under
`/v1/organizations/{organization_id}/orders`:

- **POST** (submit key, header `Idempotency-Key: <group UUID>`): amount fields are
  integer minor units; items, subtotal, fee and total must reconcile. New: 201
  and `MOCK-…` reference; identical repeat: 200 and the same reference; changed
  order with the same key: 409. Acceptance and receipt are committed atomically.
- **GET /{group_id}**, **GET /{group_id}/history** (submit/operator): persisted
  receipt, order and current status, or up to 100 chronological status/attempt records.
- **POST /{group_id}/simulate-unavailable-once** (operator, before submission):
  next submission returns 503; existing OfficeFlow outbox retry/backoff handles recovery.
- **POST /{group_id}/status** (operator): JSON `{"status":"PREPARING"}`, then
  DISPATCHED, then DELIVERED. CANCELLED is allowed before dispatch. An identical
  current status is a no-op. Status is strictly labeled **MOCK**; it cannot mark an
  OfficeFlow order delivered, charge money, or assert external service health.

## Verification

`python -m pytest automation/catering/test_catering_contract.py` checks provider
and bridge contracts. From `services/platform-api`, run
`python -m pytest tests/test_catering_outbox.py` **only with
OFFICEFLOW_TEST_ADMIN_URL pointed to a disposable PostgreSQL**: this project's
test harness creates and drops its test database. The E2E executes normal business
operations, signed webhook delivery over real loopback HTTP, fault/retry, deduplication,
tenant controls, delivery transitions, and persistence after mock provider recreation.
