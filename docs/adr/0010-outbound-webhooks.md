# ADR-0010: Outbound webhooks

Status: accepted (slice 5)

## Context

The spec puts automation (n8n, external systems) outside the core. The core
already has a transactional outbox (ADR-0006). External systems need a push
channel that is reliable, verifiable and safe for a multi-tenant SaaS.

## Decision

- **Two stages.** Consumer `webhooks.fanout` reads outbox events and inserts one
  `integration.webhook_deliveries` row per matching active subscription
  (unique `(subscription_id, message_id)` makes replays idempotent). A sender in
  the worker (`send_due`) POSTs them. Every endpoint has its own retries
  (outbox backoff, 8 attempts) and DEAD state: a broken endpoint cannot block
  other endpoints or in-app notifications.
- **No empty work.** The outbox gained an optional emit-time `accepts` filter;
  the fan-out delivery is created only when the organization has an active
  subscription for that event type.
- **Format: Standard Webhooks** (standardwebhooks.com): headers `webhook-id`,
  `webhook-timestamp`, `webhook-signature: v1,<base64 HMAC-SHA256(id.ts.body)>`,
  secret `whsec_<base64>`. Off-the-shelf verifiers exist for most languages.
  `webhook-id` is the outbox event id and is stable across retries and
  redelivery, so receivers can de-duplicate. Delivery is at-least-once.
- **Thin payloads.** The envelope carries ids and the reason, the same payload as
  the outbox. No names, emails or amounts are pushed to third parties.
- **Secret handling.** Shown once on create/rotate; API shows the last 4 chars.
  Rotation keeps the previous secret signing alongside the new one for 24 h.
- **SSRF guard.** https only; no credentials in the URL; every resolved address
  must be globally routable (blocks loopback, RFC1918, link-local incl. cloud
  metadata, ULA, CGNAT); redirects are not followed; the check runs on create,
  update and before every send. Two settings relax it for local development.
- **Limits.** 10 subscriptions per organization (advisory-locked count);
  5 s timeout for the whole attempt; the answer body is not read.
- Management: `integrations.manage_webhooks`, granted to org_admin only.

## Consequences / known gaps

- DNS rebinding between our resolve and httpx's connect is still possible. The
  proper fix is connecting to the vetted IP (custom transport) or an egress
  proxy; not done.
- Secrets are plaintext in PostgreSQL (HMAC needs them). Envelope encryption with
  a KMS key is future work.
- The sender holds a row lock during the HTTP call (≤ 5 s); with many slow
  endpoints, throughput per worker is low. Acceptable at the target scale.
- No auto-disable of endpoints that fail for days; DEAD rows accumulate until
  cleanup (30 days).
- Receivers cannot call the API back: there are no API tokens yet.
