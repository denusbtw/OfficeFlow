# Module development guide

A module adds a business capability to OfficeFlow without changes to Core, to the web portal or to
the AI service. It is a Python package that exposes one `ModuleSpec`. This guide builds a complete
one, a lost-and-found register.

**The code below is executed by a test** (`services/platform-api/tests/test_module_guide.py`): it
copies the `lost_found/` blocks into an empty directory, starts the platform with them and walks
through every step described here. If the SDK changes and the guide does not, the build fails.

Larger examples: `services/platform-api/examples/inventory_module` and `visitor_log_module`.

## 1. The table

`organization_id` is mandatory for tenant data. At startup, after the module's `migrate` hook, the
platform puts every new table that has this column under row-level security, so a query that forgets
the organization filter returns nothing foreign. Filter anyway: the policy is the second line.

```python file=lost_found/models.py
import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, Connection, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, created_at_col, uuid_pk


class FoundItem(Base):
    __tablename__ = "lost_found_items"
    __table_args__ = (CheckConstraint("status IN ('FOUND', 'RETURNED')", name="status"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    place: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="FOUND")
    finder_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), nullable=False)
    created_at: Mapped[datetime] = created_at_col()


def migrate(connection: Connection) -> None:
    """Runs at every start of the API and the worker, so it must be idempotent."""
    Base.metadata.create_all(connection, tables=[Base.metadata.tables["lost_found_items"]])
```

## 2. The API

The router is mounted under `/api/v1`. `require_enabled` answers `403 module_disabled` while the
module is off in the caller's organization. A write checks the permission, records an audit event and
emits the business event **in the same transaction** as the change.

```python file=lost_found/router.py
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy import select

from app.core import audit, outbox
from app.core.context import DbSession, TenantContext
from app.core.errors import InvalidState, NotFound
from app.core.modules import module_settings, require_enabled
from app.core.paging import Paging, paginate
from app.core.schemas import Out, Page, Strict

from .models import FoundItem

Ctx = Annotated[TenantContext, Depends(require_enabled("lost_found"))]


class ItemCreate(Strict):
    title: str = Field(min_length=1, max_length=200)
    place: str = Field("", max_length=200)


class ItemOut(Out):
    id: uuid.UUID
    title: str
    place: str
    status: str
    created_at: datetime


def build_router() -> APIRouter:
    router = APIRouter(prefix="/lost-found", tags=["lost_found"])

    @router.get("/items", response_model=Page[ItemOut])
    def list_items(ctx: Ctx, db: DbSession, paging: Paging):
        ctx.require("lost_found.view")
        query = select(FoundItem).where(FoundItem.organization_id == ctx.org_id)
        return paginate(db, query.order_by(FoundItem.created_at.desc(), FoundItem.id), paging)

    @router.post("/items", status_code=201, response_model=ItemOut)
    def register_item(body: ItemCreate, ctx: Ctx, db: DbSession):
        ctx.require("lost_found.view")
        settings = module_settings(db, ctx.org_id, "lost_found")
        item = FoundItem(
            organization_id=ctx.org_id,
            finder_id=ctx.user_id,
            title=body.title,
            place=body.place or settings.default_place,
        )
        db.add(item)
        db.flush()
        _record(db, ctx, "item_registered", item)
        db.commit()
        return item

    @router.post("/items/{item_id}/return", response_model=ItemOut)
    def return_item(item_id: uuid.UUID, ctx: Ctx, db: DbSession):
        ctx.require("lost_found.manage")
        item = db.scalar(
            select(FoundItem)
            .where(FoundItem.organization_id == ctx.org_id, FoundItem.id == item_id)
            .with_for_update()
        )
        if item is None:
            raise NotFound("Item not found")
        if item.status != "FOUND":
            raise InvalidState("The item was already returned")
        item.status = "RETURNED"
        _record(db, ctx, "item_returned", item)
        db.commit()
        return item

    return router


def _record(db: DbSession, ctx: TenantContext, action: str, item: FoundItem) -> None:
    data = {"item_id": str(item.id), "title": item.title}
    audit.record_by(db, ctx, f"lost_found.{action}", "found_item", item.id, data)
    outbox.emit_by(db, ctx, f"lost_found.{action}", data)
```

## 3. The specification

`ModuleSpec` groups what the module declares by concern. Everything that leaves the process is a
validated model: an unknown key, an unsafe path, a permission nobody declared or a page address that
another module already uses stops the platform at startup with a message that names the module.

