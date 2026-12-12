"""Periodic background jobs, run by the outbox worker process.

Each job runs in its own transaction under a transaction-scoped advisory lock
(`pg_try_advisory_xact_lock`), so with several worker replicas a job runs at
most once at a time; a replica that cannot take the lock skips it. The job
state row records the schedule and the outcome of the last run, for operators.

Jobs are system operations across tenants: they act only on rows whose state
and timestamps make the action due, process bounded batches, and audit with
actor_user_id = NULL.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import DateTime, Integer, String, Text, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.core.db import Base

log = logging.getLogger("officeflow.scheduler")


class JobState(Base):
    __tablename__ = "scheduled_jobs"
    __table_args__ = {"schema": "integration"}

    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status: Mapped[str | None] = mapped_column(String(20))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    run_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


@dataclass(frozen=True)
class JobContext:
    now: datetime
    correlation_id: str


JobFn = Callable[[Session, JobContext], dict[str, Any]]


@dataclass(frozen=True)
class Job:
    name: str
    interval: timedelta
    fn: JobFn


_jobs: dict[str, Job] = {}


def register_job(job: Job) -> None:
    _jobs[job.name] = job


def registered_jobs() -> list[Job]:
    return list(_jobs.values())


def run_due(
    session_factory: sessionmaker, now: datetime | None = None, only: set[str] | None = None
) -> dict[str, Any]:
    """Run every due job once. Returns {job_name: result | "skipped" | "error: ..."}."""
    out: dict[str, Any] = {}
    for job in list(_jobs.values()):
        if only is not None and job.name not in only:
            continue
        current = now or datetime.now(UTC)
        with session_factory() as db:
            got = db.scalar(
                select(func.pg_try_advisory_xact_lock(func.hashtextextended(f"job:{job.name}", 0)))
            )
            if not got:
                out[job.name] = "skipped"
                continue
            state = db.get(JobState, job.name, with_for_update=True)
            if state is None:
                state = JobState(name=job.name, run_count=0, failure_count=0)
                db.add(state)
            if state.next_run_at is not None and state.next_run_at > current:
                db.rollback()
                continue
            state.last_started_at = current
            ctx = JobContext(now=current, correlation_id=f"job-{job.name}-{uuid.uuid4().hex[:12]}")
            try:
                with db.begin_nested():
                    result = job.fn(db, ctx) or {}
                state.last_status, state.last_error, state.last_result = "OK", None, result
                out[job.name] = result
            except Exception as exc:  # noqa: BLE001 - recorded, retried next interval
                state.last_status = "FAILED"
                state.last_error = f"{type(exc).__name__}: {exc}"[:2000]
                state.failure_count += 1
                out[job.name] = f"error: {state.last_error}"
                log.exception("job %s failed", job.name)
            state.run_count += 1
            state.last_finished_at = datetime.now(UTC)
            state.next_run_at = current + job.interval
            db.commit()
    return out


def unregister_job(name: str) -> None:  # tests
    _jobs.pop(name, None)
