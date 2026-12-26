import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from app.core.context import DbSession, TenantContext
from app.core.csvio import CsvImportIn, CsvImportOut
from app.core.idempotency import run_idempotent
from app.core.modules import require_enabled
from app.modules.food import service, vendors
from app.modules.food.schemas import (
    GroupAction,
    MenuItemCreate,
    MenuItemOut,
    MenuItemUpdate,
    MyOrderIn,
    MyOrderOut,
    PartialDeliverIn,
    RefundIn,
    SessionCreate,
    SessionOut,
    SharedItemCreate,
    SubstituteIn,
    SummaryOut,
    VendorCreate,
    VendorOut,
    VendorUpdate,
)

Ctx = Annotated[TenantContext, Depends(require_enabled(service.MODULE_ID))]


def _once(ctx, db, scope: str, key: str | None, body: BaseModel, action) -> Response:
    """Money moves that add up when repeated: a retried request must not count twice."""

    def run() -> None:
        action()

    _, _, replayed = run_idempotent(db, ctx, scope, key, body.model_dump(mode="json"), run, 204)
    return Response(status_code=204, headers={"Idempotent-Replayed": "true"} if replayed else None)


def build_router() -> APIRouter:
    r = APIRouter(prefix="/food", tags=["food"])

    @r.get("/vendors", response_model=list[VendorOut])
    def list_vendors(ctx: Ctx, db: DbSession, include_inactive: bool = False):
        return vendors.list_vendors(db, ctx, include_inactive)

    @r.post("/vendors", status_code=201, response_model=VendorOut)
    def create_vendor(body: VendorCreate, ctx: Ctx, db: DbSession):
        v = vendors.create_vendor(db, ctx, body)
        db.commit()
        return v

    @r.patch("/vendors/{vendor_id}", response_model=VendorOut)
    def update_vendor(vendor_id: uuid.UUID, body: VendorUpdate, ctx: Ctx, db: DbSession):
        v = vendors.update_vendor(db, ctx, vendor_id, body)
        db.commit()
        return v

    @r.get("/vendors/{vendor_id}/menu", response_model=list[MenuItemOut])
    def get_menu(vendor_id: uuid.UUID, ctx: Ctx, db: DbSession, include_unavailable: bool = False):
        return vendors.menu(db, ctx, vendor_id, include_unavailable)

    @r.post("/vendors/{vendor_id}/menu", status_code=201, response_model=MenuItemOut)
    def add_item(vendor_id: uuid.UUID, body: MenuItemCreate, ctx: Ctx, db: DbSession):
        m = vendors.add_menu_item(db, ctx, vendor_id, body)
        db.commit()
        return m

    @r.post("/vendors/{vendor_id}/menu/import", response_model=CsvImportOut)
    def import_menu(vendor_id: uuid.UUID, body: CsvImportIn, ctx: Ctx, db: DbSession):
        out = vendors.import_menu(db, ctx, vendor_id, body)
        db.commit()
        return out

    @r.get(
        "/vendors/{vendor_id}/menu.csv",
        response_class=Response,
        responses={200: {"content": {"text/csv": {}}}},
    )
    def export_menu(vendor_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return Response(
            vendors.export_menu(db, ctx, vendor_id),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="menu.csv"'},
        )

    @r.patch("/menu-items/{item_id}", response_model=MenuItemOut)
    def update_item(item_id: uuid.UUID, body: MenuItemUpdate, ctx: Ctx, db: DbSession):
        m = vendors.update_menu_item(db, ctx, item_id, body)
        db.commit()
        return m

    @r.get("/sessions", response_model=list[SessionOut])
    def list_sessions(
        ctx: Ctx,
        db: DbSession,
        status: str | None = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 200,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        rows = service.list_sessions(db, ctx, status, limit=limit, offset=offset)
        return service.sessions_out(db, ctx, rows)

    @r.post("/sessions", status_code=201, response_model=SessionOut)
    def create_session(
        body: SessionCreate,
        ctx: Ctx,
        db: DbSession,
        idempotency_key: Annotated[str | None, Header()] = None,
    ):
        code, payload, replayed = run_idempotent(
            db,
            ctx,
            "food.sessions.create",
            idempotency_key,
            body.model_dump(mode="json"),
            lambda: service.session_out(db, ctx, service.create_session(db, ctx, body)),
        )
        headers = {"Idempotent-Replayed": "true"} if replayed else None
        return JSONResponse(payload, status_code=code, headers=headers)

    @r.get("/sessions/{session_id}", response_model=SessionOut)
    def get_session(session_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return service.session_out(db, ctx, service.get_session(db, ctx, session_id))

    @r.get("/sessions/{session_id}/my-order", response_model=MyOrderOut)
    def get_my_order(session_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return service.my_order(db, ctx, session_id)

    @r.put("/sessions/{session_id}/my-order", response_model=MyOrderOut)
    def put_my_order(session_id: uuid.UUID, body: MyOrderIn, ctx: Ctx, db: DbSession):
        service.set_my_order(db, ctx, session_id, body)
        db.commit()
        return service.my_order(db, ctx, session_id)

    @r.post("/sessions/{session_id}/shared-items", status_code=201, response_model=MyOrderOut)
    def add_shared(
        session_id: uuid.UUID,
        body: SharedItemCreate,
        ctx: Ctx,
        db: DbSession,
        idempotency_key: Annotated[str | None, Header()] = None,
    ):
        def _do():
            service.add_shared_item(db, ctx, session_id, body)
            return service.my_order(db, ctx, session_id)

        code, payload, replayed = run_idempotent(
            db,
            ctx,
            f"food.shared_items.{session_id}",
            idempotency_key,
            body.model_dump(mode="json"),
            _do,
            status_code=201,
        )
        headers = {"Idempotent-Replayed": "true"} if replayed else None
        return JSONResponse(payload, status_code=code, headers=headers)

    @r.delete("/shared-items/{shared_item_id}", status_code=204)
    def remove_shared(shared_item_id: uuid.UUID, ctx: Ctx, db: DbSession):
        service.remove_shared_item(db, ctx, shared_item_id)
        db.commit()

    @r.get("/sessions/{session_id}/summary", response_model=SummaryOut)
    def get_summary(session_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return service.summary(db, ctx, session_id)

    def _session_action(name, fn):
        def handler(
            session_id: uuid.UUID, ctx: Ctx, db: DbSession, body: GroupAction | None = None
        ):
            note = body.note if body else None
            s = fn(db, ctx, session_id, note) if name == "cancel" else fn(db, ctx, session_id)
            db.commit()
            return service.session_out(db, ctx, s)

        handler.__name__ = f"{name}_session"
        r.add_api_route(
            f"/sessions/{{session_id}}/{name}", handler, methods=["POST"], response_model=SessionOut
        )

    _session_action("close", service.close)
    _session_action("finalize", service.finalize)
    _session_action("cancel", lambda db, ctx, sid, note=None: service.cancel(db, ctx, sid, note))

    def _group_action(name):
        def handler(group_id: uuid.UUID, ctx: Ctx, db: DbSession, body: GroupAction | None = None):
            b = body or GroupAction(note=None, external_ref=None)
            if name == "drop":
                service.drop_group(db, ctx, group_id, b.note)
            elif name == "keep":
                service.keep_group(db, ctx, group_id, b.note)
            elif name == "submit":
                service.submit_group(db, ctx, group_id)
            elif name == "confirm":
                service.confirm_group(db, ctx, group_id, b.external_ref, b.note)
            elif name == "deliver":
                service.deliver_group(db, ctx, group_id, b.note)
            else:
                service.fail_group(db, ctx, group_id, b.note)
            db.commit()
            return Response(status_code=204)

        handler.__name__ = f"{name}_group"
        r.add_api_route(f"/groups/{{group_id}}/{name}", handler, methods=["POST"], status_code=204)

    for a in ("drop", "keep", "submit", "confirm", "deliver", "fail"):
        _group_action(a)

    @r.post("/groups/{group_id}/substitute", status_code=204)
    def substitute_group(
        group_id: uuid.UUID,
        body: SubstituteIn,
        ctx: Ctx,
        db: DbSession,
        idempotency_key: Annotated[str | None, Header()] = None,
    ):
        return _once(
            ctx,
            db,
            f"food.groups.substitute.{group_id}",
            idempotency_key,
            body,
            lambda: service.substitute_group(db, ctx, group_id, body),
        )

    @r.post("/groups/{group_id}/partial-deliver", status_code=204)
    def partial_deliver_group(group_id: uuid.UUID, body: PartialDeliverIn, ctx: Ctx, db: DbSession):
        service.partial_deliver_group(db, ctx, group_id, body)
        db.commit()
        return Response(status_code=204)

    @r.post("/groups/{group_id}/refund", status_code=204)
    def refund_group(
        group_id: uuid.UUID,
        body: RefundIn,
        ctx: Ctx,
        db: DbSession,
        idempotency_key: Annotated[str | None, Header()] = None,
    ):
        return _once(
            ctx,
            db,
            f"food.groups.refund.{group_id}",
            idempotency_key,
            body,
            lambda: service.refund_group(db, ctx, group_id, body),
        )

    @r.get("/groups/{group_id}/export.csv", response_class=Response)
    def export(group_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return Response(
            service.export_csv(db, ctx, group_id),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{group_id}.csv"'},
        )

    return r
