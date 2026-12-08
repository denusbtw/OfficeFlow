# ADR-0003: Browser authentication

Status: accepted, 2026-12-08

## Decision

- Server-side sessions in `identity.sessions`; the cookie holds a 256-bit random
  token, the database holds only its SHA-256. Cookie: HttpOnly, SameSite=Lax,
  Secure (configurable for plain-HTTP local dev only).
- Idle timeout 12 h, absolute 7 days; logout and logout-all revoke server-side.
- CSRF: per-session token returned on login and in a readable cookie; every
  non-safe method must echo it in `X-CSRF-Token` (synchronizer token bound to the
  session, not a bare double-submit).
- Passwords: Argon2id, minimum 12 characters, rehash on login when parameters change.
- Unknown email and wrong password give the same 401 and similar timing.
- Lockout: 5 failures → 15 minutes.

## Why not JWT

Revocation, logout-all and short-lived sessions are trivial with server-side
sessions and hard with stateless tokens. A browser SPA on the same site does not
need bearer tokens. Service-to-service auth (AI service, n8n) will use separate
credentials when those services exist.

## Known gaps

No per-IP throttling; the account lockout can be used to lock out a victim.
Login CSRF is mitigated only by SameSite. OIDC is prepared for (nullable
`password_hash`) but not implemented.
