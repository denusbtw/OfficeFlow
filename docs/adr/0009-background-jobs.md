# ADR-0009: Background jobs in the worker process

Status: accepted (slice 4)

## Context

Several rules depend on time passing, not on a request: food sessions must lock
at their deadline, events move to ACTIVE/COMPLETED, participants get reminders,
and the outbox grows without bound. Before this slice these were manual or
missing.

## Decision

- A small in-process scheduler (`app/core/scheduler.py`) runs inside the existing
  worker (`python -m app.worker`), before each outbox dispatch pass. No Celery,
  no Redis, no extra service: one more moving part was not justified at
  10–100 people per tenant.
- Each job has a name, a fixed interval and a function `(db, ctx) -> dict`.
  Modules register their jobs in `on_register`; platform jobs in `app/core/jobs.py`.
- Per job and pass: one transaction, `pg_try_advisory_xact_lock(hash('job:'+name))`.
  A replica that does not get the lock skips; the lock is released with the
  transaction, so a crashed worker never leaves it held.
- State row `integration.scheduled_jobs` (next run, last status/error/result,
  counters). The job body runs in a savepoint: on failure its writes are rolled
  back, the failure is recorded, and it is retried at the next interval.
- Jobs are cross-tenant system operations: they select only rows whose state and
  timestamps make the action due, take `FOR UPDATE SKIP LOCKED` where they modify
  rows that users also modify, work in bounded batches (`OFFICEFLOW_JOB_BATCH_SIZE`),
  and audit with `actor_user_id = NULL`.
- Per-organization opt-outs (`auto_lifecycle`, `reminder_hours_before`) are
  applied in SQL so opted-out tenants never fill a batch.
- Reminders are de-duplicated by a unique `(event_id, kind)` row in
  `events.event_reminders`, not by job timing.
- Operators see job state at `GET /api/v1/platform/jobs` (platform operators
  only, no tenant data).

## Consequences

- Precision is the job interval (1 min for deadlines/lifecycle, 5 min for
  reminders) plus the worker's poll sleep. Not suitable for second-level timing.
- If no worker runs, nothing time-based happens; `/platform/jobs` shows stale
  `last_finished_at`. Alerting on that is not implemented.
- Fixed intervals only. Cron-like schedules (e.g. "daily at 03:00 org time") would
  need a new field; not needed yet.
- One long job delays the outbox pass in that replica. Acceptable while jobs are
  batch-bounded; split into a separate process if that stops holding.
- Clock injection (`run_due(now=...)`) makes jobs testable without sleeping.
