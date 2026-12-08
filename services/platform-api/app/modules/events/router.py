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
from app.modules.events import service
from app.modules.events.models import EVENT_STATUSES, RSVP_STATUSES
from app.modules.events.schemas import (
    EventCreate,
    EventOut,
    EventUpdate,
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
        ctx: Ctx, db: DbSession, paging: Paging,
        status: Annotated[str | None, Query(pattern="^(" + "|".join(EVENT_STATUSES) + ")$")] = None,
        starts_from: Annotated[AwareDatetime | None, Query(alias="from")] = None,
        starts_to: Annotated[AwareDatetime | None, Query(alias="to")] = None,
        department_id: uuid.UUID | None = None,
        mine: bool = False,
    ):
        items, total = service.list_events(
            db, ctx, status=status, starts_from=starts_from,
            starts_to=starts_to, department_id=department_id, mine=mine,
            limit=paging.limit, offset=paging.offset)
        return Page(items=items, total=total, limit=paging.limit, offset=paging.offset)

    @r.post("/events", status_code=201, response_model=EventOut,
            responses={201: {"headers": {"ETag": {"schema": {"type": "string"}}}}})
    def create_event(body: EventCreate, ctx: Ctx, db: DbSession,
                     idempotency_key: Annotated[str | None, Header()] = None):
        code, payload, replayed = run_idempotent(
            db, ctx, "events.create", idempotency_key, body.model_dump(mode="json"),
            lambda: EventOut.model_validate(service.create_event(db, ctx, body)))
        headers = {"ETag": f'"{payload["version"]}"'}
        if replayed:
            headers["Idempotent-Replayed"] = "true"
        return JSONResponse(payload, status_code=code, headers=headers)

    @r.get("/events/{event_id}", response_model=EventOut)
    def get_event(event_id: uuid.UUID, ctx: Ctx, db: DbSession, response: Response):
        ev = service.get_visible(db, ctx, event_id)
        _etag(response, ev.version)
        return ev

    @r.patch("/events/{event_id}", response_model=EventOut)
    def update_event(event_id: uuid.UUID, body: EventUpdate, ctx: Ctx, db: DbSession,
                     response: Response, if_match: Annotated[str | None, Header()] = None):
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
        def handler(event_id: uuid.UUID, ctx: Ctx, db: DbSession, response: Response,
                    body: TransitionIn | None = None):
            ev = service.transition(db, ctx, event_id, action, body.reason if body else None)
            db.commit()
            _etag(response, ev.version)
            return ev

        handler.__name__ = f"{action}_event"
        return handler

    for action in ("submit", "approve", "reject", "revise", "publish", "start", "complete",
                   "cancel"):
        r.add_api_route(f"/events/{{event_id}}/{action}", _transition(action), methods=["POST"],
                        response_model=EventOut, summary=f"{action.capitalize()} event")

    # ---------------------------------------------------------- participation

    @r.post("/events/{event_id}/invitations", response_model=InviteOut)
    def invite(event_id: uuid.UUID, body: InviteIn, ctx: Ctx, db: DbSession):
        invited, already = service.invite(db, ctx, event_id, body)
        db.commit()
        return InviteOut(invited=invited, already_participating=already)

    @r.post("/events/{event_id}/rsvp", response_model=ParticipantOut)
    def rsvp(event_id: uuid.UUID, body: RsvpIn, ctx: Ctx, db: DbSession):
        p = service.rsvp(db, ctx, event_id, body.status)
        db.commit()
        return ParticipantOut(user_id=p.user_id, full_name=ctx.user.full_name,
                              rsvp_status=p.rsvp_status, source=p.source,
                              responded_at=p.responded_at)

    @r.get("/events/{event_id}/participants", response_model=ParticipantsPage)
    def participants(
        event_id: uuid.UUID, ctx: Ctx, db: DbSession, paging: Paging,
        rsvp_status: Annotated[str | None,
                               Query(pattern="^(" + "|".join(RSVP_STATUSES) + ")$")] = None,
    ):
        rows, total, summary = service.participants(db, ctx, event_id, rsvp_status=rsvp_status,
                                                    limit=paging.limit, offset=paging.offset)
        items = [ParticipantOut(user_id=p.user_id, full_name=name, rsvp_status=p.rsvp_status,
                                source=p.source, responded_at=p.responded_at) for p, name in rows]
        return ParticipantsPage(items=items, total=total, limit=paging.limit,
                                offset=paging.offset, summary=summary)

    return r
