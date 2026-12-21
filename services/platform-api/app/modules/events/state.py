"""Event lifecycle state machine. Every legal transition is listed here; anything
else is rejected with 409 invalid_state_transition."""

from enum import StrEnum


class S(StrEnum):
    DRAFT = "DRAFT"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    SCHEDULED = "SCHEDULED"
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


TRANSITIONS: dict[str, tuple[frozenset[S], S]] = {
    "submit": (frozenset({S.DRAFT}), S.PENDING_APPROVAL),
    "approve": (frozenset({S.PENDING_APPROVAL}), S.APPROVED),
    "reject": (frozenset({S.PENDING_APPROVAL}), S.REJECTED),
    "revise": (frozenset({S.REJECTED}), S.DRAFT),
    # DRAFT -> SCHEDULED only when no approval is required (checked by the service).
    "publish": (frozenset({S.DRAFT, S.APPROVED}), S.SCHEDULED),
    "start": (frozenset({S.SCHEDULED}), S.ACTIVE),
    "complete": (frozenset({S.ACTIVE}), S.COMPLETED),
    "cancel": (
        frozenset({S.DRAFT, S.PENDING_APPROVAL, S.APPROVED, S.REJECTED, S.SCHEDULED, S.ACTIVE}),
        S.CANCELLED,
    ),
}

EDITABLE = frozenset({S.DRAFT, S.REJECTED})
PUBLIC = frozenset({S.SCHEDULED, S.ACTIVE, S.COMPLETED, S.CANCELLED})
INVITABLE = frozenset({S.DRAFT, S.PENDING_APPROVAL, S.APPROVED, S.SCHEDULED})
TERMINAL = frozenset({S.COMPLETED, S.CANCELLED})


def target(action: str, current: str) -> S | None:
    allowed, to = TRANSITIONS[action]
    return to if S(current) in allowed else None
