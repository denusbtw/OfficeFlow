"""Dedicated optional read-only private AI runner. No migrations or listeners."""

import logging
import signal
from threading import Event

from app.channels import telegram_booking_cancel
from app.channels.telegram_rsvp_rpc import deliver_card, reconcile_one
from app.core import telegram_ai_jobs
from app.core.db import session_factory

log = logging.getLogger("officeflow.telegram_ai_worker")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


def main() -> None:
    if not telegram_ai_jobs.enabled():
        raise SystemExit("Private AI worker requires explicit local configuration")
    stopping = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopping.set())
    sessions = session_factory()
    while not stopping.is_set():
        try:
            result = telegram_ai_jobs.process_one(
                sessions,
                rsvp_consumer=deliver_card,
                booking_cancel_consumer=telegram_booking_cancel.deliver,
            )
            if result == "idle":
                reconcile_one()
                telegram_booking_cancel.reconcile_one()
        except Exception as exc:  # noqa: BLE001 - its text may hold DB or network details
            log.warning("private AI worker pass failed: %s", type(exc).__name__)
            result = "unavailable"
        if result in ("disabled", "idle", "unavailable"):
            stopping.wait(2.0)


if __name__ == "__main__":
    main()
