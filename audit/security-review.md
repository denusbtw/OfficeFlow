# Internal security review

Reviewed on 22 December 2026. Changes since then are in [Since the review](#since-the-review); the rest
describes the code of that day.

This is an **internal** review by the project itself (code reading, automated tests, dependency
scans, probes against local processes with synthetic data). It is **not** an independent
penetration test and not a certification. The checklist was OWASP ASVS 5, level 2 where it fits;
the grouping below follows its chapters, but not every requirement was assessed one by one.

Status: **Verified** = read in the code and the named test was seen to pass in this review.
**Fixed** = a defect was found here; the regression test failed first and passes now.
**Read only** = checked in code or configuration, not executed. **Partial** = see the risks below.

Platform tests are in `services/platform-api/tests`, AI tests in `services/ai-agent/tests`.
"review" means `test_security_review.py` of that service.

## Controls

| ASVS chapter | Control | Where | Test | Status |
|---|---|---|---|---|
| Encoding, validation | CSV cells cannot start a formula; imports are all or nothing | `core/csvio.py` | `test_vendor_csv_neutralises_formulas_in_every_text_cell`, `test_csv_guard_round_trips`, `test_menu_import_is_all_or_nothing_and_round_trips` | Verified |
| Encoding, validation | Hostile values are a 4xx, not a 500 | `core/errors.py` | `test_nul_character_is_a_client_error_everywhere`, `test_huge_offset_is_rejected_not_an_error`; review: `test_malformed_*` | Fixed |
| Web frontend | CSRF token bound to the session, no CORS (same origin) | `core/context.py`, `main.py` | `test_csrf_required_for_unsafe_methods`; AI `test_csrf_enforced_by_platform_on_unsafe_methods` | Verified |
| Web frontend | CSP, frame rules, `nosniff`; also without nginx in front | `apps/web/nginx.conf`, `core/middleware.py` | `test_api_answers_are_not_sniffed`; nginx not executed | Fixed / Read only |
| API | Every route of both services needs a session, except the listed public ones | OpenAPI document and served routes | review: `test_every_route_needs_a_session_unless_listed_as_public` (both) | Verified |
| API | Body limit also for chunked requests | `core/middleware.py` | `test_body_size_limit`, `test_chunked_body_cannot_bypass_the_size_limit` | Verified |
| API | Idempotency keys belong to one person, organization and endpoint | `core/idempotency.py` | `test_idempotency_key_of_one_person_means_nothing_for_another` | Verified |
| Files | Size, type, macros, zip and text bombs, time limit, one parser at a time | AI `ingestion/extract.py` | review: `test_docx_*`, `test_pdf_stops_*`, `test_slow_document_*`, `test_malformed_file_*`; `test_rejects_unsupported_and_spoofed_files` | Fixed |
| Authentication | Argon2id, 12 characters, same answer for unknown accounts, lockout, limit per address | `core/security.py`, `core/api_auth.py` | `test_wrong_password_and_lockout`, `test_unknown_user_gets_same_error`, `test_rotating_forwarded_for_does_not_evade_the_limit` | Verified |
| Authentication | Memory of parallel password checks is bounded | `core/security.py` | `test_parallel_password_checks_share_a_memory_budget` | Fixed |
| Authentication | Reset token is single use, hashed, expires; reset ends all access | `core/api_auth.py` | `test_password_reset_end_to_end`, `test_reset_token_expires_and_is_cleaned_up`, `test_password_reset_removes_a_telegram_sign_in_and_linking_is_reported` | Fixed |
| Authentication | Mini App `initData`: HMAC, constant time, 300 s, used once; bot webhook secret | `core/telegram.py` | `test_mini_app_sign_in`, `test_mini_app_rejects`, `test_link_requires_web_confirmation`, `test_malformed_init_data_*` | Fixed |
| Sessions | New id at sign-in, only a hash stored, idle 12 h, absolute 7 days, revocation | `core/context.py`, `core/api_auth.py` | `test_sign_in_never_reuses_a_session_id_from_the_browser`, `test_session_ends_when_idle_too_old_or_revoked`, `test_logout_all`, `test_change_password_keeps_this_session_and_ends_the_others` | Verified |
| Sessions | Cookie flags; an insecure cookie is refused outside development | `core/config.py` | `test_session_cookie_flags`, `test_production_refuses_session_cookies_without_the_secure_flag` | Fixed |
| Authorization | A person of another organization gets 404 on every route and changes nothing | services and RLS | review: `test_no_route_serves_an_organization_to_a_stranger`, `test_no_route_reads_or_changes_an_object_of_another_organization`, `test_no_body_can_refer_to_*`, `test_no_list_shows_*` | Verified |
| Authorization | PostgreSQL row-level security on every tenant table, fail closed | migrations, `core/tenancy.py` | `test_row_level_security.py` (all tables), `test_module_sdk.py` (plugins) | Verified |
| Authorization | Role assignment, last administrator, invitation bound to its e-mail address | `core/api_org.py` | `test_employee_cannot_invite_or_assign`, `test_cannot_remove_last_admin`, `test_invitation_bound_to_email` | Verified |
| Tokens | API tokens: hashed, scoped, expiring, no approvals, no token management | `core/api_tokens.py` | `test_api_tokens.py` | Verified |
| Cryptography | AES-256-GCM bound to the row, keyring rotation, keyring mandatory in production | `core/crypto.py` | `test_secrets_encrypted_at_rest_and_bound_to_row`, `test_reencrypt_job_moves_legacy_and_old_keys`, `test_production_requires_keyring` | Verified |
| Data protection | Secrets in replayable answers are encrypted | `core/idempotency.py` | `test_replayable_answers_do_not_keep_live_secrets_in_clear` | Fixed |
| Data protection | Retention of sessions, outbox, idempotency records and deleted documents | `core/jobs.py`, AI `manage.py` | `test_cleanup_job`, `test_outbox_retention_keeps_pending_and_dead`, `test_delete_is_soft_until_the_retention_purge` | Partial |
| Communication | Webhooks: https, public addresses only, address pinned, no redirects, signed | `core/webhooks.py` | `test_ssrf_guard`, `test_dns_change_to_private_blocks_send`, `test_webhook_is_sent_without_a_row_lock_to_the_checked_address`, `test_addresses_that_lead_back_inside_are_not_public` | Fixed |
| Communication | A receiver cannot hold the worker | `core/webhooks.py` | `test_slow_webhook_receiver_cannot_hold_the_worker`, `test_unreachable_receiver_costs_one_timeout_per_round` | Fixed |
| Communication | Google calendar: fixed hosts, credentials encrypted and never returned | `modules/booking/providers.py` | `test_google_adapter_over_mock_transport`, `test_google_credentials_validated_encrypted_and_never_returned` | Verified |
| Communication | n8n checks the signature over the raw body, 300 s window, constant time | `automation/n8n/workflows` | `automation/n8n/tests/test_workflows.py` (no running n8n) | Verified |
| Logging, errors | One error envelope without internals; SQL values are not in errors | `core/errors.py`, `core/db.py` | AI `test_unexpected_failure_uses_the_envelope_without_internals`, `test_database_errors_do_not_carry_personal_data` | Fixed |
| Logging, errors | Append-only audit (database trigger) | migrations | `test_v1_final_features.py`, not run in this review | Read only |
| AI trust boundary | Documents are data; no model output writes; retrieval filtered in SQL | AI `rag.py`, `retrieval/search.py` | `test_prompt_injection_in_documents_cannot_act`, `test_role_and_department_visibility`, `test_tenant_isolation` | Verified with test models |
| AI trust boundary | Writes need the owner's confirmation of the hashed proposal; rights are checked again | AI `agents/` | `test_confirmation_gate`, `test_expiry`, `test_revoked_permissions_before_confirm_produce_zero_writes` | Verified |
| AI trust boundary | Tools declared by modules are validated and cannot shadow or invent | AI `agents/module_tools.py`, `tools/catalog.py` | `test_module_tools.py`, `test_dynamic_tool_validation_rejects_unsafe_declarations`, `test_dynamic_tool_cannot_shadow_builtin` | Verified |
| AI trust boundary | One person cannot take the whole model queue | AI `api/ai.py` | `test_one_person_cannot_fill_the_queue_of_the_model` | Fixed |
| Configuration | Helm: non-root, read-only root filesystem, no capabilities, refuses insecure production values | `infrastructure/kubernetes/helm` | none here (no `helm`) | Read only |
| Configuration | Compose: ports on 127.0.0.1, non-root images, separate databases | `infrastructure/compose` | none here (no Docker daemon) | Read only |
| Configuration | GitHub Actions: `contents: read`, no `pull_request_target`, no untrusted input in scripts | `.github/workflows` | none | Read only |

The public routes and the reason for each are the `PUBLIC` lists in both review tests. Routes with
`{module_id}` are not part of the foreign-id walk: a module id is a name, not a tenant's object.
In the reference test, the first unknown id in a body is refused; later ones in the same body are
left to the composite foreign keys and row-level security.

**Dependencies** (22 December 2026): `pip-audit` on the locked production dependencies of both
services and `npm audit` for the web app reported no known vulnerabilities. Container images were
not scanned.

## Findings

All are fixed.

| # | Severity | Finding | Impact |
|---|---|---|---|
| 1 | High | A 36 KB DOCX with a huge `gridSpan` took gigabytes; a 29 KB PDF whose pages share one stream took 20 s | Any organization administrator (signup is open) could stop the AI service for everybody |
| 2 | High | The webhook timeout applied per read, and the whole answer was read | One slow or endless receiver stopped webhooks, e-mail, Telegram and jobs of all organizations |
| 3 | High | Parallel password checks without a bound: 32 needed 1.9 GB, the container has 1 GB | Unauthenticated denial of service |
| 4 | Medium | Rotated API tokens and webhook secrets were stored in clear for 24 h when an `Idempotency-Key` was sent | A database reader or a backup got live credentials |
| 5 | Medium | A Telegram account linked with a stolen session kept its access after a password reset, and nobody was told | Account recovery did not remove the thief |
| 6 | Medium | `OFFICEFLOW_COOKIE_SECURE=false` was accepted in production although the documentation said otherwise | Session cookie over plain HTTP |
| 7 | Medium | One member could keep the shared model queue full | AI unavailable for other organizations |
| 8 | Low | Encrypted or corrupt DOCX, oversized PDF streams, `initData`, metrics tokens and webhook URLs that do not parse ended as 500 | Noise, misleading alerts |
| 9 | Low | NAT64, site-local and IPv4-compatible addresses passed the webhook address check | Server-side request forgery in networks that route them |
| 10 | Low | SQL parameters were part of logged and stored database errors | Personal data in logs |
| 11 | Low | The n8n failure alert removed an API token only up to its first `-` or `_` | Part of a token in an e-mail |
| 12 | Low | The default backup folder was not ignored by git; API answers had no `nosniff` without nginx | Accidental commit of a database dump; hardening |

## Accepted residual risks

- **Accounts.** Signup says that an address is registered and does not verify it. Anybody
  can lock an account for 15 minutes with wrong passwords. There is no second factor.
- **Limits.** The limit for sign-in attempts is in memory, per replica. People have no general
  request limit; uploads have no storage quota.
- **Webhooks.** One unreachable receiver still costs one timeout (5 s) per organization and round.
  `OFFICEFLOW_WEBHOOK_INTERNAL_TARGETS` can be used by every tenant's administrator.
- **Organizations.** Members see the names and addresses of colleagues. An administrator who
  revokes a member's sessions ends them in all organizations. API tokens outlive the person who made
  them (ADR-0011).
- **Invitation links** carry the token in the query, so it can appear in access logs. It only works
  for the invited address.
- **Retention.** Conversations with the assistant and its checkpoints are kept without a limit. The
  audit log keeps addresses, which conflicts with a request for erasure.
- **Database errors.** PostgreSQL's own message can still quote the one value it refuses.
- **Backups** are encrypted only when `BACKUP_KEY_FILE` is set, and never on Windows.
- **Compose** has no `cap_drop`, `no-new-privileges` or read-only file systems, its database login is
  a superuser, and `COOKIE_SECURE` is `false` by default: it is for one trusted host. n8n has a
  writable file system in Helm too.
- **Supply chain.** Base images and GitHub Actions are pinned by tag, not by digest.
- **Open information.** API documentation is public; `/metrics` is open unless a token is set. HSTS is
  left to the TLS proxy.
- **AI.** Resistance to prompt injection was tested with test models only. What holds independently of
  the model is that it cannot write, and sees only what the person may read.

## Since the review

- Backups can be encrypted, and a person can be erased (`docs/operations.md`).
- Deactivating a person in one organization ended their sessions in all organizations. Fixed.
- A one-time group code still worked after its author lost the right to connect groups. Fixed.
- Expired Telegram proofs and discarded outbox rows were never deleted. Fixed.
- `finance.approval_policy_steps` has no row-level security policy of its own. Open.
- Not reviewed: the Telegram assistant, its grants and profiles (migrations 0021 to 0024) and the
  finance and catering bridges. They came later.

## Not checked

Running containers, nginx, the Helm chart in a cluster, a live n8n, Telegram, Google or SMTP server,
and a real language model. No external system was tested. An independent penetration test is still
needed before regulated data is processed.