```python file=lost_found/__init__.py
import uuid

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.modules import (
    AccessContract,
    AiTool,
    Compatibility,
    EventContract,
    FormField,
    FrontendRoute,
    HealthReport,
    LifecycleHooks,
    ModuleSpec,
    Operations,
    RowAction,
    ToolParameter,
)
from app.core.permissions import Role

from .models import FoundItem, migrate
from .router import build_router

VIEW, MANAGE = "lost_found.view", "lost_found.manage"


class Settings(BaseModel):
    """Per-organization settings, edited through PATCH /modules/lost_found."""

    model_config = ConfigDict(extra="forbid")
    default_place: str = Field("Reception", max_length=200)


def health(db: Session, organization_id: uuid.UUID) -> HealthReport:
    waiting = db.scalar(
        select(func.count())
        .select_from(FoundItem)
        .where(FoundItem.organization_id == organization_id, FoundItem.status == "FOUND")
    )
    return HealthReport(metrics={"waiting": waiting or 0})


SPEC = ModuleSpec(
    id="lost_found",
    version="1.0.0",
    description="Register of things found in the office",
    router_factory=build_router,
    settings_model=Settings,
    capabilities=("found_items",),
    compatibility=Compatibility(core_api=">=1.1.0,<2.0.0"),
    access=AccessContract(
        permissions=frozenset({VIEW, MANAGE}),
        # Organization administrators receive every module permission automatically.
        default_role_grants={
            Role.OFFICE_MANAGER: frozenset({VIEW, MANAGE}),
            Role.EMPLOYEE: frozenset({VIEW}),
        },
        forbidden_token_scopes=frozenset({MANAGE}),
    ),
    events=EventContract(emits=("lost_found.item_registered", "lost_found.item_returned")),
    frontend_routes=(
        FrontendRoute(
            path="/modules/lost-found",
            label="Lost and found",
            label_uk="Бюро знахідок",
            required_permission=VIEW,
            api_list_path="lost-found/items",
            columns=("title", "place", "status"),
            api_create_path="lost-found/items",
            create_fields=(
                FormField(name="title", label="What", label_uk="Що", required=True, max_length=200),
                FormField(name="place", label="Where", label_uk="Де", max_length=200),
            ),
            row_actions=(
                RowAction(
                    label="Return",
                    label_uk="Повернути",
                    path_template="lost-found/items/{id}/return",
                    when_status="FOUND",
                    required_permission=MANAGE,
                ),
            ),
        ),
    ),
    ai_tools=(
        AiTool(
            name="list_found_items",
            description="List things found in the office and whether they were returned",
            method="GET",
            path="/api/v1/lost-found/items",
            required_permission=VIEW,
        ),
        AiTool(
            name="report_found_item",
            description="Register a thing found in the office",
            method="POST",
            path="/api/v1/lost-found/items",
            required_permission=VIEW,
            parameters=(
                ToolParameter(name="title", description="What was found"),
                ToolParameter(name="place", description="Where it was found", required=False),
            ),
        ),
    ),
    operations=Operations(health_check=health),
    hooks=LifecycleHooks(migrate=migrate),
)
```

## 4. Install it

Put the package on the Python path of the API **and** the worker and name it:

```bash
OFFICEFLOW_EXTRA_MODULES=lost_found
```

A distribution can declare an entry point instead, and then needs no setting:

```toml
[project.entry-points."officeflow.modules"]
lost_found = "lost_found:SPEC"
```

After a restart:

| Where | What appears |
|---|---|
| `GET /api/v1/modules/manifest` | version, state, health, pages and AI tools, each filtered by the caller's permissions |
| Web portal | the page in the navigation: table, form and row buttons, without a web build |
| Assistant | "register a found item, title: umbrella" picks the tool. A read answers with the module's own data. A write shows a confirmation card and runs once after the person confirms; missing required parameters are asked for |
| Webhooks, Telegram, n8n | the declared event types can be subscribed to |

## 5. Contract reference

| Part of `ModuleSpec` | Content |
|---|---|
| `compatibility` | `core_api` range and `depends_on={"events": ">=1.0.0,<2.0.0"}`. Versions follow SemVer 2.0. A pre-release satisfies only a range that names a pre-release of the same version |
| `access` | permissions (`<id>.*` only), default role grants, scopes that API tokens may not hold |
| `events` | event types the module emits (`<id>.*`), and those switched on for a new Telegram group |
| `settings_model` | Pydantic model; its JSON Schema is shown to administrators |
| `frontend_routes`, `ai_tools` | see step 3; `FormField.type` is `text`, `multiline`, `integer` or `date`. `ToolParameter.type` is `string`, `integer`, `number`, `boolean`, `date` or `datetime`; a value goes to the path placeholder of the same name, else to the query of a GET or the body of a write (Core API 1.1) |
| `operations` | health check, backlog metrics for Prometheus, re-encryption of stored secrets |
| `hooks` | `migrate`, `on_register`, `on_state_change`, `on_member_deactivated` |

`on_member_deactivated(db, payload)` runs in the transaction that removes an employee. Release what
the person holds there; an exception cancels the removal.

## 6. Lifecycle and data

`PATCH /api/v1/modules/{id}` changes the state for one organization:

| State | API | Data |
|---|---|---|
| `ENABLED` | works | kept |
| `DISABLED`, `ARCHIVED` | 403 | kept |
| `UNINSTALLED` (organization only, needs `confirm: true`) | 403 | kept; enabling the module again brings it back |

A module cannot be disabled while an enabled module depends on it, nor enabled while a dependency is
off. Tables are never dropped: other modules and the audit trail may refer to the rows (ADR-0026).

## 7. Trust model

**A module is trusted code.** It runs inside the API process with the same database login, secrets
and network access as Core. The checks above catch mistakes, not malice: permissions, row-level
security and manifest validation do not confine a hostile package. Therefore:

- only an operator installs modules, through deployment configuration. There is no upload in the
  product, by design;
- review a third-party module like a change to Core, and pin its version;
- a module may import `app.core`, never another module's `service` or `models`. Modules talk through
  `app/core/contracts.py` and events; `tests/test_module_boundaries.py` enforces it for built-ins.

Code you do not trust belongs outside the process: use an API token with narrow scopes and webhooks.

## Lifecycle boundary

A module registration installs code in the platform process. Each organization
controls access through its own configuration. UNINSTALLED is reversible and
retains historical data. Removing code or dropping schema objects requires a
separate deployment or migration plan. Foreign keys in the transactional
database remain intentional under ADR-0026. A module is not an independently
deployable service.
