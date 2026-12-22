import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime

from app.core.context import DbSession, TenantContext
from app.core.errors import PreconditionFailed, PreconditionRequired
from app.core.idempotency import run_idempotent
from app.core.modules import require_enabled
from app.core.schemas import Page, PageParams, page_params
from app.modules.events import extras, series, service
from app.modules.events.models import EVENT_STATUSES, RSVP_STATUSES
from app.modules.events.schemas import (
    EventCreate,
    EventOut,
    EventReschedule,
    EventUpdate,
    GuestCreate,
    GuestOut,
    InviteIn,
    InviteOut,
    ParticipantOut,
    ParticipantsPage,
    RsvpIn,
    TemplateCreate,
    TemplateOut,
    TemplateUpdate,
    TransitionIn,
)

Ctx = Annotated[TenantContext, Depends(require_enabled(service.MODULE_ID))]
Paging = Annotated[PageParams, Depends(page_params)]


def build_router() -> APIRouter:
    r = APIRouter(tags=["events"])

    # ---------------------------------------------------------- templates

    @r.get("/event-templates", response_model=list[TemplateOut])
    def list_templates(ctx: Ctx, db: DbSession, include_archived: bool = False):
        return service.list_templates(db, ctx, include_archived)

    @r.post("/event-templates", status_code=201, response_model=TemplateOut)
    def create_template(body: TemplateCreate, ctx: Ctx, db: DbSession):
        t = service.create_template(db, ctx, body)
        db.commit()
        return t

    @r.patch("/event-templates/{template_id}", response_model=TemplateOut)
    def update_template(template_id: uuid.UUID, body: TemplateUpdate, ctx: Ctx, db: DbSession):
        t = service.update_template(db, ctx, template_id, body)
        db.commit()
        return t

    # ---------------------------------------------------------- events

    def _etag(response: Response, version: int) -> None:
        response.headers["ETag"] = f'"{version}"'

    @r.get("/events", response_model=Page[EventOut])
    def list_events(
        ctx: Ctx,
        db: DbSession,
        paging: Paging,
        status: Annotated[str | None, Query(pattern="^(" + "|".join(EVENT_STATUSES) + ")$")] = None,
        starts_from: Annotated[AwareDatetime | None, Query(alias="from")] = None,
        starts_to: Annotated[AwareDatetime | None, Query(alias="to")] = None,
        department_id: uuid.UUID | None = None,
        mine: bool = False,
        archived: bool = False,
    ):
        items, total = service.list_events(
            db,
            ctx,
            status=status,
            starts_from=starts_from,
            starts_to=starts_to,
            department_id=department_id,
            mine=mine,
            archived=archived,
            limit=paging.limit,
            offset=paging.offset,
        )
        return Page(items=items, total=total, limit=paging.limit, offset=paging.offset)

    @r.post(
        "/events",
        status_code=201,
        response_model=EventOut,
        responses={201: {"headers": {"ETag": {"schema": {"type": "string"}}}}},
    )
    def create_event(
        body: EventCreate,
        ctx: Ctx,
        db: DbSession,
        idempotency_key: Annotated[str | None, Header()] = None,
    ):
        code, payload, replayed = run_idempotent(
            db,
            ctx,
            "events.create",
            idempotency_key,
            body.model_dump(mode="json"),
            lambda: EventOut.model_validate(service.create_event(db, ctx, body)),
        )
        headers = {"ETag": f'"{payload["version"]}"'}
        if replayed:
            headers["Idempotent-Replayed"] = "true"
        return JSONResponse(payload, status_code=code, headers=headers)

    @r.get("/events/{event_id}", response_model=EventOut)
    def get_event(event_id: uuid.UUID, ctx: Ctx, db: DbSession, response: Response):
        ev = service.get_visible(db, ctx, event_id)
        _etag(response, ev.version)
        return ev

    @r.post("/events/{event_id}/reschedule", response_model=EventOut)
    def reschedule_event(
        event_id: uuid.UUID,
        body: EventReschedule,
        ctx: Ctx,
        db: DbSession,
        response: Response,
        if_match: Annotated[str | None, Header()] = None,
    ):
        if not if_match:
            raise PreconditionRequired("If-Match header with the event ETag is required")
        try:
            version = int(if_match.strip().removeprefix("W/").strip('"'))
        except ValueError:
            raise PreconditionFailed("Malformed If-Match header") from None
        ev = service.reschedule(db, ctx, event_id, body, version)
        db.commit()
        _etag(response, ev.version)
        return ev

    @r.patch("/events/{event_id}", response_model=EventOut)
    def update_event(
        event_id: uuid.UUID,
        body: EventUpdate,
        ctx: Ctx,
        db: DbSession,
        response: Response,
        if_match: Annotated[str | None, Header()] = None,
    ):
        if not if_match:
            raise PreconditionRequired("If-Match header with the event ETag is required")
        try:
            version = int(if_match.strip().removeprefix("W/").strip('"'))
        except ValueError:
            raise PreconditionFailed("Malformed If-Match header") from None
        ev = service.update_event(db, ctx, event_id, body, version)
        db.commit()
        _etag(response, ev.version)
        return ev

    def _transition(action: str):
        def handler(
            event_id: uuid.UUID,
            ctx: Ctx,
            db: DbSession,
            response: Response,
            body: TransitionIn | None = None,
        ):
            ev = service.transition(db, ctx, event_id, action, body.reason if body else None)
            db.commit()
            _etag(response, ev.version)
            return ev

        handler.__name__ = f"{action}_event"
        return handler

    for action in (
        "submit",
        "approve",
        "reject",
        "revise",
        "publish",
        "start",
        "complete",
        "cancel",
    ):
        r.add_api_route(
            f"/events/{{event_id}}/{action}",
            _transition(action),
            methods=["POST"],
            response_model=EventOut,
            summary=f"{action.capitalize()} event",
        )

    @r.post("/events/{event_id}/archive", response_model=EventOut)
    def archive_event(event_id: uuid.UUID, ctx: Ctx, db: DbSession, response: Response):
        ev = service.set_archived(db, ctx, event_id, True)
        db.commit()
        _etag(response, ev.version)
        return ev

    @r.post("/events/{event_id}/unarchive", response_model=EventOut)
    def unarchive_event(event_id: uuid.UUID, ctx: Ctx, db: DbSession, response: Response):
        ev = service.set_archived(db, ctx, event_id, False)
        db.commit()
        _etag(response, ev.version)
        return ev

    # ---------------------------------------------------------- participation

    @r.post("/events/{event_id}/invitations", response_model=InviteOut)
    def invite(event_id: uuid.UUID, body: InviteIn, ctx: Ctx, db: DbSession):
        invited, already = service.invite(db, ctx, event_id, body)
        db.commit()
        return InviteOut(invited=invited, already_participating=already)

    @r.post("/events/{event_id}/rsvp", response_model=ParticipantOut)
    def rsvp(event_id: uuid.UUID, body: RsvpIn, ctx: Ctx, db: DbSession):
        p = service.rsvp(db, ctx, event_id, body.status, waitlist=body.waitlist)
        db.commit()
        return ParticipantOut(
            user_id=p.user_id,
            full_name=ctx.user.full_name,
            rsvp_status=p.rsvp_status,
            source=p.source,
            responded_at=p.responded_at,
        )

    @r.post("/events/{event_id}/waitlist", response_model=ParticipantOut)
    def join_waitlist(event_id: uuid.UUID, ctx: Ctx, db: DbSession):
        p = service.join_waitlist(db, ctx, event_id)
        db.commit()
        return ParticipantOut(
            user_id=p.user_id,
            full_name=ctx.user.full_name,
            rsvp_status=p.rsvp_status,
            source=p.source,
            responded_at=p.responded_at,
        )

    @r.delete("/events/{event_id}/participants/{user_id}", status_code=204)
    def remove_participant(event_id: uuid.UUID, user_id: uuid.UUID, ctx: Ctx, db: DbSession):
        service.remove_participant(db, ctx, event_id, user_id)
        db.commit()
        return Response(status_code=204)

    @r.get("/events/{event_id}/guests", response_model=list[GuestOut])
    def list_guests(event_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return service.list_guests(db, ctx, event_id)

    @r.post("/events/{event_id}/guests", status_code=201, response_model=GuestOut)
    def add_guest(event_id: uuid.UUID, body: GuestCreate, ctx: Ctx, db: DbSession):
        g = service.add_guest(db, ctx, event_id, body)
        db.commit()
        return g

    @r.post("/events/{event_id}/guests/{guest_id}/check-in", response_model=GuestOut)
    def check_in_guest(event_id: uuid.UUID, guest_id: uuid.UUID, ctx: Ctx, db: DbSession):
        g = service.check_in_guest(db, ctx, event_id, guest_id)
        db.commit()
        return g

    @r.get("/events/{event_id}/participants", response_model=ParticipantsPage)
    def participants(
        event_id: uuid.UUID,
        ctx: Ctx,
        db: DbSession,
        paging: Paging,
        rsvp_status: Annotated[
            str | None, Query(pattern="^(" + "|".join(RSVP_STATUSES) + ")$")
        ] = None,
    ):
        rows, total, summary = service.participants(
            db, ctx, event_id, rsvp_status=rsvp_status, limit=paging.limit, offset=paging.offset
        )
        items = [
            ParticipantOut(
                user_id=p.user_id,
                full_name=name,
                rsvp_status=p.rsvp_status,
                source=p.source,
                responded_at=p.responded_at,
            )
            for p, name in rows
        ]
        return ParticipantsPage(
            items=items, total=total, limit=paging.limit, offset=paging.offset, summary=summary
        )

    # ---------------------------------------------------------- recurring series

    def _version(if_match: str | None) -> int:
        if not if_match:
            raise PreconditionRequired("If-Match header with the series ETag is required")
        try:
            return int(if_match.strip().removeprefix("W/").strip('"'))
        except ValueError:
            raise PreconditionFailed("Malformed If-Match header") from None

    @r.get("/event-series", response_model=list[series.SeriesOut])
    def list_series(ctx: Ctx, db: DbSession):
        return [series.out(db, s) for s in series.list_series(db, ctx)]

    @r.post("/event-series", status_code=201, response_model=series.SeriesOut)
    def create_series(body: series.SeriesCreate, ctx: Ctx, db: DbSession, response: Response):
        s = series.create_series(db, ctx, body)
        db.commit()
        _etag(response, s.version)
        return series.out(db, s)

    @r.get("/event-series/{series_id}", response_model=series.SeriesOut)
    def get_series(series_id: uuid.UUID, ctx: Ctx, db: DbSession, response: Response):
        s = series.get_series(db, ctx, series_id)
        _etag(response, s.version)
        return series.out(db, s)

    @r.patch("/event-series/{series_id}", response_model=series.SeriesOut)
    def update_series(
        series_id: uuid.UUID,
        body: series.SeriesUpdate,
        ctx: Ctx,
        db: DbSession,
        response: Response,
        if_match: Annotated[str | None, Header()] = None,
    ):
        s = series.update_series(db, ctx, series_id, body, _version(if_match))
        db.commit()
        _etag(response, s.version)
        return series.out(db, s)

    @r.post("/event-series/{series_id}/submit", response_model=series.SeriesOut)
    def submit_series(series_id: uuid.UUID, ctx: Ctx, db: DbSession):
        s = series.submit_series(db, ctx, series_id)
        db.commit()
        return series.out(db, s)

    @r.post("/event-series/{series_id}/publish", response_model=series.SeriesOut)
    def publish_series(series_id: uuid.UUID, ctx: Ctx, db: DbSession):
        s = series.publish_series(db, ctx, series_id)
        db.commit()
        return series.out(db, s)

    @r.post("/event-series/{series_id}/invitations", response_model=InviteOut)
    def invite_series(series_id: uuid.UUID, body: InviteIn, ctx: Ctx, db: DbSession):
        n = series.invite_series(db, ctx, series_id, body)
        db.commit()
        return InviteOut(invited=n, already_participating=0)

    @r.post("/event-series/{series_id}/end", response_model=series.SeriesOut)
    def end_series(series_id: uuid.UUID, ctx: Ctx, db: DbSession):
        s = series.end_series(db, ctx, series_id)
        db.commit()
        return series.out(db, s)

    # ---------------------------------------------------------- attendance

    @r.post("/events/{event_id}/check-in")
    def check_in(event_id: uuid.UUID, ctx: Ctx, db: DbSession) -> dict[str, str]:
        status = extras.check_in(db, ctx, event_id)
        db.commit()
        return {"status": status}

    @r.post(
        "/events/{event_id}/check-in-code", status_code=201, response_model=extras.QrCheckInCodeOut
    )
    def issue_qr_code(
        event_id: uuid.UUID,
        ctx: Ctx,
        db: DbSession,
        body: extras.QrCheckInCodeIn | None = None,
    ):
        out = extras.issue_qr_code(db, ctx, event_id, body)
        db.commit()
        return out

    @r.post("/events/{event_id}/check-in/qr", response_model=extras.QrCheckInOut)
    def qr_check_in(event_id: uuid.UUID, body: extras.QrCheckInIn, ctx: Ctx, db: DbSession):
        out = extras.qr_check_in(db, ctx, event_id, body)
        db.commit()
        return out

    @r.get(
        "/events/{event_id}/export.ics",
        response_class=Response,
        responses={200: {"content": {"text/calendar": {}}}},
    )
    def export_event_ics(event_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return Response(
            extras.event_ics(db, ctx, event_id),
            media_type="text/calendar; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="event-{event_id}.ics"'},
        )

    @r.put("/events/{event_id}/attendance", response_model=extras.AttendanceReport)
    def record_attendance(event_id: uuid.UUID, body: extras.AttendanceIn, ctx: Ctx, db: DbSession):
        extras.record_attendance(db, ctx, event_id, body)
        db.commit()
        return extras.report(db, ctx, event_id)

    @r.get("/events/{event_id}/attendance", response_model=extras.AttendanceReport)
    def attendance(event_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return extras.report(db, ctx, event_id)

    @r.get("/events/{event_id}/report", response_model=extras.EventReport)
    def event_report(event_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return extras.event_report(db, ctx, event_id)

    @r.get(
        "/events/{event_id}/report.csv",
        response_class=Response,
        responses={200: {"content": {"text/csv": {}}}},
    )
    def event_report_csv(event_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return Response(
            extras.event_report_csv(db, ctx, event_id),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="event-{event_id}.csv"'},
        )

    # ---------------------------------------------------------- agenda

    @r.get("/events/{event_id}/sessions", response_model=list[extras.SessionOut])
    def list_sessions(event_id: uuid.UUID, ctx: Ctx, db: DbSession):
        return [
            extras.SessionOut.model_validate(x, from_attributes=True)
            for x in extras.list_sessions(db, ctx, event_id)
        ]

    @r.post("/events/{event_id}/sessions", status_code=201, response_model=extras.SessionOut)
    def add_session(event_id: uuid.UUID, body: extras.SessionIn, ctx: Ctx, db: DbSession):
        x = extras.add_session(db, ctx, event_id, body)
        db.commit()
        return extras.SessionOut.model_validate(x, from_attributes=True)

    @r.put("/events/{event_id}/sessions/{session_id}", response_model=extras.SessionOut)
    def replace_session(
        event_id: uuid.UUID, session_id: uuid.UUID, body: extras.SessionIn, ctx: Ctx, db: DbSession
    ):
        x = extras.replace_session(db, ctx, event_id, session_id, body)
        db.commit()
        return extras.SessionOut.model_validate(x, from_attributes=True)

    @r.delete("/events/{event_id}/sessions/{session_id}", status_code=204)
    def delete_session(event_id: uuid.UUID, session_id: uuid.UUID, ctx: Ctx, db: DbSession):
        extras.delete_session(db, ctx, event_id, session_id)
        db.commit()
        return Response(status_code=204)

    return r
