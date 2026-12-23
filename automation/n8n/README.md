# OfficeFlow n8n workflows

n8n is the integration runtime for work around the platform: announcements,
vendor order hand-off, scheduled digests, reminders, and DLQ error alerting. Business
rules stay in the platform API; workflows only react to signed webhooks and call the
public REST API with an organization API token (ADR-0016). They never touch the
OfficeFlow database.

| File | Trigger | Does |
|---|---|---|
| `workflows/event-announcement.json` | webhook `events.event_published`, `events.event_updated`, `events.event_reminder` or `events.event_cancelled` | Verifies the `v1,` signature + UUID, fetches the event via API, posts title + time to a chat webhook for organization-wide events only. |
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
| `OFFICEFLOW_CHAT_PROVIDER` | `SLACK` (default) or `TEAMS` for Microsoft Teams Workflows Adaptive Card envelope; event-announcement only. |
| `OFFICEFLOW_CHAT_ORG_ID` | Pin the event-announcement workflow to this organization UUID; use a separate per-tenant subscription, signing secret, API credential and destination. |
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

### Dedicated chat provider demo (no paid account)

The event-announcement workflow sends one provider per workflow deployment. The
scheduled finance/food workflows remain Slack-format; do **not** point them at a
Teams-only target. For simultaneous organizations/providers, use separate
isolated workflow deployments with distinct webhook paths, credentials and
signing secrets. Set `OFFICEFLOW_CHAT_ORG_ID` to the allowed org and configure
`OFFICEFLOW_CHAT_PROVIDER=SLACK` or `TEAMS` in its n8n container.
Only current organization-visible event titles and local start times are sent,
not notes, user names, registration lists or expenses. Define subscriptions for
each of the four supported event types; reminder delivery is opt-in.

`providers/chat_mock.py` is a stateful **MOCK**, not a Slack/Teams account.
It binds only loopback by default, uses SQLite, and never opens outbound
connections. Give `OFFICEFLOW_CHAT_MOCK_ROUTES_FILE` the path to a private JSON
array outside Git; each object contains `tenant`, `provider` (`slack` or
`teams`), `channel`, a unique write `key` and distinct operator `read_key`
(at least 32 URL-safe characters, generated with a secure random generator).
Optional `fail_first` (0–5) returns HTTP 503 for that many initial attempts per
delivery. No example credentials are provided. Launch locally:

    python automation/n8n/providers/chat_mock.py --port 9918 --db /local/private/chat.sqlite

The optional `automation/n8n/providers/compose.chat-mock.yml` overlay (base
`infrastructure/compose/docker-compose.yml` first, profile `chat-mock`) provides
a dedicated volume, private-only service, readiness check and mounted secret.
`GET /healthz` reports only service readiness, never delivery success.
For containerized n8n, run the mock on the same private integration network
with `--host internal-container`, a durable SQLite volume and a read-only
mount for the routes file. **Do not publish the port or expose it through the
Telegram tunnel.** Configure the callback URL privately as
`http://<internal-service>:9918/<provider>/hooks/<write-key>`; never print or
commit the full URL. The existing node supplies `X-OfficeFlow-Delivery`.
One persistent receipt is recorded per tenant/provider/channel/delivery, with
HTTP 409 for inconsistent duplicate content. Authenticated GET
`/<provider>/history` with `Authorization: Bearer <read-key>` returns its own
last 100 message/attempt rows (JSON, or HTML via `Accept: text/html`); the write
key cannot view history. Timestamps and status derive from actual local calls.
Remove the test DB and private route config when no longer needed. Idempotency
of this mock does not imply providers guarantee exactly-once live delivery.

**LIVE prerequisites, not validated by local tests:**
- Slack: install a Slack app with Incoming Webhooks in the dedicated test
  workspace, select the intended member-accessible channel and approve the
  webhook. Store the generated channel-scoped URL outside Git. See
  [Slack incoming webhooks](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/).
- Teams: use the **Workflows** app in the dedicated approved team/channel
  (the legacy Office 365 connector webhook is retired). Configure the webhook
  trigger and Adaptive Card post action; specify an owner/co-owner and an
  authentication policy approved by that tenant. A trigger requiring an
  Entra-authenticated caller also needs an appropriate n8n credential/config;
  a webhook URL alone is insufficient. See
  [Microsoft Teams incoming webhooks](https://learn.microsoft.com/en-us/microsoftteams/platform/webhooks-and-connectors/how-to/add-incoming-webhook).

The tests execute the saved workflow's code and actual local HTTP/SQLite
provider calls. They are not evidence of OfficeFlow->n8n live subscription
delivery, a real Teams/Slack post, or a working cloud credential.
