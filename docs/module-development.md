# Module Development Guide

OfficeFlow is an extensible modular monolith. Third-party or internal business modules plug into the platform through the Core Module SDK (`app/core/modules.py`), without modifying OfficeFlow Core or the React Web Portal core.

Two complete, test-verified example plugins ship in this repository:
- `services/platform-api/examples/inventory_module/plugin.py` — office equipment asset register & checkout
- `services/platform-api/examples/visitor_log_module/plugin.py` — reception guest log with check-in / check-out, offboarding hook, AI tools, and declarative frontend route

---

## 1. Anatomy of a Custom Module

A module registers a `ModuleSpec` via `app.core.modules.register(...)` inside a `register()` function. To load it at startup, add its Python import path to `OFFICEFLOW_EXTRA_MODULES` (comma-separated):

```bash
OFFICEFLOW_EXTRA_MODULES=examples.inventory_module.plugin,examples.visitor_log_module.plugin
```

A complete module can declare:
1. **Business entity & schema migration** (`migrations=[...]`) — idempotent SQLAlchemy/DDL callables invoked by `modules.migrate_modules(engine)`
2. **Permissions** (`permissions={...}`) — role-to-permission grants merged into RBAC at registration time
3. **API router** (`router_factory=...`) — FastAPI `APIRouter` mounted under `/api/v1/` and automatically gated by `modules.require_enabled(MODULE_ID)`
4. **Declarative Frontend Route** (`frontend_routes=[...]`) — advertised by `GET /api/v1/modules/manifest` and rendered automatically in the Web Portal sidebar and via `DynamicModulePage` (`apps/web/src/pages/DynamicModulePage.tsx`) with zero frontend code changes
5. **AI Tool Definitions** (`ai_tools=[...]`) — advertised by `GET /api/v1/modules/manifest` and discovered dynamically by `ai-agent` (`services/ai-agent/app/tools/catalog.py`)
6. **Domain & Outbox Events** (`domain_events=[...]`, `default_group_events=[...]`) — emitted via `app.core.outbox.emit(...)` and consumed by notifications, webhooks, email, Telegram, or n8n
7. **Lifecycle & Offboarding Hooks** — subscribe to `core.member.deactivated` via `app.core.domain_events.subscribe(...)`
8. **Health Check** (`health_check=...`) — reported in `GET /api/v1/modules/manifest`
9. **Version & Dependency Checks** (`core_api_compat=">=1.0.0,<2.0.0"`, `depends_on=(...)`, `depends_on_versions={...}`)

---

## 2. Step-by-Step Walkthrough (`visitor_log_module`)

### Step 1 — Define the Entity & Migration

```python
class VisitorEntry(Base):
    __tablename__ = "visitor_entries"
    __table_args__ = {"extend_existing": True}

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False, index=True
    )
    visitor_name: Mapped[str] = mapped_column(String(200), nullable=False)
    company: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    purpose: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    host_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="EXPECTED")
    checked_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()

def _migrate(conn) -> None:
    VisitorEntry.__table__.create(bind=conn, checkfirst=True)
```

### Step 2 — Declare Permissions & Guarded Router

```python
PERM_VIEW = "visitor_log.view"
PERM_MANAGE = "visitor_log.manage"

def _build_router() -> APIRouter:
    r = APIRouter(
        prefix="/visitor-log",
        tags=["visitor-log"],
        dependencies=[Depends(modules.require_enabled(MODULE_ID))],
    )
    ...
    return r
```

Every write endpoint MUST:
- Enforce tenant scoping (`VisitorEntry.organization_id == ctx.org_id`)
- Enforce permissions (`ctx.require(PERM_MANAGE)`)
- Record an audit event (`audit.record(...)`)
- Emit outbox events (`outbox.emit(...)`) inside the same database transaction before `db.commit()`

### Step 3 — Subscribe to Core Domain Events (Offboarding)

```python
def _on_member_deactivated(db: Session, payload: dict) -> None:
    # Cancel EXPECTED visits hosted by a deactivated employee
    ...

domain_events.subscribe(domain_events.MEMBER_DEACTIVATED, _on_member_deactivated)
```

### Step 4 — Register `ModuleSpec` with UI & AI Manifest

```python
def register() -> None:
    modules.register(
        ModuleSpec(
            id=MODULE_ID,
            version="1.0.0",
            core_api_compat=">=1.0.0,<2.0.0",
            description="Reception visitor log with check-in, check-out, and host offboarding.",
            router_factory=_build_router,
            migrations=[_migrate],
            permissions={
                Role.ORG_ADMIN: {PERM_VIEW, PERM_MANAGE},
                Role.OFFICE_MANAGER: {PERM_VIEW, PERM_MANAGE},
                Role.EMPLOYEE: {PERM_VIEW},
            },
            frontend_routes=[
                {
                    "path": "/visitors",
                    "label": "Visitor Log",
                    "api_prefix": "/visitor-log/entries",
                    "fields": [
                        {"name": "visitor_name", "label": "Visitor Name", "required": True},
                        {"name": "company", "label": "Company", "required": False},
                        {"name": "purpose", "label": "Purpose", "required": False},
                    ],
                    "actions": [
                        {"name": "check-in", "label": "Check In"},
                        {"name": "check-out", "label": "Check Out"},
                    ],
                }
            ],
            ai_tools=[
                {
                    "name": "list_visitors",
                    "description": "List visitor log entries for the current organization",
                    "permission": PERM_VIEW,
                    "side_effect": "read",
                    "method": "GET",
                    "path": "/api/v1/visitor-log/entries",
                }
            ],
            domain_events=[EV_CHECKED_IN],
            health_check=_health_check,
        )
    )
```

### Step 5 — Write Automated Tests

Verify your module in isolation and alongside standard modules (see `services/platform-api/tests/test_module_independence.py::test_two_independent_custom_plugins_and_version_compat` and `services/platform-api/tests/test_custom_module.py`):

1. Set `OFFICEFLOW_EXTRA_MODULES=your_pkg.plugin` and call `create_app()` + `modules.migrate_modules(engine)`
2. Verify `GET /api/v1/modules/manifest` lists your module with `builtin: false`, `health.status == "ok"`, `frontend_routes`, and `ai_tools`
3. Exercise CRUD + state transitions + permission denial
4. Disable module (`PATCH /api/v1/modules/{id}` `{"enabled": false}`) -> verify API returns `403` and historical records remain intact
5. Re-enable module -> verify historical records are restored

---

## 3. Architectural Boundaries & Lifecycle Policy (ADR-0026)

- **Zero cross-module peer imports**: Modules must NEVER import another business module's `service.py` or `models.py`. Cross-module interactions go through `app/core/contracts.py` or `app/core/domain_events.py`. This invariant is enforced by `services/platform-api/tests/test_module_boundaries.py`.
- **Module States**: `INSTALLED`, `ENABLED`, `DISABLED`, `ARCHIVED`, `UNINSTALLED` (organization-scoped soft-uninstall).
- **Physical Table Removal Policy**: Destructive `DROP TABLE` uninstallation of module tables is intentionally unsupported to protect cross-module referential integrity and audit retention. Use `DISABLED` or `ARCHIVED` for organizations that no longer use a module.
