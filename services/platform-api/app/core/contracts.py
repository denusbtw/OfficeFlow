"""What the built-in modules may ask of each other (ADR-0021, decision 3).

A module that owns data registers an implementation when it is registered; a peer
asks through this file. Peers therefore see plain values, never another module's
tables, and `tests/test_module_boundaries.py` refuses a direct import.

Something that already happened is not asked for here: it is announced through
`domain_events` (same transaction) or `outbox` (afterwards).
"""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from sqlalchemy.orm import Session

from app.core import modules
from app.core.context import TenantContext
from app.core.errors import Forbidden, InvalidState, UnprocessableEntity


@dataclass(frozen=True)
class EventRef:
    id: uuid.UUID
    status: str
    capabilities: frozenset[str]
    can_link: bool  # the caller may attach bookings, food or money to it


class EventsContract(Protocol):
    def ref(self, db: Session, ctx: TenantContext, event_id: uuid.UUID) -> EventRef:
        """Raises NotFound for foreign and invisible events alike."""

    def hidden(
        self, db: Session, ctx: TenantContext, event_ids: Collection[uuid.UUID]
    ) -> set[uuid.UUID]:
        """Those invite-only events whose existence the caller must not learn."""


class FinanceContract(Protocol):
    def require_category(self, db: Session, org_id: uuid.UUID, category_id: uuid.UUID) -> None: ...

    def request_approval(
        self,
        db: Session,
        ctx: TenantContext,
        *,
        title: str,
        description: str,
        category_id: uuid.UUID,
        department_id: uuid.UUID | None,
        event_id: uuid.UUID | None,
        amount_minor: int,
        expected_on: date,
    ) -> uuid.UUID:
        """Creates and submits a request as the caller; returns its id."""

    def cancel_linked_request(
        self,
        db: Session,
        org_id: uuid.UUID,
        request_id: uuid.UUID,
        reason: str,
        *,
        actor_user_id: uuid.UUID | None = None,
        correlation_id: str | None = None,
    ) -> bool: ...

    def check_linked_spend(
        self, db: Session, org_id: uuid.UUID, request_id: uuid.UUID, total_minor: int
    ) -> None: ...

    def record_linked_expense(
        self,
        db: Session,
        org_id: uuid.UUID,
        request_id: uuid.UUID,
        *,
        amount_minor: int,
        currency: str,
        incurred_on: date,
        note: str,
        external_ref: str | None,
        actor_user_id: uuid.UUID,
        correlation_id: str | None = None,
        auto_complete: bool = False,
    ) -> object: ...

    def record_linked_adjustment(
        self,
        db: Session,
        org_id: uuid.UUID,
        request_id: uuid.UUID,
        *,
        kind: str,
        amount_minor: int,
        currency: str,
        reason: str,
        actor_user_id: uuid.UUID,
        correlation_id: str | None = None,
    ) -> object: ...


_providers: dict[str, Any] = {}


def provide(module_id: str, implementation: EventsContract | FinanceContract) -> None:
    _providers[module_id] = implementation


def _provider(module_id: str) -> Any:
    try:
        return _providers[module_id]
    except KeyError:
        raise RuntimeError(f"No module provides the {module_id!r} contract") from None


def events() -> EventsContract:
    return _provider("events")


def finance() -> FinanceContract:
    return _provider("finance")


FINISHED = frozenset({"CANCELLED", "COMPLETED", "REJECTED"})


def require_linkable_event(
    db: Session,
    ctx: TenantContext,
    event_id: uuid.UUID,
    *,
    capability: str,
    action: str,
    refused_statuses: frozenset[str] = FINISHED,
) -> EventRef:
    """The one rule for attaching something to an event: the module is on, the
    caller sees and manages the event, it is still open and has the capability.
    `action` completes the messages, such as "book resources for"."""
    if not modules.is_enabled(db, ctx.org_id, "events"):
        raise UnprocessableEntity("Events module is disabled", code="module_disabled")
    ev = events().ref(db, ctx, event_id)
    if not ev.can_link:
        raise Forbidden(f"Only the event organizer can {action} an event", code="permission_denied")
    if ev.status in refused_statuses:
        raise InvalidState(f"Cannot {action} an event in status {ev.status}")
    if capability not in ev.capabilities:
        raise InvalidState(
            f"Event does not have the {capability} capability",
            code=f"{capability}_capability_missing",
        )
    return ev
