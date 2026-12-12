# ADR-0011: Organization API tokens and service accounts

Status: accepted (slice 6)

## Context

Webhooks (ADR-0010) push events out, but n8n and similar tools must also call
the API (fetch details, create events, file expense requests). Cookie sessions
with CSRF are a browser mechanism and bind to a person. Using a person's
password in an automation is unacceptable (shared credentials, MFA later,
offboarding breaks automations, audit shows the wrong actor).

## Decision

- **Bearer tokens** `oft_<43 chars urlsafe>` (256 bits). Only SHA-256 is stored:
  the input is high-entropy, so a slow KDF adds nothing. Shown once; the first
  12 characters are kept for identification.
- **Bound to one organization.** The token fixes the tenant; `X-Organization-Id`
  is optional and must match (else 404, same as a non-member).
- **Service account per token**: an `identity.users` row without password and a
  `core.memberships` row with `kind = 'SERVICE'` (no department, enforced by a
  CHECK). Existing foreign keys (organizer, requester, audit actor) keep working
  and the audit log shows *which* integration acted. Service memberships are
  excluded from member lists, member/role endpoints, event invitations and food
  audiences.
- **Scopes, not roles.** `TenantContext.token_scopes` replaces role evaluation
  for token callers; every scope is organization-wide. A scope must be held
  organization-wide by the creator (no escalation). Never grantable: organization,
  user/role, module, webhook and token administration, and **approval decisions**
  (`events.approve`, `finance.approve`, `finance.manage_policies`): a machine
  approver would defeat segregation of duties.
- **People-only endpoints.** `CurrentPrincipal` (logout, me, create organization,
  accept invitation, platform) stays cookie-only, so a token there gets 401.
  Token management refuses token callers (`person_required`), so a leaked token
  cannot mint successors.
- **No CSRF for bearer requests**: the header is not sent automatically by
  browsers. If an `Authorization` header is present it is authoritative; an
  invalid one is 401 even when a valid cookie is also sent.
- Expiry 1–365 days (default 90), revocation is immediate and deactivates the
  service membership; `last_used_at` is written at most once a minute.
  Max 20 active tokens per organization.

## Addendum (slice 7): rotation and rate limiting

- `POST /api-tokens/{id}/rotate` issues a new secret for the same service
  account and scopes. The previous hash stays valid for `grace_hours` (default
  24, max 168, capped by the token's expiry) so the integration can be switched
  without downtime; `grace_hours = 0` invalidates it at once. Revocation clears it.
- Rate limit per token: fixed one-minute windows counted in
  `identity.api_token_usage` with an upsert, committed even when the request
  fails, so every API replica sees the same count. Over the limit: 429
  `rate_limited` with `Retry-After`. Chosen over an in-process limiter (wrong with
  several replicas) and over Redis (no Redis in the stack). Cost: one write per
  token request. Fixed windows allow up to 2× the limit across a boundary.

## Consequences / gaps

- No IP allow-list, no "used from" log beyond `last_used_at` and the audit trail.
- Cookie (people) traffic has no general rate limit; only login lockout.
- Department-scoped tokens are not supported (scopes are org-wide only).
- A token with `events.view_organization` sees what an org-wide viewer sees;
  scopes are coarse by design of the permission catalog.
- Hash lookup per request; acceptable at the target scale, cacheable later.
