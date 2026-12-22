# OfficeFlow 1.0 — Defensive Security, Privacy & Authorization Review

> **Scope & Honesty Disclaimer**: This is an authorized static, configuration, dependency, and automated regression defensive review conducted within an isolated local test environment using synthetic data. It is **not** an independent third-party penetration test or formal security certification.

## 1. Dependency & Secret Hygiene (Observed Scans)

| Surface | Tool | Command | Result |
|---|---|---|---|
| `services/platform-api` (`uv.lock`) | `pip-audit` | `uv export --frozen --no-dev --no-hashes` -> `uvx pip-audit` | **0 known vulnerabilities** |
| `services/ai-agent` (`uv.lock`) | `pip-audit` | `uv export --frozen --no-dev --no-hashes` -> `uvx pip-audit` | **0 known vulnerabilities** |
| `apps/web` (`package-lock.json`) | `npm audit` | `npm audit --json` | **0 known vulnerabilities** |
| Tracked Secrets Scan | `git ls-files` | Pattern match `.env`, `id_rsa`, `.pem`, `.key`, `credentials.json` | **0 matches** |
| Python Security Linting | `ruff` (`S` rules) | `uv run ruff check .` (both services) | **0 issues** |

## 2. Protective Controls Verified

| Control Domain | Implementation | Automated Verification |
|---|---|---|
| **Authentication & Passwords** | Argon2id password hashing + automatic rehash, HttpOnly session cookie, per-session CSRF token required on all unsafe methods, account lockout, IP rate limiting honoring `OFFICEFLOW_TRUSTED_PROXY_HOPS`, uniform non-enumerating password reset | `test_auth.py`, `test_gaps.py`, `test_fix_core_security.py` |
| **Session & Offboarding Revocation** | Atomic offboarding revokes all active browser/mobile sessions immediately (`401`), suppresses pending Telegram DMs, revokes finance delegations, cancels future bookings, cleans open food lines | `test_fix_core_security.py`, `test_v1_final_features.py`, Acceptance #5 |
| **Multi-Tenant Isolation + RLS** | Mandatory `X-Organization-Id` verified against active membership (404 on non-member), composite `(organization_id, fk)` foreign keys, AND PostgreSQL Row-Level Security (`tenant_isolation` policy) enabled across all 36 tenant tables (Migration `0016`) with `set_config('app.current_org_id', ..., true)` | `test_isolation.py`, `test_v1_final_features.py` (non-superuser `of_rls_tester` role), E2E H |
| **RBAC & Separation of Duties** | Scoped org/department RBAC, last-admin guard under org row lock, anti-privilege-escalation check on role assignment, strict financial approval & adjustment separation of duties, booking approval separation of duties | `test_tenancy.py`, `test_finance.py`, `test_v1_final_features.py`, E2E E |
| **Audit Log Immutability** | PostgreSQL `BEFORE UPDATE OR DELETE` trigger `trg_audit_events_append_only` rejects any modification or deletion of `audit.audit_events` | `test_v1_final_features.py` |
| **Secret Encryption & Rotation** | AES-256-GCM keyring (`OFFICEFLOW_SECRETS_KEYS`) with AAD binding + zero-downtime key rotation (`ModuleSpec.secret_reencryptors`) covering webhooks, pending email bodies, and external calendar credentials; production mode refuses startup without keyring | `test_secrets_reencrypt_rotates_calendar_connections_and_pending_emails`, `test_production_readiness.py` |
| **Outbound Webhook SSRF Guard** | Scheme validation, private/loopback/link-local IP rejection (unless explicitly opted in for local dev), DNS-rebinding prevention via IP pinning + Host/SNI, DB lock released before HTTP I/O, HMAC-SHA256 signature verification with rotation grace period | `test_webhooks.py`, `test_fix_core_security.py` |
| **AI Tool & RAG Authorization** | Caller's authenticated Platform session forwarded on every read/write; dynamic module tools strictly validated against path traversal (`..`, `//`, scheme), shadowing, module-enabled, RBAC permission, and mandatory confirmation for writes; retrieved chunks fenced in untrusted `document_data` blocks; soft-delete & archive immediately remove docs from search | `services/ai-agent/tests/test_knowledge.py`, `test_final_features.py`, 200-scenario eval (`auth_and_policies`: 95% Ollama / 100% deterministic) |
| **Web Security Headers & CSV Safety** | Production nginx serves strict CSP & `X-Content-Type-Options: nosniff`; CSV exports neutralize spreadsheet formula injection (`=`, `+`, `-`, `@`) across all text cells | `apps/web/nginx.conf`, `test_vendor_csv_neutralises_formulas_in_every_text_cell` |
| **Database Role Least Privilege** | Separate PostgreSQL databases and roles for `officeflow`, `officeflow_ai`, and `n8n`; `ai` and `n8n` roles cannot connect to the business DB | `infrastructure/compose/postgres-init/`, `scripts/dr_verify.py` |

## 3. Known Boundaries & External Prerequisites
1. **Production Environment Mode**: Production deployments MUST set `OFFICEFLOW_ENVIRONMENT=production`, `OFFICEFLOW_COOKIE_SECURE=true`, strong unique passwords, and `OFFICEFLOW_SECRETS_KEYS` behind TLS.
2. **External Security Certification**: An independent human penetration test is required prior to handling regulated production data.
3. **Accepted Design Decisions**: Self-service signup returns `409` for already-registered emails (D-013), and active employees can view colleagues' directory names/emails for event invitations & shared food orders while role assignments remain restricted (D-014).
