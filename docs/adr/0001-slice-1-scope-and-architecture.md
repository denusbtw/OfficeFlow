# ADR-0001: Slice 1 scope and architecture

Status: accepted, 2026-12-08

## Context

The master specification describes a frontend, a modular monolith, an AI
service, n8n, Kubernetes and five business modules. Built at once, this yields a
wide, shallow skeleton. The target customers (10–100 people) do not need
distributed infrastructure to start.

## Decision

1. Build vertically. Slice 1 = tenancy + identity + scoped RBAC + module system +
   Events + Booking, with tests. Later slices: Food and Finance, then integrations
   (outbox, calendar), then AI.
2. One deployable: a FastAPI modular monolith. Modules live in
   `app/modules/<id>` and are mounted only through `ModuleSpec`. A module talks to
   another only through explicitly public functions (Booking uses
   `events.service.get_visible` and `can_link_resources`), never its tables.
3. Synchronous SQLAlchemy 2.x with psycopg 3. FastAPI runs sync endpoints in a
   thread pool; at this load it is simpler and easier to reason about
   transactions and row locks than async.
4. One PostgreSQL database with schemas `identity`, `core`, `events`, `booking`,
   `audit`. Separate databases for AI and n8n are deferred until those services
   exist.
5. Kubernetes, Helm, n8n and the AI service are out of scope until there is a
   requirement that Compose plus the monolith cannot meet.

## Consequences

Fast feedback with real tests. The cost: the spec's "independently deployable
components" are not demonstrated yet, and module boundaries are enforced by
convention and review, not by process isolation.
