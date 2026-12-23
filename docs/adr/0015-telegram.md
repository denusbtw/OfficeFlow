# ADR-0015: Telegram bot, account linking, Mini App sign-in

Status: accepted (slice 11)

## Context

Spec 6.3 and 20: Telegram is an extra interface. Identity must be linked to a
verified account, Mini App `initData` validated on the server, usernames never
used as identifiers, group membership must grant nothing, and private data must
stay out of group chats. The default test suite must not need a real Telegram.

## Decisions

**One bot per deployment.** Organizations do not bring their own bot; they
connect group chats to the platform bot. Token, webhook secret and username come
from settings (`OFFICEFLOW_TELEGRAM_*`). Modes: `off` (default), `mock` (all
logic runs, outgoing sends are recorded as sent without network; development
only, refused elsewhere), `live`.

**Webhook trust.** `POST /api/v1/telegram/webhook` accepts an update only with
the `X-Telegram-Bot-Api-Secret-Token` header equal to the configured secret
(constant-time compare, 32+ chars, set via `setWebhook secret_token`). Update ids
are recorded; Telegram's redeliveries are processed once.

**Linking needs both sides.** The signed-in web user creates a one-time code
(stored hashed, 10 min, one live code per user) shown only inside a deep link
`t.me/<bot>?start=<code>`. `/start <code>` in a private chat only *claims* it
with the sender id from the verified update. The link is created when the user
confirms in the authenticated web session, which shows the claiming Telegram
name. An intercepted link therefore cannot silently attach someone else's
Telegram; a second claimant is refused; a new code discards an unconfirmed
claim. One Telegram id ↔ one user (unique both ways). Unlink from the web or
`/unlink`. A password reset also unlinks, because a stolen session could have
created the link, and the owner gets an e-mail about every new link. All of this
is audited.

**Mini App sign-in.** `POST /auth/telegram/mini-app {init_data}` verifies the
HMAC-SHA256 signature (key = HMAC("WebAppData", bot token)) over the sorted data
check string, rejects duplicate keys, requires `auth_date` within
`OFFICEFLOW_TELEGRAM_INIT_DATA_MAX_AGE_SECONDS` (default 300) and not in the
future, and stores the hash so each initData is exchanged once (replay). The
Telegram id is taken only from the signed `user` field; `initDataUnsafe` and
client-supplied ids are never read. Result: an ordinary cookie session (+CSRF)
for the linked active user; tenant membership is checked per request exactly as
for web sessions. The Mini App then uses the same `/api/v1` contracts.

**Direct messages reuse notification recipients.** The `telegram.direct` outbox
consumer subscribes to every in-app notification type and calls the same module
builders, so who may see what is decided in one place. It sends only to active
members of the event's organization with a linked, unblocked account and
notifications on. Approval messages therefore go only to authorized approvers.

**Group messages are opt-in per renderer.** Modules register group-safe
renderers. So far: event published / cancelled / changed, only for
`ORGANIZATION`-visible events, title and local time only (no description,
location, participants, budget). Finance never has a group renderer. An admin
(`integrations.manage_telegram`, not grantable to API tokens) creates a one-time
`/connect@<bot> <code>`; whoever posts it in a group binds that chat to the
organization. A chat can be active for one organization only. The bot answers
nothing else in groups. Removing the bot revokes the destination.

**Delivery queue.** Consumers write rows to `integration.telegram_messages`
(unique per outbox delivery and chat, so consumer retries do not duplicate);
the worker sends them one by one with SKIP LOCKED, honours `retry_after` on 429,
backs off on 5xx/network, marks 400/404 dead, and on 403 marks the account
blocked (or the destination revoked). The bot token is in the request URL, so
URLs and exception texts are never logged or stored. Plain text, no
`parse_mode`: user-provided titles cannot inject markup.

**Retention.** The cleanup job removes used/expired codes, replay records,
update ids older than 2 days and sent/dead messages past the outbox retention.

## Not done

- Live run against Telegram (needs a bot token and a public HTTPS URL).
- The Mini App frontend itself (slice 14, with the web frontend).
- Food-session "opened" notifications: the food module emits no such event yet.
- AI interactions in the bot (slice 13).
