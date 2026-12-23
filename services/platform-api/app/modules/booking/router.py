import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import JSONResponse, Response
from pydantic import AwareDatetime

from app.core.context import DbSession, TenantContext
from app.core.errors import PreconditionFailed
from app.core.idempotency import run_idempotent
from app.core.modules import require_enabled
from app.core.paging import Paging
from app.core.schemas import Page
from app.modules.booking import calendar_admin as cal
from app.modules.booking import service
from app.modules.booking.schemas import (
    AvailabilityOut,
    BlockCreate,
    BookingCreate,
    BookingDecisionIn,
    BookingOut,
    BookingReschedule,
    CalendarConnectionCreate,
    CalendarConnectionOut,
    CancelIn,
    ConnectionTestIn,
    DepartmentQuotaCreate,
    DepartmentQuotaOut,
    FloorPlanCreate,
    FloorPlanOut,
    MockCalendarIn,
    MockEventIn,
    MockEventOut,
    MockOutageIn,
    RecurringBookingCreate,
    ResourceCalendarIn,
    ResourceCreate,
    ResourceOut,
    ResourceType,
    ResourceUpdate,
    SyncIssueOut,
    WaitlistCreate,
    WaitlistOut,
)

Ctx = Annotated[TenantContext, Depends(require_enabled(service.MODULE_ID))]


def _parse_if_match(if_match: str | None) -> int | None:
    if not if_match:
        return None
    try:
        return int(if_match.strip().removeprefix("W/").strip('"'))
    except ValueError:
        raise PreconditionFailed("Malformed If-Match header") from None


