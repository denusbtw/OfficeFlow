# ADR-0021: Extensible Module SDK and Lifecycle

**Status:** Accepted, and refined by ADR-0026  
**Date:** 2026-12-21  
**Extends:** ADR-0001, ADR-0004, ADR-0018  
**Related Defects:** D-001 to D-007, D-027, D-033, D-050, D-060

---

## Context

In the baseline repository (`cb59e781`), `app/core/modules.py` provides a minimal `ModuleSpec` supporting router mounting, static dependency checks, and a boolean `enabled` flag. However, an audit uncovered concrete modularity violations that prevent adding a new business module (such as an office `inventory` module) without editing Core, Frontend, and AI Agent source files:

1. `app/core/observability.py:112` executes raw SQL directly against `booking.calendar_sync_issues`.
2. `app/core/permissions.py:16-106` hardcodes all domain module permissions inside a closed `Perm(StrEnum)`.
3. `app/core/telegram.py` hardcoded `events.event_published` and `events.event_cancelled`.
4. `app/modules/food/service.py:247, 799-800, 896-897` imports Finance private helpers (`_category`, `_cancel`) and ORM model (`ExpenseRequest`).
5. `app/core/jobs.py:92-113` only re-encrypts `WebhookSubscription` secrets and cannot discover module-owned encrypted fields (such as `booking.CalendarConnection.credentials`).
6. `apps/web/src/App.tsx` and `AppShell.tsx` hardcode module routes and navigation; `services/ai-agent/app/tools/catalog.py` hardcodes all platform tools.

## Decision

We upgrade the module system into a formal **Extensible Module SDK** with strict boundary invariants:

1. **Extended `ModuleSpec` Contract (`app/core/modules.py`):**
   - `permissions: tuple[PermissionSpec, ...]` — dynamic permission declarations with default role bindings registered into Core RBAC without editing `core/permissions.py`.
   - `lifecycle` hooks: `on_enable(db, ctx)`, `on_disable(db, ctx)`, `on_offboard(db, ctx, user_id)`.
   - `metric_providers: tuple[MetricProvider, ...]` — modules register their own Prometheus gauge callbacks; `core/observability.py` removes all hardcoded domain SQL.
   - `secret_rotators: tuple[SecretRotator, ...]` — modules register encrypted fields (`booking.CalendarConnection.credentials`) into `secrets.reencrypt`.
   - `default_group_events: tuple[str, ...]` — replaces hardcoded `DEFAULT_GROUP_EVENTS` in `core/telegram.py`.
   - `ui_manifest: ModuleUiManifest | None` — route slug, nav label key, icon, required permission, and capabilities advertised via `GET /api/v1/modules/manifest`.
   - `ai_tools: tuple[AiToolDescriptor, ...]` — typed read/write tool metadata exposed in the manifest for allowlisted discovery by `ai-agent`.
2. **Formal Module Lifecycle State Machine:**
   - Extend `core.module_configurations` to support `INSTALLED -> ENABLED <-> DISABLED -> ARCHIVED` with explicit dependency guards (`module_dependency_disabled`, `module_has_dependents`) and data preservation on `DISABLED`.
3. **Zero Cross-Module Private/ORM Imports:**
   - `food` calls Finance exclusively via a public, documented `finance.facade` (or Core service registry), never importing `_category`, `_cancel`, or `ExpenseRequest`.
   - Peer event lookups (`booking`, `food`, `finance` -> `events`) use a Core domain-reference facade.
   - Enforced by an automated AST architecture test (`test_module_boundaries.py`).
4. **Reference Proof Module (`inventory`):**
   - Implement a minimal production-quality custom module (`app/modules/inventory/`) demonstrating registration, schema isolation, permissions, manifest UI rendering, and AI read tool discovery with **zero edits to `app/core/*`**.

## Consequences

- **Positive:** New domain modules become genuinely plug-and-play across API, RBAC, metrics, secret rotation, UI nav, and AI tools; Core stays lean and immune to domain churn.
- **Negative:** Requires one-time migration of existing 4 modules to register their metric/secret/permission hooks and adds an AST boundary check to CI.
- **Reversibility:** Fully backwards-compatible with existing `/api/v1/*` endpoints and `ModuleConfiguration` rows (`enabled=true` maps cleanly to `ENABLED`).
