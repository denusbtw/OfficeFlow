"""In-process, synchronous domain-event bus.

Handlers run inside the publisher's database transaction, so a failure in a
subscriber rolls back the whole business operation. This is deliberate for
in-monolith consistency (e.g. cancelling an event cancels its bookings).
Anything that leaves the process (calendars, Telegram, n8n) must go through a
transactional outbox instead; that is not implemented in this slice.
"""

from collections import defaultdict
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

# Published when an employee leaves: modules release what the person holds.
MEMBER_DEACTIVATED = "core.member_deactivated"
# Published when an operator erases a person: modules remove what describes the person
# and is not needed for their records. The payload has `user_id` only.
PERSON_ERASED = "core.person_erased"

Handler = Callable[[Session, dict[str, Any]], None]
_subscribers: dict[str, list[Handler]] = defaultdict(list)


def subscribe(event_name: str, handler: Handler) -> None:
    if handler not in _subscribers[event_name]:
        _subscribers[event_name].append(handler)


def unsubscribe(event_name: str, handler: Handler) -> None:
    handlers = _subscribers.get(event_name)
    if handlers and handler in handlers:
        handlers.remove(handler)


def publish(db: Session, event_name: str, payload: dict[str, Any]) -> None:
    for handler in list(_subscribers.get(event_name, [])):
        handler(db, payload)
