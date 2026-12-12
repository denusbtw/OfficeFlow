"""Background worker: `python -m app.worker`. Dispatches the outbox and runs due
scheduled jobs (ADR-0009). Safe to run several replicas: deliveries are claimed
with SKIP LOCKED, each job runs under an advisory lock."""

import logging
import signal
import time

from app.core import mailer, telegram
from app.core.config import get_settings
from app.core.db import get_engine
from app.core.observability import (
    JOB_RUNS,
    NOTIFICATION_SENDS,
    OUTBOX_DELIVERIES,
    REGISTRY,
    WEBHOOK_DELIVERIES,
)
from app.core.outbox import dispatch_once
from app.core.scheduler import run_due
from app.core.webhooks import send_due
from app.main import create_app

log = logging.getLogger("officeflow.worker")
# httpx logs every webhook request URL at INFO; URLs may embed receiver secrets.
logging.getLogger("httpx").setLevel(logging.WARNING)
_running = True


def _stop(*_):
    global _running
    _running = False


def record(stats: dict, counter, **labels) -> None:
    for result, n in stats.items():
        if n:
            counter.labels(result=result, **labels).inc(n)


def record_jobs(out: dict) -> None:
    for name, result in out.items():
        if result == "skipped":
            continue
        failed = isinstance(result, str) and result.startswith("error:")
        JOB_RUNS.labels(job=name, result="failed" if failed else "ok").inc()


def main(poll_seconds: float = 2.0) -> None:
    create_app()  # registers modules, consumers and notification builders
    get_engine()
    from app.core import db as dbmod

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    settings = get_settings()
    scheduler_enabled = settings.scheduler_enabled
    if settings.worker_metrics_port:
        from prometheus_client import start_http_server

        start_http_server(settings.worker_metrics_port, registry=REGISTRY)
    log.info("worker started (scheduler %s)", "on" if scheduler_enabled else "off")
    while _running:
        if scheduler_enabled:
            try:
                record_jobs(run_due(dbmod._SessionLocal))
            except Exception:  # noqa: BLE001 - e.g. DB unavailable; retried next loop
                log.exception("scheduler pass failed")
        stats = dispatch_once(dbmod._SessionLocal)
        sent = send_due(dbmod._SessionLocal)
        tg = telegram.send_due(dbmod._SessionLocal)
        mail = mailer.send_due(dbmod._SessionLocal)
        record(stats, OUTBOX_DELIVERIES)
        record(sent, WEBHOOK_DELIVERIES)
        record(tg, NOTIFICATION_SENDS, channel="telegram")
        record(mail, NOTIFICATION_SENDS, channel="email")
        if not any(v for d in (stats, sent, tg, mail) for v in d.values()):
            time.sleep(poll_seconds)
    log.info("worker stopped")


if __name__ == "__main__":
    main()
