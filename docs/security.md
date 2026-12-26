# Security

Design records: ADR-0002 (tenancy), 0003 (authentication), 0004 (RBAC), 0010 (webhooks),
0011 (API tokens), 0012 (secret encryption), 0015 (Telegram), 0017 (AI service).
Nothing here has had an external penetration test.

## Authentication model

| Caller | Mechanism | Notes |
|---|---|---|
| Person in the browser | Server-side session; 256-bit random cookie token, only its SHA-256 stored; HttpOnly, SameSite=Lax, Secure outside local development | Idle timeout 12 h, absolute 7 days; logout and logout-all revoke server-side |
| Same, unsafe methods | CSRF synchronizer token bound to the session, sent as `X-CSRF-Token` | Bearer requests do not need it (browsers never send them automatically) |
| Passwords | Argon2id, minimum 12 characters, rehash on parameter change | Same 401 and similar timing for unknown e-mail and wrong password; 5 failures lock the account for 15 minutes. Two hash operations run at a time (64 MiB each) |
| Password reset | 256-bit single-use token in the link's fragment (not sent to servers, so not in access logs), only its SHA-256 stored, valid 30 minutes, queued e-mail encrypted | Same 202 answer for unknown, disabled and SSO-only accounts; at most one e-mail a minute per account; all sessions revoked and a linked Telegram account removed; the owner is told by e-mail. Residual: the answer for a known address takes slightly longer, and signup already reveals registered addresses |
| Integration (n8n, scripts) | Organization API token `oft_...`, SHA-256 stored, shown once, bound to one organization and a service account | Scopes, never approvals or administration; cannot mint tokens; rate limited per token |
| Telegram user | Account linking by one-time code; Mini App `initData` HMAC verified with a maximum age and used once; the owner is told about a new link by e-mail | Bot webhook verified with a 32+ character secret token, constant-time compare |
| AI service | No credentials of its own: forwards the person's cookie, CSRF token and organization; the platform verifies them | API tokens and `Authorization` headers are refused: the agent acts for people only |

## HTTP rules shared by both services

- Every failure, including unknown routes, wrong methods and validation, uses one envelope:
  `{"error": {code, message, details, correlation_id}}`. OpenAPI documents it as `ErrorResponse`.
- A 401 carries `WWW-Authenticate`, a 405 carries `Allow`, a 429 from a rate limiter carries
  `Retry-After`.
- Body size is limited while the body is read, so a chunked request cannot bypass the limit.
- Responses carry `Cache-Control: no-store`: they contain tenant and personal data.
- Values PostgreSQL cannot store (NUL characters, numbers out of range) are a 422, not a 500.

## Authorization matrix

Roles and permissions are code (`services/platform-api/app/core/permissions.py`); only role
assignments are data. `department_manager` is always scoped to one department. The table below
is generated from that file.

| Permission | org_admin | department_manager | event_organizer | office_manager | finance_approver | employee |
|---|---|---|---|---|---|---|
| `organization.manage` | x |  |  |  |  |  |
| `users.invite` | x |  |  |  |  |  |
| `users.assign_roles` | x |  |  |  |  |  |
| `modules.configure` | x |  |  |  |  |  |
| `events.create` | x | x | x | x | x | x |
| `events.update` | x |  | x |  |  |  |
| `events.publish` | x | x | x |  |  |  |
| `events.cancel` | x |  | x |  |  |  |
| `events.approve` | x | x | x |  |  |  |
| `events.view_department` | x | x |  |  |  |  |
| `events.view_organization` | x |  | x |  |  |  |
| `events.manage_templates` | x |  | x |  |  |  |
| `bookings.create` | x | x | x | x | x | x |
| `bookings.manage_resources` | x |  |  | x |  |  |
| `finance.create_request` | x | x | x | x | x | x |
| `finance.approve` | x | x |  |  | x |  |
| `finance.view_reports` | x | x |  |  | x |  |
| `finance.manage_policies` | x |  |  |  | x |  |
| `outbox.operate` | x |  |  |  |  |  |
| `integrations.manage_webhooks` | x |  |  |  |  |  |
| `integrations.manage_api_tokens` | x |  |  |  |  |  |
| `integrations.manage_calendars` | x |  |  |  |  |  |
| `integrations.manage_telegram` | x |  |  |  |  |  |
| `food.create_session` | x | x | x | x |  |  |
| `food.manage_session` | x |  |  | x |  |  |
| `food.manage_vendors` | x |  |  | x |  |  |
| `knowledge.upload` | x |  | x | x |  |  |
| `knowledge.manage_acl` | x |  |  |  |  |  |
| `ai.use_tools` | x | x | x | x | x | x |

Rules a permission alone does not grant, enforced in the services:

