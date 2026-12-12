# OfficeFlow n8n workflows

n8n is the integration runtime for work around the platform: announcements,
vendor order hand-off, scheduled digests and reminders. Business rules stay in
the platform API; workflows only react to signed webhooks and call the public
REST API with an organization API token (ADR-0016). They never touch the
OfficeFlow database.

| File | Trigger | Does |
|---|---|---|
| `workflows/event-announcement.json` | webhook `events.event_published` | Verifies the signature, fetches the event via API, posts title + time to a chat webhook for organization-wide events only. |
| `workflows/vendor-order-preparation.json` | webhook `food.group_submitted` | Verifies, exports the order CSV via API, e-mails it to procurement. Confirmation stays a human action. |
| `workflows/integration-failure-digest.json` | hourly | Dead outbox deliveries + open calendar sync issues -> ops e-mail, counts only. |
| `workflows/approval-reminder.json` | weekdays 09:00 | Counts finance requests waiting > 24 h -> chat reminder without amounts or names. |
| `workflows/food-deadline-reminder.json` | every 15 min | Open food sessions closing within an hour -> one chat reminder each. |

## Setup (one organization per workflow set)

1. In OfficeFlow (org admin):
   - create an API token for n8n with the scopes the enabled workflows need:
     `events.view_organization` (announcement), `food.manage_session`
     (CSV export), `outbox.operate` and `bookings.manage_resources` (digest),
     `finance.view_reports` (approval reminder; adjust to the scope your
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
   import: `n8n import:workflow --separate --input=/workflows` and publish the
   ones you use: `n8n publish:workflow --id=<id>` (n8n 3.x; the CLI applies it
   to a running instance shortly).

## Environment variables

| Variable | Used by |
|---|---|
| `OFFICEFLOW_API_URL` | all API calls, e.g. `http://platform-api:8000/api/v1` |
| `OFFICEFLOW_WEBHOOK_SECRET` | signature check (`whsec_...` from the subscription) |
| `OFFICEFLOW_CHAT_WEBHOOK_URL` | chat posts (Slack/Mattermost-compatible `{"text": ...}` incoming webhook) |
| `OFFICEFLOW_TIMEZONE` | formatting times in chat messages (IANA name) |
| `OFFICEFLOW_AUTOMATION_FROM_EMAIL` | sender of workflow e-mails |
| `OFFICEFLOW_PROCUREMENT_EMAIL` | vendor order hand-off recipient |
| `OFFICEFLOW_OPS_EMAIL` | failure digest recipient |

n8n settings the workflows rely on: `NODE_FUNCTION_ALLOW_BUILTIN=crypto` (signature
check), `N8N_BLOCK_ENV_ACCESS_IN_NODE=false` (env access in expressions and Code
nodes; keep secrets other than the ones above out of the n8n environment).

## Reliability

OfficeFlow delivers webhooks at least once with retries (ADR-0010). The workflow
answers 204 only after its work succeeded; a failure returns an error, so the
platform retries. Webhook ids are remembered after success (last 1000), so a
retry of an already handled delivery is acknowledged without repeating side
effects. Timestamps older than 5 minutes are rejected (replay).

Successful executions are not stored (`saveDataSuccessExecution: none`).

## Tests

From `services/platform-api` (needs `node`):

    .venv/bin/pytest ../../automation/n8n/tests -q

`make e2e-n8n` additionally runs the event-announcement workflow inside the real
`n8nio/n8n:3.5.6` image against `tests/mock_officeflow.py`: a valid signed
webhook gives 204 and one chat post, a redelivery gives 204 without a second
post, a bad signature fails.

The unit tests check structure (known node types, connections, reachability), absence of
hardcoded credentials and hosts, documented env vars, and run the Code nodes
under Node.js with signatures produced by the platform's own signer.

## Licence

n8n is distributed under the Sustainable Use License, not an OSI open-source
licence. See `docs/n8n-licensing.md` before offering OfficeFlow as a hosted
product that includes n8n.
