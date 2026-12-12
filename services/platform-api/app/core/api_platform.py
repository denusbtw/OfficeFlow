"""Platform-operator endpoints. Not tenant-scoped: they expose no tenant data."""

from datetime import datetime
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.core.context import CurrentPrincipal, DbSession
from app.core.errors import Forbidden
from app.core.scheduler import JobState, registered_jobs

router = APIRouter(prefix="/platform", tags=["operations"])


class JobOut(BaseModel):
    name: str
    interval_seconds: int
    next_run_at: datetime | None
    last_started_at: datetime | None
    last_finished_at: datetime | None
    last_status: str | None
    last_error: str | None
    last_result: dict[str, Any] | None
    run_count: int
    failure_count: int


@router.get("/jobs", response_model=list[JobOut])
def list_jobs(principal: CurrentPrincipal, db: DbSession):
    if not principal.user.is_platform_operator:
        raise Forbidden("Platform operators only")
    states = {s.name: s for s in db.scalars(select(JobState))}
    out = []
    for job in sorted(registered_jobs(), key=lambda j: j.name):
        s = states.get(job.name)
        out.append(
            JobOut(
                name=job.name,
                interval_seconds=int(job.interval.total_seconds()),
                next_run_at=s.next_run_at if s else None,
                last_started_at=s.last_started_at if s else None,
                last_finished_at=s.last_finished_at if s else None,
                last_status=s.last_status if s else None,
                last_error=s.last_error if s else None,
                last_result=s.last_result if s else None,
                run_count=s.run_count if s else 0,
                failure_count=s.failure_count if s else 0,
            )
        )
    return out
