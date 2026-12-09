"""Outbox worker: `python -m app.worker`. Safe to run several replicas
(deliveries are claimed with SKIP LOCKED)."""

import logging
import signal
import time

from app.core.db import get_engine
from app.core.outbox import dispatch_once
from app.main import create_app

log = logging.getLogger("officeflow.worker")
_running = True


def _stop(*_):
    global _running
    _running = False


def main(poll_seconds: float = 2.0) -> None:
    create_app()  # registers modules, consumers and notification builders
    get_engine()
    from app.core import db as dbmod

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info("outbox worker started")
    while _running:
        stats = dispatch_once(dbmod._SessionLocal)
        if not any(stats.values()):
            time.sleep(poll_seconds)
    log.info("outbox worker stopped")


if __name__ == "__main__":
    main()
