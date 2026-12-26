# Assistant in private Telegram chats (optional, off by default)

`telegram-ai.yml` adds a worker that answers questions in linked private chats with the existing AI
service. Answers are read-only. Two single actions can be switched on separately: answering an
invitation and cancelling one's own future booking, each confirmed with a button. Groups and unlinked
people are never served. It has not been run against Telegram.

| Flag | Allows |
|---|---|
| `OFFICEFLOW_TELEGRAM_AI_ENABLED` | Questions in a linked private chat |
| `OFFICEFLOW_TELEGRAM_RSVP_ENABLED` | `/ai_rsvp I will attend <event>`, then Confirm or Cancel |
| `OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_ENABLED` | `/ai_cancel_booking <room and time>`, then Cancel booking or Keep booking |
| `OFFICEFLOW_TELEGRAM_MULTI_PROFILE_ENABLED` | Several OfficeFlow accounts in one chat; each is added with its own password sign-in |

## Secrets

The worker has a read-only file system, so secrets are files, outside the repository, readable by
uid 10001. Each holds one line. Set these variables to the **paths**:

| Variable | File content |
|---|---|
| `OFFICEFLOW_TELEGRAM_AI_CHANNEL_KEY_FILE` | New random key, at least 32 bytes |
| `OFFICEFLOW_TELEGRAM_AI_RSVP_KEY_FILE` | Another new key |
| `OFFICEFLOW_TELEGRAM_AI_BOOKING_CANCEL_KEY_FILE` | Another new key |
| `OFFICEFLOW_TELEGRAM_AI_DB_URL_FILE` | Platform database URL, with the host name inside the Compose network |
| `OFFICEFLOW_TELEGRAM_AI_KEYRING_FILE` | The platform's existing `OFFICEFLOW_SECRETS_KEYS` |
| `OFFICEFLOW_TELEGRAM_AI_BOT_TOKEN_FILE` | The existing bot token |
| `OFFICEFLOW_TELEGRAM_AI_WEBHOOK_SECRET_FILE` | The existing webhook secret |

All seven files must exist, also for flags that stay off. Never reuse a key, and keep old keys while
records encrypted with them exist. `docker compose config` prints paths only, but also the values in
`.env`: do not share its output.

## Enabling

1. The base deployment works with the `ai` profile and Ollama for both generation and embeddings.
2. Back up the database and apply all migrations (the queue is 0021, the flags above need 0022 to
   0024).
3. Set the flags in the Compose environment and start, with this file last:

   ```bash
   docker compose -f infrastructure/compose/docker-compose.yml \
     -f infrastructure/compose/telegram-ai.yml --profile ai --profile telegram-ai up -d --build --wait
   ```

The launcher refuses to start the worker when it is disabled, a key is missing, short or reused, the
database revision differs from the image, or the queue has no row-level security.

The worker needs outgoing HTTPS to Telegram and has no port. The AI port stays on loopback. A public
proxy must not forward `/internal` or the AI port.

## Checking

Ask one question in a linked private chat and look at the reply, its citation and the status of the
job. `MOCK_SENT` was not delivered. `UNCERTAIN` means nobody knows: never send it again.

`python infrastructure/compose/check_telegram_ai.py` checks the overlay and the launcher with made-up
values. With `--db` it also migrates an empty, disposable database; the script describes the URL it
accepts.

## Switching off

Set the flags to `false` and recreate the platform API, then stop the worker. Keep the tables and the
keys: there is no need to downgrade the database.