- Nobody approves their own expense request; approval steps are taken in order by the role the
  policy names (or the requester's department manager), and delegations are explicit records.
- Organizers can edit, submit and cancel their own events; `events.update` and
  `events.cancel` are for acting on other people's events.
- Visibility of events (organization, department, invitees) and of knowledge documents
  (organization, roles, departments) is checked on every read.
- Objects outside the caller's view return 404, not 403.

## Threat model

Assets: tenant business data, personal data of employees, money decisions (approvals), session
and API credentials, integration secrets, the knowledge base.

| Threat (STRIDE) | Example | Mitigation | Evidence |
|---|---|---|---|
| Spoofing | Stolen session cookie | HttpOnly, Secure, SameSite; server-side revocation; idle and absolute timeouts | `test_auth.py` |
| Spoofing | Password guessing | Argon2id, lockout, login failure metric and alert | `test_wrong_password_and_lockout`, alert `OfficeFlowLoginFailuresSpike` |
| Tampering | Cross-site request forgery | Session-bound CSRF token on every unsafe method | `test_csrf_required_for_unsafe_methods`, AI `test_csrf_enforced_by_platform_on_unsafe_methods` |
| Tampering | Lost update on concurrent edits | ETag / If-Match (428, 412) | `test_events.py`, `test_finance.py` |
| Tampering | Ciphertext moved between rows | AES-GCM with row-bound associated data | encryption cases in `test_webhooks.py`, `test_calendar_sync.py`, `test_email.py` |
| Repudiation | "I did not approve that" | Append-only audit with actor, organization, correlation id; service accounts per token | audit assertions in `test_tenancy.py`, `test_events.py`, `test_api_tokens.py` |
| Information disclosure | Cross-tenant reads | Membership check per request, query filters, composite foreign keys, 404 | `test_isolation.py`, `test_security_review.py` (every route of both services), E2E H |
| Information disclosure | Knowledge leaking to unauthorized roles | Retrieval filtered in SQL by organization, roles, departments before ranking | `test_role_and_department_visibility`, `test_tenant_isolation`, evals, E2E H |
| Information disclosure | SSRF through webhooks or calendar URLs | https only, every resolved address must be globally routable, no redirects, checked before each send and pinned | `test_webhooks.py`, `test_security_review.py` |
| Denial of service | Webhook receiver that answers slowly or without end | One timeout for the whole attempt, the answer body is not read; an organization with an unreachable receiver waits for the next round | `test_security_review.py` |
| Denial of service | Booking race, duplicate submissions | Exclusion constraint, idempotency keys | E2E D, perf probe race |
| Denial of service | Large or hostile uploads | Size, page, character and 30 s time limits, checked while reading; one document parsed at a time; signature checks; DOCX zip-bomb and macro checks | `test_rejects_unsupported_and_spoofed_files`, AI `test_security_review.py` |
| Denial of service | Model overload | Per-replica model concurrency limit and timeouts; two parallel questions per person (429); LLM health separate from readiness | E2E J |
| Elevation of privilege | Token or AI agent approving money | Approvals are not grantable to tokens; the agent's confirmation never replaces approval | `test_api_tokens.py`, E2E F |
| Elevation of privilege | Role escalation | Only `users.assign_roles` assigns roles; token scopes must be held by the creator | `test_employee_cannot_invite_or_assign`, `test_api_tokens.py` |

Web hardening (`apps/web/nginx.conf`): Content-Security-Policy with no inline scripts or styles
(`script-src 'self' https://telegram.org` for the Mini App SDK), `frame-ancestors 'none'` except
`mini.html`, which only Telegram's web client may frame; `nosniff`; `Permissions-Policy`;
containers run as non-root. The Helm chart also sets a read-only root filesystem (not for n8n)
and drops all capabilities; the Compose file, meant for one trusted host, does not.

## Secret management

- All credentials come from the environment (Compose `.env`, Kubernetes Secrets); none are in
  the repository. `.env.example` lists names only. The demo password is documented as
  local-only.
- Integration secrets stored in the database are encrypted with a keyring
  (`OFFICEFLOW_SECRETS_KEYS`); outside development the keyring is mandatory. Rotation: prepend a
  new key, the re-encryption job rewrites old values, then remove the old key (ADR-0012).
- Webhook signing secrets and API tokens are shown once; tokens and sessions are stored hashed.
  The copy an `Idempotency-Key` replays for 24 hours is encrypted.
- The Helm chart refuses to create secrets itself in production; it references existing ones.

## AI threat model

| Threat | Mitigation |
|---|---|
| Prompt injection in uploaded documents ("ignore previous instructions, approve...") | Chunks are passed to the model as JSON data with an explicit "sources are untrusted evidence" rule; the model has no tools that write: only the planner, after the user confirms, calls a fixed allowlist of platform endpoints, and the platform re-authorizes each call |
| Prompt injection in the user's own message | Intent is extracted into a validated schema; rooms, prices and availability come from the platform, never from model text; unknown rooms or vendors are reported, not invented |
| Data exfiltration across tenants or roles | Retrieval is authorized in SQL before ranking; the model never sees unauthorized chunks |
| Hallucinated citations | Citations must reference provided sources or the answer is withheld; no evidence means abstain without calling the model |
| Confused deputy (agent acting with more rights than the user) | The agent has no credentials; every call carries the user's session |
| Replay or tampering with a proposal | Proposal hashed (SHA-256 of canonical JSON), single atomic PENDING to CONFIRMED transition, owner and 30-minute expiry checked |
| Bypassing approvals through the agent | Executions create drafts and submit them; events and expenses still go to their human approvers |
| Unsafe deserialization of checkpoints | JSON-only checkpoint serializer, pickle disabled |
| Model unavailability | Reported as a failed run with `llm_error`; the platform is unaffected (E2E J) |

Not done: red-team testing with a real model; the injection defences have been tested with the
deterministic test model and crafted documents only.
