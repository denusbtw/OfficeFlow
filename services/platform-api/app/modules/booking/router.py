import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime

from app.core.context import DbSession, TenantContext
from app.core.idempotency import run_idempotent
from app.core.modules import require_enabled
from app.core.schemas import Page, PageParams, page_params
from app.modules.booking import service
from app.modules.booking.schemas import (
    AvailabilityOut,
    BlockCreate,
    BookingCreate,
    BookingOut,
    BookingReschedule,
    CancelIn,
    ResourceCreate,
    ResourceOut,
    ResourceType,
    ResourceUpdate,
)

Ctx = Annotated[TenantContext, Depends(require_enabled(service.MODULE_ID))]
Paging = Annotated[PageParams, Depends(page_params)]


def build_router() -> APIRouter:
    r = APIRouter(tags=["booking"])

    @r.get("/resources", response_model=list[ResourceOut])
    def list_resources(ctx: Ctx, db: DbSession, resource_type: ResourceType | None = None,
                       include_inactive: bool = False):
        return service.list_resources(db, ctx, resource_type, include_inactive)

    @r.post("/resources", status_code=201, response_model=ResourceOut)
    def create_resource(body: ResourceCreate, ctx: Ctx, db: DbSession):
        res = service.create_resource(db, ctx, body)
        db.commit()
        return res

    # Declared before /resources/{resource_id} so "availability" is not parsed as an id.
    @r.get("/resources/availability", response_model=list[AvailabilityOut])
    def availability(
        ctx: Ctx, db: DbSession,
        starts_at: Annotated[AwareDatetime, Query(alias="from")],
        ends_at: Annotated[AwareDatetime, Query(alias="to")],
        resource_type: ResourceType | None = None,
        min_capacity: Annotated[int | None, Query(ge=1)] = None,
    ):
        return [AvailabilityOut(resource=ResourceOut.model_validate(res), available=ok)
                for res, ok in service.availability(db, ctx, starts_at, ends_at,
                                                    resource_type, min_capacity)]

    @r.get("/resources/{resource_id}", response_model=ResourceOut)
    def get_resource(resource_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return service.get_resource(db, ctx, resource_id)

    @r.patch("/resources/{resource_id}", response_model=ResourceOut)
    def update_resource(resource_id: uuid.UUID, body: ResourceUpdate, ctx: Ctx, db: DbSession):
        res = service.update_resource(db, ctx, resource_id, body)
        db.commit()
        return res

    @r.get("/bookings", response_model=Page[BookingOut])
    def list_bookings(
        ctx: Ctx, db: DbSession, paging: Paging,
        resource_id: uuid.UUID | None = None, event_id: uuid.UUID | None = None,
        mine: bool = False,
        status: Annotated[str | None, Query(pattern="^(CONFIRMED|CANCELLED)$")] = None,
        starts_from: Annotated[AwareDatetime | None, Query(alias="from")] = None,
        starts_to: Annotated[AwareDatetime | None, Query(alias="to")] = None,
    ):
        items, total = service.list_bookings(
            db, ctx, resource_id=resource_id, event_id=event_id, mine=mine, status=status,
            starts_from=starts_from, starts_to=starts_to, limit=paging.limit,
            offset=paging.offset)
        return Page(items=items, total=total, limit=paging.limit, offset=paging.offset)

    @r.post("/bookings", status_code=201, response_model=BookingOut)
    def create_booking(body: BookingCreate, ctx: Ctx, db: DbSession,
                       idempotency_key: Annotated[str | None, Header()] = None):
        code, payload, replayed = run_idempotent(
            db, ctx, "bookings.create", idempotency_key, body.model_dump(mode="json"),
            lambda: BookingOut.model_validate(service.create_booking(db, ctx, body)))
        return JSONResponse(payload, status_code=code,
                            headers={"Idempotent-Replayed": "true"} if replayed else None)

    @r.post("/bookings/blocks", status_code=201, response_model=BookingOut)
    def create_block(body: BlockCreate, ctx: Ctx, db: DbSession):
        b = service.create_block(db, ctx, body)
        db.commit()
        return b

    @r.get("/bookings/{booking_id}", response_model=BookingOut)
    def get_booking(booking_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return service.get_booking(db, ctx, booking_id)

    @r.post("/bookings/{booking_id}/cancel", response_model=BookingOut)
    def cancel(booking_id: uuid.UUID, ctx: Ctx, db: DbSession, body: CancelIn | None = None):
        b = service.cancel_booking(db, ctx, booking_id, body.reason if body else None)
        db.commit()
        return b

    @r.post("/bookings/{booking_id}/reschedule", response_model=BookingOut)
    def reschedule(booking_id: uuid.UUID, body: BookingReschedule, ctx: Ctx, db: DbSession):
        b = service.reschedule_booking(db, ctx, booking_id, body)
        db.commit()
        return b

    return r
