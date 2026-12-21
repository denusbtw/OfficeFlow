"""Background worker: `python -m app.worker`. Dispatches the outbox and runs due
scheduled jobs (ADR-0009). Safe to run several replicas: deliveries are claimed
with SKIP LOCKED, each job runs under an advisory lock."""

import logging
import signal
import time

from app.core import mailer, modules, telegram
from app.core.config import get_settings
from app.core.db import get_engine, session_factory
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


def run_iteration(sessions, *, scheduler_enabled: bool = True) -> bool:
    """Execute one resilient worker pass. Returns True if any work was done."""
    if scheduler_enabled:
        try:
            record_jobs(run_due(sessions))
        except Exception:  # noqa: BLE001 - e.g. DB unavailable; retried next loop
            log.exception("scheduler pass failed")

    did_work = False
    for name, fn, counter, labels in (
        ("outbox.dispatch_once", dispatch_once, OUTBOX_DELIVERIES, {}),
        ("webhooks.send_due", send_due, WEBHOOK_DELIVERIES, {}),
        ("telegram.send_due", telegram.send_due, NOTIFICATION_SENDS, {"channel": "telegram"}),
        ("mailer.send_due", mailer.send_due, NOTIFICATION_SENDS, {"channel": "email"}),
    ):
        try:
            stats = fn(sessions)
        except Exception:  # noqa: BLE001 - isolate transient DB/network errors per stage
            log.exception("%s pass failed", name)
            continue
        record(stats, counter, **labels)
        if any(stats.values()):
            did_work = True
    return did_work


def main(poll_seconds: float = 2.0) -> None:
    create_app()  # registers modules, consumers and notification builders
    modules.migrate_modules(get_engine())
    sessions = session_factory()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    settings = get_settings()
    scheduler_enabled = settings.scheduler_enabled
    if settings.worker_metrics_port:
        from prometheus_client import start_http_server

        start_http_server(settings.worker_metrics_port, registry=REGISTRY)
    log.info("worker started (scheduler %s)", "on" if scheduler_enabled else "off")
    while _running:
        did_work = run_iteration(sessions, scheduler_enabled=scheduler_enabled)
        if not did_work:
            time.sleep(poll_seconds)
    log.info("worker stopped")


if __name__ == "__main__":
    main()