def build_router() -> APIRouter:
    r = APIRouter(tags=["booking"])

    # ---------------------------------------------------------------- floor plans

    @r.get("/floor-plans", response_model=list[FloorPlanOut])
    def list_floor_plans(ctx: Ctx, db: DbSession):
        return service.list_floor_plans(db, ctx)

    @r.post("/floor-plans", status_code=201, response_model=FloorPlanOut)
    def create_floor_plan(body: FloorPlanCreate, ctx: Ctx, db: DbSession):
        fp = service.create_floor_plan(db, ctx, body)
        db.commit()
        return fp

    @r.get("/floor-plans/{floor_plan_id}", response_model=FloorPlanOut)
    def get_floor_plan(floor_plan_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return service.get_floor_plan(db, ctx, floor_plan_id)

    # ---------------------------------------------------------------- resources

    @r.get("/resources", response_model=list[ResourceOut])
    def list_resources(
        ctx: Ctx,
        db: DbSession,
        resource_type: ResourceType | None = None,
        include_inactive: bool = False,
        floor_plan_id: uuid.UUID | None = None,
    ):
        return service.list_resources(db, ctx, resource_type, include_inactive, floor_plan_id)

    @r.post("/resources", status_code=201, response_model=ResourceOut)
    def create_resource(body: ResourceCreate, ctx: Ctx, db: DbSession):
        res = service.create_resource(db, ctx, body)
        db.commit()
        return res

    # Declared before /resources/{resource_id} so "availability" is not parsed as an id.
    @r.get("/resources/availability", response_model=list[AvailabilityOut])
    def availability(
        ctx: Ctx,
        db: DbSession,
        starts_at: Annotated[AwareDatetime, Query(alias="from")],
        ends_at: Annotated[AwareDatetime, Query(alias="to")],
        resource_type: ResourceType | None = None,
        min_capacity: Annotated[int | None, Query(ge=1)] = None,
    ):
        return [
            AvailabilityOut(
                resource=ResourceOut.model_validate(res),
                available=ok,
                remaining_capacity=rem,
            )
            for res, ok, rem in service.availability(
                db, ctx, starts_at, ends_at, resource_type, min_capacity
            )
        ]

    @r.get("/resources/{resource_id}", response_model=ResourceOut)
    def get_resource(resource_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return service.get_resource(db, ctx, resource_id)

    @r.patch("/resources/{resource_id}", response_model=ResourceOut)
    def update_resource(resource_id: uuid.UUID, body: ResourceUpdate, ctx: Ctx, db: DbSession):
        res = service.update_resource(db, ctx, resource_id, body)
        db.commit()
        return res

    @r.post("/resources/{resource_id}/waitlist", status_code=201, response_model=WaitlistOut)
    def join_waitlist(resource_id: uuid.UUID, body: WaitlistCreate, ctx: Ctx, db: DbSession):
        entry = service.join_waitlist(db, ctx, resource_id, body)
        db.commit()
        return entry

    @r.get("/resources/{resource_id}/waitlist", response_model=list[WaitlistOut])
    def list_waitlist(resource_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return service.list_waitlist(db, ctx, resource_id)

    @r.get("/waitlist", response_model=list[WaitlistOut])
    def my_waitlist(ctx: Ctx, db: DbSession):
        return service.my_waitlist(db, ctx)

    @r.delete("/waitlist/{entry_id}", status_code=204)
    def leave_waitlist(entry_id: uuid.UUID, ctx: Ctx, db: DbSession):
        service.leave_waitlist(db, ctx, entry_id)
        db.commit()
        return Response(status_code=204)

    # ---------------------------------------------------------------- bookings

    @r.get("/bookings", response_model=Page[BookingOut])
    def list_bookings(
        ctx: Ctx,
        db: DbSession,
        paging: Paging,
        resource_id: uuid.UUID | None = None,
        event_id: uuid.UUID | None = None,
        mine: bool = False,
        status: Annotated[
            str | None,
            Query(
                pattern="^(PENDING_APPROVAL|PENDING_EXTERNAL|CONFIRMED|REJECTED|SYNC_ERROR|CANCELLED|NO_SHOW)$"
            ),
        ] = None,
        starts_from: Annotated[AwareDatetime | None, Query(alias="from")] = None,
        starts_to: Annotated[AwareDatetime | None, Query(alias="to")] = None,
        sync_failed: bool = False,
    ):
        items, total = service.list_bookings(
            db,
            ctx,
            resource_id=resource_id,
            event_id=event_id,
            mine=mine,
            status=status,
            starts_from=starts_from,
            starts_to=starts_to,
            limit=paging.limit,
            offset=paging.offset,
            sync_failed=sync_failed,
        )
        return Page(
            items=service.mask_bookings(db, ctx, list(items)),
            total=total,
            limit=paging.limit,
            offset=paging.offset,
        )

    @r.post("/bookings", status_code=201, response_model=BookingOut)
    def create_booking(
        body: BookingCreate,
        ctx: Ctx,
        db: DbSession,
        idempotency_key: Annotated[str | None, Header()] = None,
    ):
        code, payload, replayed = run_idempotent(
            db,
            ctx,
            "bookings.create",
            idempotency_key,
            body.model_dump(mode="json"),
            lambda: BookingOut.model_validate(service.create_booking(db, ctx, body)),
        )
        headers = {"ETag": f'"{payload["version"]}"'}
        if replayed:
            headers["Idempotent-Replayed"] = "true"
        return JSONResponse(payload, status_code=code, headers=headers)

    @r.post("/bookings/recurring", status_code=201, response_model=list[BookingOut])
    def create_recurring_bookings(
        body: RecurringBookingCreate,
        ctx: Ctx,
        db: DbSession,
        idempotency_key: Annotated[str | None, Header()] = None,
    ):
        code, payload, replayed = run_idempotent(
            db,
            ctx,
            "bookings.recurring.create",
            idempotency_key,
            body.model_dump(mode="json"),
            lambda: [
                BookingOut.model_validate(b)
                for b in service.create_recurring_bookings(db, ctx, body)
            ],
        )
        headers = {"Idempotent-Replayed": "true"} if replayed else None
        return JSONResponse(payload, status_code=code, headers=headers)

    @r.post("/bookings/blocks", status_code=201, response_model=BookingOut)
    def create_block(
        body: BlockCreate,
        ctx: Ctx,
        db: DbSession,
        idempotency_key: Annotated[str | None, Header()] = None,
    ):
        code, payload, replayed = run_idempotent(
            db,
            ctx,
            "bookings.blocks.create",
            idempotency_key,
            body.model_dump(mode="json"),
            lambda: BookingOut.model_validate(service.create_block(db, ctx, body)),
        )
        headers = {"ETag": f'"{payload["version"]}"'}
        if replayed:
            headers["Idempotent-Replayed"] = "true"
        return JSONResponse(payload, status_code=code, headers=headers)

    @r.get("/bookings/{booking_id}", response_model=BookingOut)
    def get_booking(booking_id: uuid.UUID, ctx: Ctx, db: DbSession, response: Response):
        b = service.get_booking(db, ctx, booking_id)
        response.headers["ETag"] = f'"{b.version}"'
        return service.mask_bookings(db, ctx, [b])[0]

    @r.post("/bookings/{booking_id}/cancel", response_model=BookingOut)
    def cancel(
        booking_id: uuid.UUID,
        ctx: Ctx,
        db: DbSession,
        response: Response,
        body: CancelIn | None = None,
        if_match: Annotated[str | None, Header()] = None,
    ):
        b = service.cancel_booking(
            db,
            ctx,
            booking_id,
            body.reason if body else None,
            if_match_version=_parse_if_match(if_match),
        )
        db.commit()
        response.headers["ETag"] = f'"{b.version}"'
        return b

    @r.post("/bookings/{booking_id}/reschedule", response_model=BookingOut)
    def reschedule(
        booking_id: uuid.UUID,
        body: BookingReschedule,
        ctx: Ctx,
        db: DbSession,
        response: Response,
        if_match: Annotated[str | None, Header()] = None,
    ):
        b = service.reschedule_booking(
            db, ctx, booking_id, body, if_match_version=_parse_if_match(if_match)
        )
        db.commit()
        response.headers["ETag"] = f'"{b.version}"'
        return b

    @r.post("/bookings/{booking_id}/check-in", response_model=BookingOut)
    def check_in(booking_id: uuid.UUID, ctx: Ctx, db: DbSession, response: Response):
        b = service.check_in_booking(db, ctx, booking_id)
        db.commit()
        response.headers["ETag"] = f'"{b.version}"'
        return b

    @r.post("/bookings/{booking_id}/approve", response_model=BookingOut)
    def approve_booking(
        booking_id: uuid.UUID,
        ctx: Ctx,
        db: DbSession,
        response: Response,
        body: BookingDecisionIn | None = None,
    ):
        b = service.approve_booking(db, ctx, booking_id, body.comment if body else None)
        db.commit()
        response.headers["ETag"] = f'"{b.version}"'
        return b

    @r.post("/bookings/{booking_id}/reject", response_model=BookingOut)
    def reject_booking(
        booking_id: uuid.UUID,
        ctx: Ctx,
        db: DbSession,
        response: Response,
        body: BookingDecisionIn | None = None,
    ):
        b = service.reject_booking(db, ctx, booking_id, body.comment if body else None)
        db.commit()
        response.headers["ETag"] = f'"{b.version}"'
        return b

    @r.get("/booking/quotas", response_model=list[DepartmentQuotaOut])
    def list_quotas(ctx: Ctx, db: DbSession):
        return service.list_department_quotas(db, ctx)

    @r.put("/booking/quotas", response_model=DepartmentQuotaOut)
    def upsert_quota(body: DepartmentQuotaCreate, ctx: Ctx, db: DbSession):
        q = service.upsert_department_quota(db, ctx, body)
        db.commit()
        return q

    @r.delete("/booking/quotas/{quota_id}", status_code=204)
    def delete_quota(quota_id: uuid.UUID, ctx: Ctx, db: DbSession):
        service.delete_department_quota(db, ctx, quota_id)
        db.commit()
        return Response(status_code=204)

    @r.post("/bookings/{booking_id}/retry-sync", response_model=BookingOut)
    def retry_sync(booking_id: uuid.UUID, ctx: Ctx, db: DbSession):
        b = service.retry_sync(db, ctx, booking_id)
        db.commit()
        return b

    @r.get(
        "/bookings/{booking_id}/ics",
        response_class=Response,
        responses={200: {"content": {"text/calendar": {}}}},
    )
    def booking_ics(booking_id: uuid.UUID, ctx: Ctx, db: DbSession):
        b = service.get_booking(db, ctx, booking_id)
        res = service.get_resource(db, ctx, b.resource_id)
        return Response(
            cal.ics(res, service.mask_bookings(db, ctx, [b])),
            media_type="text/calendar; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{b.id}.ics"'},
        )

    @r.get(
        "/resources/{resource_id}/ics",
        response_class=Response,
        responses={200: {"content": {"text/calendar": {}}}},
    )
    def resource_ics(
        resource_id: uuid.UUID,
        ctx: Ctx,
        db: DbSession,
        starts_from: Annotated[AwareDatetime, Query(alias="from")],
        starts_to: Annotated[AwareDatetime, Query(alias="to")],
    ):
        res = service.get_resource(db, ctx, resource_id)
        items, _ = service.list_bookings(
            db,
            ctx,
            resource_id=resource_id,
            statuses=("CONFIRMED", "PENDING_EXTERNAL"),
            starts_from=starts_from,
            starts_to=starts_to,
            limit=1000,
            offset=0,
        )
        visible = service.mask_bookings(db, ctx, list(items))
        return Response(cal.ics(res, visible), media_type="text/calendar; charset=utf-8")

    # ---------------------------------------------------------------- calendars

    @r.put("/resources/{resource_id}/calendar", response_model=ResourceOut)
    def set_calendar(resource_id: uuid.UUID, body: ResourceCalendarIn, ctx: Ctx, db: DbSession):
        res = cal.set_resource_calendar(db, ctx, resource_id, body)
        db.commit()
        return res

    @r.post("/resources/{resource_id}/calendar/pull")
    def pull_now(resource_id: uuid.UUID, ctx: Ctx, db: DbSession) -> dict:
        stats = cal.pull_now(db, ctx, resource_id)
        db.commit()
        return stats

    @r.get("/calendar-connections", response_model=list[CalendarConnectionOut])
    def list_connections(ctx: Ctx, db: DbSession):
        return cal.list_connections(db, ctx)

    @r.post("/calendar-connections", status_code=201, response_model=CalendarConnectionOut)
    def create_connection(body: CalendarConnectionCreate, ctx: Ctx, db: DbSession):
        c = cal.create_connection(db, ctx, body)
        db.commit()
        return c

    @r.get("/calendar-connections/{connection_id}", response_model=CalendarConnectionOut)
    def get_connection(connection_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return cal.get_connection(db, ctx, connection_id)

    @r.post("/calendar-connections/{connection_id}/test", response_model=CalendarConnectionOut)
    def test_connection(
        connection_id: uuid.UUID, ctx: Ctx, db: DbSession, body: ConnectionTestIn | None = None
    ):
        c = cal.test_connection(db, ctx, connection_id, body.calendar_id if body else None)
        db.commit()
        return c

    @r.post("/calendar-connections/{connection_id}/revoke", response_model=CalendarConnectionOut)
    def revoke_connection(connection_id: uuid.UUID, ctx: Ctx, db: DbSession):
        c = cal.revoke_connection(db, ctx, connection_id)
        db.commit()
        return c

    @r.get("/calendar-sync-issues", response_model=Page[SyncIssueOut])
    def list_issues(
        ctx: Ctx,
        db: DbSession,
        paging: Paging,
        status: Annotated[str | None, Query(pattern="^(OPEN|RESOLVED)$")] = None,
    ):
        items, total = cal.list_issues(db, ctx, status, paging.limit, paging.offset)
        return Page(items=items, total=total, limit=paging.limit, offset=paging.offset)

    @r.post("/calendar-sync-issues/{issue_id}/resolve", response_model=SyncIssueOut)
    def resolve_issue(issue_id: uuid.UUID, ctx: Ctx, db: DbSession):
        i = cal.resolve_issue(db, ctx, issue_id)
        db.commit()
        return i

    # Mock provider controls: simulate changes made directly in the calendar (dev/test only).
    @r.get("/calendar-connections/{connection_id}/mock/events", response_model=list[MockEventOut])
    def mock_events(connection_id: uuid.UUID, calendar_id: str, ctx: Ctx, db: DbSession):
        return cal.mock_list(db, ctx, connection_id, calendar_id)

    @r.put("/calendar-connections/{connection_id}/mock/events", response_model=MockEventOut)
    def mock_put(connection_id: uuid.UUID, body: MockEventIn, ctx: Ctx, db: DbSession):
        e = cal.mock_put(db, ctx, connection_id, body)
        db.commit()
        return e

    @r.post("/calendar-connections/{connection_id}/mock/expire-sync-tokens", status_code=204)
    def mock_expire(connection_id: uuid.UUID, body: MockCalendarIn, ctx: Ctx, db: DbSession):
        cal.mock_expire_tokens(db, ctx, connection_id, body.calendar_id)
        db.commit()
        return Response(status_code=204)

    @r.post("/calendar-connections/{connection_id}/mock/outage", status_code=204)
    def mock_outage(connection_id: uuid.UUID, body: MockOutageIn, ctx: Ctx, db: DbSession):
        cal.mock_outage(db, ctx, connection_id, body.calendar_id, body.until)
        db.commit()
        return Response(status_code=204)

    from app.modules.booking import outlook_mock

    r.include_router(outlook_mock.build_router())
    return r
