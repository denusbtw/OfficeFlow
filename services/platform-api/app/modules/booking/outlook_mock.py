"""Development/test Outlook-shaped calendar facade, backed by the existing MOCK records.

A local test operator uses an authenticated OfficeFlow admin session, not Microsoft
OAuth. No Graph requests/invitations are sent. The supported payload subset uses
UTC times, subjects, transaction IDs and change keys; unknown fields are rejected.
"""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Path
from fastapi.responses import JSONResponse, Response
from pydantic import Field, model_validator
from sqlalchemy import select

from app.core import audit
from app.core.context import DbSession
from app.core.errors import AppError, InvalidState, NotFound, PreconditionFailed
from app.core.idempotency import run_idempotent
from app.core.schemas import Strict
from app.modules.booking import calendar_admin, providers
from app.modules.booking.models import MockCalendarEvent

CalendarId = Annotated[str, Path(min_length=1, max_length=300)]
EventId = Annotated[str, Path(min_length=1, max_length=300)]
MODE = {"X-OfficeFlow-Provider-Mode": "MOCK"}


class GraphTime(Strict):
    # Graph commonly sends a timezone-naive ISO local time plus a separate zone.
    dateTime: datetime  # noqa: N815
    timeZone: Literal["UTC"] = "UTC"  # noqa: N815

    def utc(self) -> datetime:
        offset = self.dateTime.utcoffset()
        if offset is not None and offset.total_seconds() != 0:
            raise ValueError("dateTime and UTC timeZone must agree")
        return self.dateTime.replace(tzinfo=UTC)

    @model_validator(mode="after")
    def valid_zone(self):
        self.utc()
        return self


class GraphCreate(Strict):
    subject: str = Field(min_length=1, max_length=500)
    start: GraphTime
    end: GraphTime
    transactionId: uuid.UUID  # noqa: N815


class GraphPatch(Strict):
    subject: str | None = Field(default=None, min_length=1, max_length=500)
    start: GraphTime | None = None
    end: GraphTime | None = None

    @model_validator(mode="after")
    def nonempty(self):
        if not self.model_fields_set or any(
            getattr(self, k) is None for k in self.model_fields_set
        ):
            raise ValueError("provide at least one non-null change")
        return self


def _provider(db, ctx, connection_id, calendar_id):
    # The existing helper checks active tenant permission, mode and environment.
    mock = calendar_admin._mock(db, ctx, connection_id, lock=True)
    if mock.conn.status == "REVOKED":
        raise InvalidState("Mock connection is revoked", code="connection_revoked")
    try:
        mock.test(calendar_id)
    except providers.ProviderError as exc:
        raise AppError(
            "Simulated calendar outage", status_code=503, code="mock_unavailable"
        ) from exc
    return mock


def _body(row):
    def date_time(value):
        return {
            "dateTime": value.astimezone(UTC).replace(tzinfo=None).isoformat(),
            "timeZone": "UTC",
        }

    return {
        "id": row.event_id,
        "subject": row.summary,
        "start": date_time(row.starts_at),
        "end": date_time(row.ends_at),
        "changeKey": str(row.etag),
        "isCancelled": row.status == "cancelled",
    }


def _period(start, end):
    if end <= start:
        raise AppError("end must be later than start", status_code=422, code="invalid_period")


def _check_key(row, if_match):
    if if_match is not None and if_match != f'"{row.etag}"':
        raise PreconditionFailed("Event has changed", code="version_mismatch")


def build_router() -> APIRouter:
    from app.modules.booking.router import Ctx

    prefix = "/calendar-connections/{connection_id}/mock/outlook/calendars/{calendar_id}/events"
    router = APIRouter(prefix=prefix, tags=["Mock Outlook (local only)"])

    @router.get("")
    def list_events(connection_id: uuid.UUID, calendar_id: CalendarId, ctx: Ctx, db: DbSession):
        _provider(db, ctx, connection_id, calendar_id)
        rows = db.scalars(
            select(MockCalendarEvent)
            .where(
                MockCalendarEvent.connection_id == connection_id,
                MockCalendarEvent.calendar_id == calendar_id,
                MockCalendarEvent.status != "cancelled",
            )
            .order_by(MockCalendarEvent.starts_at, MockCalendarEvent.event_id)
        ).all()
        return JSONResponse({"value": [_body(row) for row in rows]}, headers=MODE)

    @router.post("", status_code=201)
    def create_event(
        connection_id: uuid.UUID,
        calendar_id: CalendarId,
        body: GraphCreate,
        ctx: Ctx,
        db: DbSession,
    ):
        mock = _provider(db, ctx, connection_id, calendar_id)
        start, end = body.start.utc(), body.end.utc()
        _period(start, end)

        def make():
            eid = "m" + uuid.uuid4().hex
            mock.put_event(calendar_id, eid, start, end, body.subject)
            row = db.get(MockCalendarEvent, (connection_id, calendar_id, eid))
            audit.record_by(
                db, ctx, "calendar.mock_outlook_created", "calendar_connection", connection_id
            )
            return _body(row)

        code, payload, replayed = run_idempotent(
            db,
            ctx,
            "calendar.mock_outlook.create",
            str(body.transactionId),
            {
                "connection": str(connection_id),
                "calendar": calendar_id,
                "body": body.model_dump(mode="json"),
            },
            make,
        )
        return JSONResponse(
            payload,
            status_code=code,
            headers={
                **MODE,
                "ETag": f'"{payload["changeKey"]}"',
                "Idempotent-Replayed": str(replayed).lower(),
            },
        )

    @router.patch("/{event_id}")
    def patch_event(
        connection_id: uuid.UUID,
        calendar_id: CalendarId,
        event_id: EventId,
        body: GraphPatch,
        ctx: Ctx,
        db: DbSession,
        if_match: Annotated[str | None, Header()] = None,
    ):
        mock = _provider(db, ctx, connection_id, calendar_id)
        row = db.get(
            MockCalendarEvent, (connection_id, calendar_id, event_id), with_for_update=True
        )
        if row is None or row.status == "cancelled":
            raise NotFound("Event not found")
        _check_key(row, if_match)
        start, end = (
            (body.start.utc() if body.start else row.starts_at),
            (body.end.utc() if body.end else row.ends_at),
        )
        _period(start, end)
        old = row.etag
        mock.put_event(calendar_id, event_id, start, end, body.subject or row.summary)
        if row.etag != old:
            audit.record_by(
                db, ctx, "calendar.mock_outlook_updated", "calendar_connection", connection_id
            )
        payload = _body(row)
        db.commit()
        return JSONResponse(payload, headers={**MODE, "ETag": f'"{payload["changeKey"]}"'})

    @router.delete("/{event_id}", status_code=204)
    def delete_event(
        connection_id: uuid.UUID,
        calendar_id: CalendarId,
        event_id: EventId,
        ctx: Ctx,
        db: DbSession,
        if_match: Annotated[str | None, Header()] = None,
    ):
        mock = _provider(db, ctx, connection_id, calendar_id)
        row = db.get(
            MockCalendarEvent, (connection_id, calendar_id, event_id), with_for_update=True
        )
        if row is not None and row.status != "cancelled":
            _check_key(row, if_match)
            mock.delete(calendar_id, event_id)
            audit.record_by(
                db, ctx, "calendar.mock_outlook_deleted", "calendar_connection", connection_id
            )
            db.commit()
        return Response(status_code=204, headers=MODE)

    return router
