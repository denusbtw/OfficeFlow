# ADR-0006: Transactional outbox on PostgreSQL

Status: accepted, 2026-12-09

## Context

Business changes must reliably trigger notifications and, later, calendar sync
and n8n workflows. Calling those systems inside the request transaction either
loses messages (call after commit, process dies) or sends messages for
transactions that roll back (call before commit).

## Decision

- `integration.outbox_events` stores the event: id, tenant, type, payload
  version, payload, correlation id, created_at.
- `integration.outbox_deliveries` stores one row per (event, consumer) with
  status `PENDING | DELIVERED | DEAD`, attempts, next_attempt_at, last_error.
  `UNIQUE(event_id, consumer)` is the duplicate guard.
- `outbox.emit()` writes both in the caller's transaction.
- The dispatcher (`python -m app.worker`, any number of replicas) claims one due
  delivery at a time with `FOR UPDATE SKIP LOCKED`, runs the consumer in a
  savepoint and records the outcome in the same transaction.
- Retry: exponential backoff from 10 s, capped at 1 h, ±20 % jitter. After
  `max_attempts` (default 8) the delivery becomes `DEAD`.
- Operations: `GET /outbox/deliveries` (filter by status/type) and
  `POST /outbox/deliveries/{id}/replay`, tenant-scoped, permission
  `outbox.operate` (org admins).
- Consumers that write only to this database are effectively exactly-once.
  Consumers with external effects are at-least-once and must deduplicate on the
  delivery id. The in-app notification consumer inserts with
  `ON CONFLICT (source_delivery_id, user_id) DO NOTHING`.
- Recipients are filtered to ACTIVE members of the event's tenant inside the
  consumer, so a stale or malformed payload cannot notify another tenant.

## Why not Kafka/RabbitMQ/Redis

At 10–100 users per tenant the throughput is tiny; an extra broker adds a
component to run, secure and back up, and still needs an outbox to be
consistent with the database. The spec allows PostgreSQL-backed delivery.

## Consequences and limits

- Polling latency is up to the worker poll interval (2 s).
- One delivery per transaction: simple and safe, not the fastest. Batch when
  volume requires it.
- No retention job yet: delivered rows accumulate.
- Platform-wide (cross-tenant) operator view is not implemented; operators use
  SQL for now.
- No n8n consumer exists yet. The contract n8n will consume is the outbox event
  type + payload version, so the runtime stays replaceable (spec 13.6).
