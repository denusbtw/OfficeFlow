# Operations

## Local development

The root `README.md` has the commands; in short:

| Goal | Command |
|---|---|
| Install dependencies and migrate | `make setup` |
| Platform API on :8000, worker | `make run`; `cd services/platform-api && uv run python -m app.worker` |
| AI service on :8100 | `cd services/ai-agent && uv run uvicorn app.main:app --port 8100` |
| Web app on :5173 | `make run-web` |
| Core services in containers | `cp .env.example infrastructure/compose/.env`, edit it, `make up` |
| Demo data | `make seed` (logins in `data/README.md`) |
| Metrics and dashboards | `make obs-up` |
| All checks | `make lint test test-ai test-web contracts-check`; stack running: `make e2e perf` |

Plain-HTTP local use needs `OFFICEFLOW_COOKIE_SECURE=false`; outside `development` the platform
refuses insecure settings.

## Kubernetes deployment

`infrastructure/kubernetes/helm/officeflow/README.md` has the install commands and values. The
order is: create the two Secrets (database URLs, encryption keyring), install or upgrade the
chart with the production values and an image digest. The migration Job runs before the new
pods; a failed migration stops the upgrade with the old version still serving.

Health endpoints for probes and load balancers:

| Endpoint | Meaning | Used as |
|---|---|---|
| platform `/healthz` | process is up | liveness |
| platform `/readyz` | database reachable | readiness |
| AI `/readyz` | AI database reachable; deliberately not the model | readiness |
| AI `/llmz` | model endpoint reachable (503 when not) | monitoring only, alert `OfficeFlowLlmDown` |
| worker `:9101/metrics` | outbox, jobs, sync gauges | Prometheus |

Not verified on a real cluster (see `docs/release-readiness.md`).

## Connecting an external (local) LLM

The AI service talks to any Ollama or OpenAI-compatible endpoint. Generation and embeddings are
configured separately:

```bash
LLM_PROVIDER=ollama                 # or openai_compatible (llama.cpp server, vLLM, LM Studio)
LLM_BASE_URL=http://gpu-host:11434
LLM_MODEL=qwen2.5:3b-instruct       # fits 4 GB VRAM quantized
LLM_API_KEY=                        # only for openai_compatible endpoints that need one
LLM_TIMEOUT=60
LLM_MAX_CONCURRENT_REQUESTS=1       # per AI replica; raise only if the GPU has room
EMBEDDING_PROVIDER=ollama
EMBEDDING_BASE_URL=http://gpu-host:11434
EMBEDDING_MODEL=nomic-embed-text
EMBEDDING_DIMENSION=768
```

Steps: `ollama pull qwen2.5:3b-instruct && ollama pull nomic-embed-text`, set the variables,
restart the AI service, check `GET /llmz` returns 200 and `GET /api/v1/ai/status` shows the
model without the test label. After changing the embedding model or dimension, run
`POST /api/v1/knowledge/reindex` (organization admin): chunks embedded with another model are
ignored by retrieval until re-indexed, never mixed. Then run `make eval-ai` against the real
model before relying on it; the last recorded live run is described in
`docs/release-readiness.md`.

`LLM_PROVIDER=fake` is a deterministic test implementation; production values refuse it.

## Backup and restore

`scripts/backup.sh [folder]` dumps the platform, AI and (if present) n8n databases together, so
AI proposals and platform objects stay consistent, and writes a manifest with SHA-256 checksums.
`scripts/restore.sh` verifies the manifest and changes nothing if a file does not match. It also
creates the roles the dumps need, among them `officeflow_tenant`: without that role row-level
security, and so every request of an organization, fails. Do not restore with plain `pg_restore`.
`backup.ps1` and `restore.ps1` do the same on Windows, without encryption.

The dumps hold personal data and password hashes. Set `BACKUP_KEY_FILE` to a file with a long random
passphrase and they are encrypted with gpg (AES-256) before they reach the disk; `restore.sh` reads
the same variable. Without it the script warns and writes plain dumps. Store a copy of the
passphrase away from the server and the backups: nobody can restore an encrypted backup without it.

```bash
install -d -m 700 /etc/officeflow && (umask 077; openssl rand -base64 48 > /etc/officeflow/backup.key)
```

A dump is a copy of one moment: what was written after it is lost. For a recovery point of 15
minutes run it from cron, and copy the folder to another machine or bucket:

```cron
*/15 * * * * cd /opt/officeflow && BACKUP_KEY_FILE=/etc/officeflow/backup.key ./scripts/backup.sh /var/backups/officeflow && find /var/backups/officeflow -maxdepth 1 -name 'officeflow-backup-*' -mmin +2880 -exec rm -rf {} +
```

