# Optional private Telegram knowledge worker

This profile serves linked private Telegram chats only, using the existing AI agent, Ollama and one dedicated Platform worker. General knowledge remains read-only. With the separate optional RSVP grant explicitly enabled, it supports one typed RSVP proposal via a confirmed private button; no generic business writes. No profile, webhook, token, public route or tunnel is enabled by installing this file.

Prerequisites:

1. Integrate the frozen read-only candidate (platform worker, protected AI router, migration 0021) and the reviewed dispatcher hook that enqueues eligible updates **only after verified webhook, deduplication and private binding**. An idle worker by itself proves nothing.
2. Build Platform/migrate, AI and worker from those same integrated sources. Use the existing Compose project name, normal files/profiles and data volumes. Append `-f infrastructure/compose/telegram-ai.yml --profile ai --profile telegram-ai` to the Compose invocation; the overlay belongs last. Review project-specific image pins, command overrides and ingress first. Neither the Portal's AI URLs nor the existing loopback-only direct AI port change.
3. Provision six secret files **outside Git** via the existing local secret store. Set these variables to their absolute file paths, not the secret values: `OFFICEFLOW_TELEGRAM_AI_CHANNEL_KEY_FILE` (fresh independent key, at least 32 random bytes), `OFFICEFLOW_TELEGRAM_AI_DB_URL_FILE` (existing authorized Platform worker identity, DB URL using container-network hostname, not the AI DB or an end-user role), `OFFICEFLOW_TELEGRAM_AI_KEYRING_FILE` (existing platform keyring), `OFFICEFLOW_TELEGRAM_AI_BOT_TOKEN_FILE` (existing bot token) and `OFFICEFLOW_TELEGRAM_AI_WEBHOOK_SECRET_FILE` (existing webhook secret). Each file contains only the raw single-line value. Pass the existing bot username through settings. Protect the host directory and files with local filesystem permissions, allow the non-root container identity to read the mounted files, do not change unrelated service permissions, do not print any credentials, and do not rotate existing secrets during enablement. Compose's read-only worker requires file-backed mounts; environment-backed Compose secrets cannot be materialized there. Never print unredacted Compose config.
4. Confirm both AI providers are `ollama`, the selected models are installed, and AI/Web work before changing anything. Keep Telegram webhook, group settings, ngrok and reverse proxy unchanged. The public proxy must continue to permit only its approved Telegram/Mini App routes; never forward `/internal`, a direct AI port, or arbitrary platform paths. Worker is on the private Compose bridge; it needs HTTPS egress to Telegram. It has no HTTP listener or published port.
5. With the API feature disabled and worker stopped, back up the platform DB; run the project's integration-tested `migrate` image separately and verify a single expected head and the RLS policy on `integration.telegram_ai_jobs`. Do not replace or restart Postgres. The worker never runs migrations. To activate, explicitly set `OFFICEFLOW_TELEGRAM_AI_ENABLED=true` in all three services and recreate only the affected AI agent, Platform API and new worker. Document whether Telegram mode is mock or live; do not switch modes implicitly. The launcher refuses disabled workers, missing channel/keyring/configuration, stale revisions and missing queue protection. No heartbeat is presented as delivery evidence.

Verification: test one read-only question in a linked private chat. Verify an actual reply and current citation, matching scoped history and job terminal status. `MOCK_SENT` is not delivery; `UNCERTAIN` is not success. Never replay an ambiguous send. Group or unlinked questions must not enqueue. Recheck Web Portal AI/knowledge and public ingress allow-list separately. Only an actual inbound update and returned message demonstrate Telegram delivery.

Rollback: disable enqueue on Platform first, stop the dedicated worker, allow any in-flight request to settle (never retry uncertain sends), then restore the previous Platform and AI image/configuration. Retain the 0021 table and job history; do not downgrade or delete it as normal rollback. No other service, tunnel, data volume or webhook needs to change.

For a no-deploy check, run `python infrastructure/compose/check_telegram_ai.py`; it uses throwaway configuration only. Optional migration preflight is for a newly created, empty verification database on loopback port 56685 only: run the same script with `--db` from the **integrated** platform API directory using its venv and `OFFICEFLOW_TELEGRAM_AI_PREFLIGHT_TEST_URL` set to the disposable URL. It refuses existing data. Never use a live database for the downgrade drill.

### Optional single-action RSVP (0022)
After tested 0021 and 0022 are applied, provision the separate independent RSVP key
file via `OFFICEFLOW_TELEGRAM_AI_RSVP_KEY_FILE`. The operator can explicitly
enable `OFFICEFLOW_TELEGRAM_RSVP_ENABLED=true`; this does not grant arbitrary
business-tool or payment access. The private command `/ai_rsvp I will attend <event>`
offers a specific visible event and explicit Confirm/Cancel. Preserve both the keyring
and channel key across a rollback (never remove a key needed by encrypted records).
Keep both internal API route families inaccessible from the public proxy. Disable
RSVP admission before removing the worker. Real Telegram confirmation must be
independently verified; isolated Ollama tests are not live delivery evidence.

### Independently authenticated profiles and narrow booking cancellation
Only after the reviewed, tested migration chain 0023 → 0024 is applied, enable
`OFFICEFLOW_TELEGRAM_MULTI_PROFILE_ENABLED=true` and, separately if authorized,
`OFFICEFLOW_TELEGRAM_BOOKING_CANCEL_ENABLED=true`. Provision a distinct
`OFFICEFLOW_TELEGRAM_AI_BOOKING_CANCEL_KEY_FILE`; never reuse the bot, keyring,
channel or RSVP key. The narrow `/ai_cancel_booking <room and time>` intent
offers only the active profile's eligible future personal internal reservation,
with explicit Cancel booking / Keep booking. It cannot create a booking or
choose a general API operation. Profile selection requires independent password
authentication, private claim and same-Web-session confirmation for each grant.
Existing one-to-one Telegram account and group links remain valid at migration.
Keep the flag off until exact migration and epoch/revocation tests are verified;
do not downgrade switched profile state. Both sensitive internal route families
remain inaccessible from the public proxy.
