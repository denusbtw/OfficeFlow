# OfficeFlow n8n workflows

n8n is the integration runtime for work around the platform: announcements,
vendor order hand-off, scheduled digests, reminders, and DLQ error alerting. Business
rules stay in the platform API; workflows only react to signed webhooks and call the
public REST API with an organization API token (ADR-0016). They never touch the
OfficeFlow database.

| File | Trigger | Does |
|---|---|---|
| `workflows/event-announcement.json` | webhook `events.event_published` | Verifies the `v1,` signature + UUID, fetches the event via API, posts title + time to a chat webhook for organization-wide events only. |
| `workflows/vendor-order-preparation.json` | webhook `food.group_submitted` | Verifies the `v1,` signature + UUID, exports the order CSV via API, e-mails it to procurement. Confirmation stays a human action. |
| `workflows/integration-failure-digest.json` | hourly | Dead outbox deliveries + dead webhook deliveries across subscriptions + open calendar sync issues -> deduplicated ops e-mail, counts only. |
| `workflows/approval-reminder.json` | weekdays 09:00 | Counts finance requests in `PENDING_APPROVAL` and `PARTIALLY_APPROVED` waiting > 24 h -> chat reminder without amounts or names. |
| `workflows/food-deadline-reminder.json` | every 15 min | Organization-wide open food sessions closing within an hour -> one chat reminder each (recorded only after posting succeeds). |
| `workflows/error-dlq-handler.json` | n8n error trigger | Captures failed executions across workflows, redacts secrets, and e-mails ops (DLQ alert). |

## Setup (one organization per workflow set)

1. In OfficeFlow (org admin):
   - create an API token for n8n with the scopes the enabled workflows need:
     `events.view_organization` (announcement), `food.manage_session`
     (CSV export), `outbox.operate`, `webhooks.manage` and `bookings.manage_resources`
     (digest), `finance.view_reports` (approval reminder; adjust to the scope your
     finance policy grants for listing requests);
   - create a webhook subscription to `http://n8n:5678/webhook/officeflow-events`
     (type `events.event_published`) and `.../webhook/officeflow-food`
     (`food.group_submitted`). The platform must list `n8n:5678` in
     `OFFICEFLOW_WEBHOOK_INTERNAL_TARGETS` (operator setting) to allow this
     internal http target.
2. In n8n create the credentials referenced by name:
   - **OfficeFlow API token**: type *Header Auth*, name `Authorization`, value `Bearer <token>`;
   - **OfficeFlow SMTP**: type *SMTP*.
   Credentials live encrypted in n8n (`N8N_ENCRYPTION_KEY`), never in the JSON.
3. Set the environment variables below on the n8n container.
4. Start n8n once (it creates its own encryption keys on first start), then
   import: `n8n import:workflow --separate --input=/workflows`, configure
   `OfficeFlow - error DLQ handler` as the Error Workflow in n8n settings, and publish
   the workflows you use: `n8n publish:workflow --id=<id>`.

## Environment variables

| Variable | Used by |
|---|---|
| `OFFICEFLOW_API_URL` | all API calls, e.g. `http://platform-api:8000/api/v1` |
| `OFFICEFLOW_EVENTS_WEBHOOK_SECRET` | per-workflow secret for `event-announcement.json` (`whsec_...`; supports comma-separated dual-secret rotation; falls back to `OFFICEFLOW_WEBHOOK_SECRET`) |
| `OFFICEFLOW_FOOD_WEBHOOK_SECRET` | per-workflow secret for `vendor-order-preparation.json` (`whsec_...`; supports comma-separated dual-secret rotation; falls back to `OFFICEFLOW_WEBHOOK_SECRET`) |
| `OFFICEFLOW_WEBHOOK_SECRET` | shared fallback webhook secret (`whsec_...`, supports comma-separated dual-secret rotation) |
| `OFFICEFLOW_CHAT_WEBHOOK_URL` | chat posts (Slack/Mattermost-compatible `{"text": ...}` incoming webhook) |
| `OFFICEFLOW_TIMEZONE` | formatting times in chat messages (IANA name) |
| `OFFICEFLOW_AUTOMATION_FROM_EMAIL` | sender of workflow e-mails |
| `OFFICEFLOW_PROCUREMENT_EMAIL` | vendor order hand-off recipient |
| `OFFICEFLOW_OPS_EMAIL` | failure digest & DLQ alert recipient |

n8n settings the workflows rely on: `NODE_FUNCTION_ALLOW_BUILTIN=crypto` (signature
check and digest hashing) and `N8N_BLOCK_ENV_ACCESS_IN_NODE=false` (env access in
expressions and Code nodes). Compose and Helm ship with both. That is safe only because
n8n's database password and encryption key are mounted as files (`*_FILE`); keep secrets
other than the variables above out of the n8n environment.

## Reliability

OfficeFlow delivers webhooks at least once with retries and a 5 s delivery timeout
(ADR-0010). Webhook workflows verify the `v1,` HMAC signature and UUID payload first
(returning HTTP 401/400 on invalid requests instead of 500), keep synchronous outbound
calls fast (`timeout: 2000`, single attempt) so responses complete inside the 5 s window,
and answer 204 only after side effects succeed. Webhook ids are remembered after success
(last 1000), so retries of an already handled delivery are acknowledged without repeating
side effects. Timestamps older than 5 minutes are rejected (replay).

Successful executions are not stored (`saveDataSuccessExecution: none`).

## Tests

From `services/platform-api` (needs `node`):

    .venv/bin/pytest ../../automation/n8n/tests -q

`make e2e-n8n` additionally starts the real n8n service exactly as
`docker-compose.yml` ships it, against `tests/mock_officeflow.py` and Mailpit: the
announcement posts once per delivery and rejects a bad signature, and the vendor order
is e-mailed once. The four scheduled/error workflows are covered by the unit tests only.

The unit tests check structure (known node types, connections, reachability, semantic
version metadata), absence of hardcoded credentials and hosts, documented env vars, and
run the Code nodes under Node.js with signatures produced by the platform's own signer.

## Licence

n8n is distributed under the Sustainable Use License, not an OSI open-source
licence. See `docs/n8n-licensing.md` before offering OfficeFlow as a hosted
product that includes n8n.

### Controlled runtime checks

From services/platform-api run `uv run python ../../automation/n8n/tests/e2e.py --extended`.
The disposable Compose project imports all six workflows. Three test copies replace the
schedule trigger with a manual webhook so execution does not depend on wall-clock time.
A deliberately failing fixture invokes the original error trigger. The harness checks
delivery counts, reminder text, the digest total, signature rejection and duplicate handling.
OfficeFlow responses and chat are local fixtures. Mail goes only to Mailpit.
Calendar timing and external provider delivery require separate verification.