A larger installation should use its provider's point-in-time recovery instead. Keep the
encryption keyring (`OFFICEFLOW_SECRETS_KEYS`) backed up separately: without it, encrypted
integration secrets in the dump cannot be read (everything else can).

CI repeats the whole drill (`scripts/dr_verify.py`) on every change to a release branch: backup,
a tampered file that must be refused, restore into a second, empty PostgreSQL server, then sign-in,
reading and writing through the API. The measured times are on the run page under "Recovery drill".
They are for a small synthetic database and do not include noticing the failure or preparing a
machine.

## Erasing a person

After the person was offboarded in every organization, run in the platform container
`python -m app.core.erasure person@example.com`, then in the AI service the command it prints.
The first removes the name, address, sign-in, sessions, Telegram link, notifications, e-mails and
notes on food orders; the second removes the conversations with the assistant. Bookings, orders,
approvals and money records stay with an account that has no name. Not covered: the append-only audit
log (it keeps the address in records of the invitation), text other people typed, documents, and
backups made before; they disappear when the backups expire.

## Failure recovery

| Failure | What the system does | What an operator does |
|---|---|---|
| Worker down | Business writes still succeed; outbox deliveries wait as `PENDING`; alert `OfficeFlowOutboxBacklog` | Restart the worker; it drains the backlog in order of due time |
| Consumer keeps failing (webhook endpoint, SMTP, Telegram) | Exponential backoff from 10 s, capped at 1 h; after 8 attempts `DEAD`; alert `OfficeFlowDeadDeliveries` | Fix the cause, then `POST /api/v1/outbox/deliveries/{id}/replay` (org admin) |
| Calendar provider down | Booking stays `PENDING_EXTERNAL`, conflicts still enforced, sync retried; sync issues recorded | Usually nothing; persistent issues appear under `GET /calendar-sync-issues`, resolve or `POST /bookings/{id}/retry-sync` |
| Calendar drift (event changed or deleted on the provider side) | Recorded as a sync issue, never silently overwritten | Resolve the issue in the integrations page |
| LLM down | AI runs fail with `llm_error`, everything else works; alert `OfficeFlowLlmDown` | Restore the model host; no data repair needed |
| AI service crashed during execution of a confirmed plan | Steps done so far are kept as drafts; each step has an idempotency key | The user confirms again after 2 minutes; the graph resumes from its checkpoint without duplicating steps |
| Scheduled job failing | `officeflow_jobs_failing` gauge, alert `OfficeFlowJobsFailing` | Check the worker log by job name; jobs are idempotent and rerun on the next tick |
| Database restored from an older backup | Outbox deliveries after the backup are lost; idempotency keys prevent duplicates for retried client calls | Ask integrations to re-sync; check `DEAD` and `PENDING` deliveries |

## Troubleshooting

| Symptom | Likely cause | Check |
|---|---|---|
| Login works but every POST returns 403 `csrf_failed` | Client does not send `X-CSRF-Token`, or a new login replaced the session | Response of `POST /auth/login`, cookie `of_csrf` |
| Login cookie not kept locally | Secure cookie over plain HTTP | `OFFICEFLOW_COOKIE_SECURE=false` for local HTTP only |
| Every tenant call returns 404 | Missing or wrong `X-Organization-Id`, or membership not active | `GET /api/v1/auth/me` memberships |
| 403 `module_disabled` | Module switched off for the organization | Admin, Modules tab |
| `no_eligible_approver` on submit | The only person with the step's role is the requester | Add another approver or a delegation |
| Booking stays `PENDING_EXTERNAL` | Calendar provider unreachable or worker not running | Worker log, `/calendar-sync-issues`, worker metrics |
| Assistant says "Test mode" | `LLM_PROVIDER=fake` | AI service environment |
| Assistant: "The language model is not reachable" | Model endpoint down or wrong URL | `GET /llmz` on the AI service |
| Assistant answers "I could not find this in the company documents available to you" | No authorized evidence, or embeddings from another model | Document visibility; `POST /knowledge/reindex` after a model change |
| Platform refuses to start outside development | Missing keyring, insecure cookie or webhook development switches | Startup log names the setting |

Logs are JSON with `correlation_id`; the same id is returned in `X-Request-ID` and in every
error body, so a user-reported error can be traced across the API, worker and AI service.

## Adding an optional service to an existing database

Back up the stack and verify the backup first. Setting a password in the Compose
environment does not create a role on an existing volume. For an installation
that has never enabled the service, configure its credentials and recreate the
PostgreSQL container with the existing volume during a maintenance window.
Review the relevant script in infrastructure/compose/postgres-init and run it
once inside that container as the database administrator. Use 20-ai-database.sh
for AI and 10-n8n-database.sh for automation. Check role ownership and connectivity
before starting the corresponding profile. Do not reset a populated volume.
