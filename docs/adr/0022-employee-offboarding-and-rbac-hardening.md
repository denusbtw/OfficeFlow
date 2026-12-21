# ADR-0022: Employee Offboarding and RBAC Hardening

**Status:** Proposed / Active  
**Date:** 2026-12-21  
**Extends:** ADR-0003, ADR-0004, ADR-0011, ADR-0012  
**Related Defects:** D-010, D-011, D-012, D-015, D-026, D-035, D-042

---

## Context

Phase Zero security audit identified three P0 defects in identity, RBAC, and secret lifecycle management:

1. **No atomic offboarding (`app/core/api_org.py:344-347`):** Setting `Membership.status = 'DEACTIVATED'` leaves active browser sessions (`identity.sessions`), linked Telegram accounts (`identity.telegram_accounts`), service-account `ApiToken`s, active finance `Delegation`s, stuck `ApprovalStep`s, upcoming `Booking`s, and `OPEN` `FoodSession` order lines untouched.
2. **Last-admin guard flaw (`app/core/api_org.py:291-297`):** `_admin_count()` queries `RoleAssignment.role == Role.ORG_ADMIN` without filtering `RoleAssignment.department_id.is_(None)`. If a department-scoped `ORG_ADMIN` row exists, the guard can permit stripping the sole organization-wide `ORG_ADMIN`, locking the tenant out of organization-wide administration.
3. **Incomplete secret key rotation (`app/core/jobs.py:92-113`):** `secrets.reencrypt` only re-encrypts `integration.webhook_subscriptions`; `booking.calendar_connections.credentials` (`booking/calendar_admin.py:98`) is skipped, breaking Google Calendar sync whenever an old key ID is retired from `OFFICEFLOW_SECRETS_KEYS`.

## Decision

1. **Strict Organization-Wide `ORG_ADMIN` Invariant:**
   - Restrict `_admin_count()` to `RoleAssignment.role == Role.ORG_ADMIN` AND `RoleAssignment.department_id.is_(None)` AND `Membership.status == 'ACTIVE'`.
   - Reject any attempt in `_validate_assignments()` to assign `Role.ORG_ADMIN` with a non-null `department_id` (`422 invalid_role_scope`).
2. **Atomic Employee Offboarding (`POST /api/v1/organizations/current/members/{membership_id}/offboard`):**
   - Protected by `Perm.USERS_MANAGE` (or `ORG_ADMIN`), serialized on the `core.organizations` row lock (`FOR UPDATE`) so the last-admin check cannot race.
   - **Synchronous Core Revocation (same DB transaction):**
     - Transition `Membership.status` to `DEACTIVATED` and record `offboarded_at` / `offboarded_by_user_id`.
     - Revoke all active `UserSession` rows if the user has no remaining active memberships (or invalidate org-scoped access immediately in `TenantContext`).
     - Revoke all active `ApiToken` rows belonging to the membership (for `SERVICE` accounts).
     - Unlink/revoke org-scoped `TelegramDestination` / user bot access for that tenant.
     - Emit immutable audit record `member.offboarded` + outbox event `core.member_offboarded`.
   - **Module Offboarding Cascades (synchronous hook or transactional outbox):**
     - **Finance:** Expire active `Delegation`s where the user is delegator or delegate; flag/notify `FINANCE_MANAGE_POLICIES` for any `PENDING` `ApprovalStep` where no remaining active approver exists.
     - **Booking:** Optionally cancel future `CONFIRMED` personal bookings (configurable flag `cancel_future_bookings=true`, returning count of cancelled bookings).
     - **Food:** Drop user's `OrderLine`s and `SharedItemShare`s from `OPEN` sessions only (preserving `LOCKED`/`SUBMITTED`/`COMPLETED` historical records).
     - **Events:** Mark user's `ACCEPTED`/`TENTATIVE` RSVPs on future `SCHEDULED` events as `CANCELLED`, freeing capacity.
3. **Universal Secret Re-Encryption Registry:**
   - Replace hardcoded `WebhookSubscription` scan in `core/jobs.py` with a registered list of secret rotators covering `WebhookSubscription` AND `booking.CalendarConnection.credentials` (plus any future module secrets).

## Consequences

- **Positive:** Eliminates orphaned credentials, tenant lockout via last-admin bypass, stuck finance approvals, and silent calendar breakage on key rotation.
- **Negative:** Offboarding touches multiple domain modules; mitigated cleanly by the Module SDK `on_offboard` / `core.member_offboarded` contract so Core never imports module internals.
- **Compliance:** Preserves historical audit logs, completed expense records, and locked food orders (no destructive history deletion).
