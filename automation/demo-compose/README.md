# Private Finance and Catering demonstration sidecars

This opt-in Compose project adds four processes to a **single** synthetic organization; it does not start or replace the OfficeFlow application, database, web server, n8n or tunnel. Both external endpoints are explicitly **MOCK**; they never call Microsoft, Google, a real caterer or a payment service. Keep this setup local.

## Before enabling

* Integrate the sibling `automation/finance-sheets` and `automation/catering` packages beside this directory. Pick the actual, locally loaded Platform API image (with its Python dependencies), preferably by immutable digest or locked local release tag. No image is pulled or rebuilt.
* Select the existing release Compose network on which the deployed API has the alias **platform-api**. Do not choose another project’s similarly named network. Only the two bridges join it. Each provider has its own Docker-internal network and persistent tenant-specific volume. The four services publish **no ports** and do not need an edge proxy or ngrok change.
* Use a separate project for each approved tenant: `atlas` or `borealis`. Do not set `COMPOSE_PROJECT_NAME` or `-p` to an existing project name. Each bridge pins one organization and one generated key. The shared API network is assumed to contain trusted existing services; these demo services are not for a hostile Docker host.
* Add **only** these exact entries to both the existing Platform API and outbox worker's `OFFICEFLOW_WEBHOOK_INTERNAL_TARGETS`, preserving every existing entry: for Atlas, `of-atlas-sheets:18488,of-atlas-catering:8762`. For a separately authorized Borealis deployment, use `of-borealis-sheets:18488,of-borealis-catering:8762`. Do **not** allowlist provider hosts; leave allow-private-networks and allow-http globally disabled. A shared host allowlist is not tenant authorization: every request still needs the matching subscription signature and signed tenant UUID. Roll out this scoped setting through the existing release deployment only after coordinated approval; no service recreation of the web, PostgreSQL, AI, Telegram gateway or n8n is needed.
* Record the organization UUID from the existing local Portal. The provisioner checks the exact UUID, demo slug, organization-wide `org_admin` membership, grantable scopes, normal human API session, CSRF and duplicate URLs/names. It does not create a privileged account or read Chrome profiles/passwords.

## Authorized provisioning

From the repository checkout, run the following with the local Python environment that already has Playwright and the browser installed. Replace the loopback Portal port and tenant UUID with their verified values. The command without `--apply` is read-only.

```text
python automation/demo-compose/provision.py --origin http://127.0.0.1:<web-port> --org <uuid> --tenant atlas
```

The helper opens an isolated normal login in Edge on Windows; sign in only to the local OfficeFlow Portal. If an authorized automation already has that same local test session, call `provision(page, origin, org_uuid, "atlas", apply=False)` directly; no exported cookies or passwords are needed. Repeat with `--apply` (or `apply=True`) only after the coordinated allowlist rollout and consent to the four new records. No OfficeFlow records are automatically revoked/deleted, no token logged and no existing credential rotated.

| Business event | Subscription destination | Integration token permission |
|---|---|---|
| `finance.request_approved` | `http://of-atlas-sheets:18488/webhooks/finance` | `finance.view_reports` |
| `food.group_submitted` | `http://of-atlas-catering:8762/webhooks/catering` | `food.manage_session` |

The operator needs `integrations.manage_api_tokens`, `integrations.manage_webhooks`, and both business scopes organization-wide. Tokens expire after seven days. The provisioner uses `POST /api/v1/api-tokens` and `POST /api/v1/webhooks`, records their created IDs, and saves each bridge/provider's restricted secrets separately under `%LOCALAPPDATA%/OfficeFlow/MockIntegrationSecrets/<tenant>-<uuid>` (Unix: `~/.local/share/OfficeFlow/MockIntegrationSecrets/<tenant>-<uuid>`). It refuses to overwrite an existing directory. A partial failure is **not** success: inspect the local ID journals and normal Portal token/subscription lists; revoke/delete only newly issued records through the existing administration UI or API after approval. No loss of old credentials is required.

These local secret mounts are files, not credentials in the Compose environment. Protect their directory, backups and Docker access. On native Linux, if mode-0600 files are not readable by non-root container UID 10001, grant per-file read access only to the mapped container UID (POSIX ACL), retaining the owner-only directory; do not make them world-readable. Windows Docker Desktop must have access to the host folder. Diagnostics or source snapshots must not include this folder.

## Starting and inspecting only the opt-in sidecars

Set these **non-secret** process environment variables in the operator’s shell (or a private deployment env file outside Git):

* `MOCK_TENANT=atlas` (or separately provisioned `borealis`)
* `MOCK_PLATFORM_NETWORK=<exact existing network>`
* `MOCK_RUNTIME_IMAGE=<existing locally loaded Platform API release image>`
* `MOCK_SECRET_DIR=<absolute path printed by provisioner>`

From this directory:

```text
docker compose -f compose.yaml --profile demo config --quiet
docker compose -f compose.yaml --profile demo up -d --wait
docker compose -f compose.yaml --profile demo ps
docker compose -f compose.yaml --profile demo exec -T sheet-bridge python /opt/demo/runtime.py status
docker compose -f compose.yaml --profile demo exec -T sheet-bridge python /opt/demo/runtime.py history
docker compose -f compose.yaml --profile demo exec -T catering-bridge python /opt/demo/runtime.py history <actual-fulfillment-group-uuid>
```

Container probes test only local listener availability, not processing, data access, or delivery. To exercise the authorized finance snapshot, run `docker compose -f compose.yaml --profile demo exec -T sheet-bridge python /opt/demo/runtime.py reconcile`; this reads the tenant’s authorized Finance API and replaces only the mock workbook. n8n remains optional. Do not enable an existing procurement-email workflow for a real vendor to test the private provider.

For a genuine delivery, approve a **synthetic** finance request or submit a **synthetic MANUAL** food vendor fulfillment group through normal OfficeFlow business operations with appropriate permissions. Compare the sender's `GET /api/v1/webhooks/{subscription_id}/deliveries` and the provider's stored status/history. A signed subscription ping verifies the transport route but not a finance write or food order. No history means **no observed operation**, not successful synchronization. A catering mock receipt is not a real delivery. No screenshot or provider UI should be exposed publicly.

To stop only these sidecars use `docker compose -f compose.yaml --profile demo stop`; keep volumes. To retire the integration, separately deactivate the two subscriptions and revoke the two named tokens with the normal administrator controls; remove exactly their allowlist entries on a coordinated release. Never run destructive Compose commands on the existing release project.
