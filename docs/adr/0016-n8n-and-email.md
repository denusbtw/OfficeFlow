# ADR-0016: n8n integration workflows and e-mail delivery

Status: accepted (slice 12)

## n8n

**Contracts only.** n8n reacts to OfficeFlow's signed outbound webhooks and calls
the public REST API with an organization API token (scopes per workflow). It
has its own database (`officeflow_n8n`) and role. The init script revokes
`CONNECT` on the business database from `PUBLIC`; that was verified in compose:
the n8n role is refused. Business rules are never re-implemented in workflows.

**Workflows** (`automation/n8n/workflows`, n8n JSON, version-controlled):
event announcement, vendor order preparation, integration failure digest,
approval reminder, food deadline reminder. Chat messages contain only group-safe
data: titles and times, counts instead of amounts or names.

**Reliability.** The webhook node passes the raw body, and a Code node checks
the Standard Webhooks signature with a timing-safe compare and a 5-minute
timestamp tolerance. The workflow answers 204 only after its side effects
succeed. On error OfficeFlow retries with backoff and finally dead-letters
(ADR-0010). Handled webhook ids are remembered in workflow static data (last
1000), so redeliveries are acknowledged without repeating side effects.
Successful executions are not stored.

**Credentials.** Credentials are referenced by name: the n8n credentials
"OfficeFlow API token" (Header Auth) and "OfficeFlow SMTP" live encrypted in n8n.
Only the webhook secret and target addresses come from the environment, because
Code nodes cannot read credentials. The JSON contains no secrets, and tests
enforce that.

**Internal target.** Tenant webhooks must be https to public addresses (SSRF
guard). The operator can declare exact `host:port` internal receivers with
`OFFICEFLOW_WEBHOOK_INTERNAL_TARGETS=n8n:5678`. Any tenant can then point a
subscription there, but n8n rejects deliveries not signed with the configured
organization's secret.

**Scope decision: one organization per workflow set.** Signature secret and API
token are per organization. Serving several organizations from one n8n needs a
workflow copy per organization (different webhook path and env names) or a
secrets map. Deferred until a second tenant needs it.

**Not moved to n8n:** calendar sync (ADR-0014), Telegram and e-mail delivery,
reminders and deadline locking. They need transactional state and stay in the
platform worker. n8n handles hand-offs and digests around them.

**Licence:** see `docs/n8n-licensing.md`. SUL is not open source, and SaaS use
needs clarification.

**Verification:**
- Unit checks for every workflow.
- Code nodes executed under Node.js with signatures from the platform's own signer.
- The event-announcement workflow was imported, published and executed in the
  real `n8nio/n8n:3.5.6` image against mock services: valid webhook gave 204 and
  one chat post; a redelivery gave 204 without a second post; a bad signature
  failed.
- In compose, n8n started on its own Postgres database, became ready and
  imported all five workflows.
- The other four workflows were imported but not executed.

## E-mail

**Queue + worker,** like Telegram. The `email.direct` consumer sends the in-app
notification recipients an e-mail, restricted to active human members who did
not opt out (`/auth/me/preferences`). Invitations are e-mailed when e-mail is
on. Rows are unique per outbox delivery and address. 4xx, disconnects and
timeouts retry with backoff; 5xx and refused recipients are dead-lettered.

**Secrets in mail.** The invitation link carries the invitation token. The body is
stored AES-GCM-encrypted (ADR-0012), and the plaintext is wiped after sending or
dead-lettering. Subjects are stripped of CR/LF (header injection). Messages
carry `Auto-Submitted: auto-generated`.

**Modes.** `off` (default), `console` (log recipient and subject, development
only), `smtp` (STARTTLS by default, implicit TLS or plain; a password over a
plain connection is refused outside development).

Not done: HTML templates and localisation; bounce processing; a real SMTP
server run (tests use a fake connection).
