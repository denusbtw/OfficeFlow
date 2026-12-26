"""Structured JSON logs with correlation ids, and Prometheus metrics (ADR-0019).

Label rule: only bounded, non-personal values (HTTP method, route template, status
class, error code, job name, consumer name). Never user names, e-mails, ids, raw
paths or message text.
"""

import contextvars
import json
import logging
import os
import sys
import time
from datetime import UTC, datetime

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
    multiprocess,
)
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector
from sqlalchemy import Connection, text

correlation_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "correlation_id", default=None
)

REGISTRY = CollectorRegistry(auto_describe=True)

HTTP_REQUESTS = Counter(
    "officeflow_http_requests_total",
    "HTTP requests by route template and status class",
    ["method", "route", "status"],
    registry=REGISTRY,
)
HTTP_DURATION = Histogram(
    "officeflow_http_request_duration_seconds",
    "HTTP request duration by route template",
    ["method", "route"],
    registry=REGISTRY,
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
BUSINESS_ERRORS = Counter(
    "officeflow_business_errors_total",
    "Requests refused with a business error code (4xx/5xx)",
    ["code"],
    registry=REGISTRY,
)
IDEMPOTENCY_HITS = Counter(
    "officeflow_idempotency_hits_total",
    "Requests whose Idempotency-Key was seen before",
    ["outcome"],
    registry=REGISTRY,
)
LOGIN_FAILURES = Counter(
    "officeflow_login_failures_total", "Failed password sign-ins", registry=REGISTRY
)
BOOKING_CONFLICTS = Counter(
    "officeflow_booking_conflicts_total",
    "Bookings refused because the slot was taken",
    registry=REGISTRY,
)
OUTBOX_DELIVERIES = Counter(
    "officeflow_outbox_deliveries_total",
    "Outbox delivery attempts by result",
    ["result"],
    registry=REGISTRY,
)
WEBHOOK_DELIVERIES = Counter(
    "officeflow_webhook_deliveries_total",
    "Outbound webhook (incl. n8n automation) attempts by result",
    ["result"],
    registry=REGISTRY,
)
NOTIFICATION_SENDS = Counter(
    "officeflow_channel_sends_total",
    "Telegram and e-mail sends by channel and result",
    ["channel", "result"],
    registry=REGISTRY,
)
JOB_RUNS = Counter(
    "officeflow_job_runs_total",
    "Scheduled job runs by job and result",
    ["job", "result"],
    registry=REGISTRY,
)


def record_error_code(code: str, status: int) -> None:
    BUSINESS_ERRORS.labels(code=code).inc()
    if code == "invalid_credentials":
        LOGIN_FAILURES.inc()
    elif code == "booking_conflict":
        BOOKING_CONFLICTS.inc()


_metrics_log = logging.getLogger("officeflow.metrics")


class BacklogCollector(Collector):
    """Gauges read from the database at scrape time (cluster-wide, not per replica:
    aggregate with max() in queries). A failed read yields no samples, never an error."""

    CORE_QUERIES: dict[str, tuple[str, str]] = {
        "officeflow_outbox_pending": (
            "Outbox deliveries waiting",
            "SELECT count(*) FROM integration.outbox_deliveries WHERE status = 'PENDING'",
        ),
        "officeflow_outbox_dead": (
            "Outbox deliveries given up",
            "SELECT count(*) FROM integration.outbox_deliveries WHERE status = 'DEAD'",
        ),
        "officeflow_webhook_dead": (
            "Webhook deliveries given up",
            "SELECT count(*) FROM integration.webhook_deliveries WHERE status = 'DEAD'",
        ),
        "officeflow_jobs_failing": (
            "Scheduled jobs whose last run failed",
            "SELECT count(*) FROM integration.scheduled_jobs WHERE last_status = 'FAILED'",
        ),
    }

    def __init__(self, engine_factory):
        self._engine_factory = engine_factory

    def describe(self):
        return []

    def collect(self):
        queries = {**self.CORE_QUERIES, **_MODULE_BACKLOG_QUERIES}
        try:
            with self._engine_factory().connect() as conn:
                conn.execute(text("SET LOCAL statement_timeout = 2000"))
                rows = {name: self._read(conn, name, sql) for name, (_, sql) in queries.items()}
        except Exception:  # noqa: BLE001 - metrics must not fail the scrape
            _metrics_log.warning("backlog metrics unavailable", exc_info=True)
            return
        for name, (doc, _) in queries.items():
            value = rows[name]
            if value is None:
                continue
            g = GaugeMetricFamily(name, doc)
            g.add_metric([], value)
            yield g

    @staticmethod
    def _read(conn: Connection, name: str, sql: str) -> float | None:
        """One gauge. A broken module query must not hide the platform's own backlog."""
        try:
            with conn.begin_nested():
                return float(conn.execute(text(sql)).scalar_one())
        except Exception:  # noqa: BLE001
            _metrics_log.warning("backlog metric %s unavailable", name, exc_info=True)
            return None


_MODULE_BACKLOG_QUERIES: dict[str, tuple[str, str]] = {}


def register_backlog_query(name: str, sql: str, doc: str | None = None) -> None:
    """Allow modules to register database backlog gauges without editing Core."""
    _MODULE_BACKLOG_QUERIES[name] = (doc or name, sql)


def unregister_backlog_query(name: str) -> None:
    _MODULE_BACKLOG_QUERIES.pop(name, None)


_backlog_collector: BacklogCollector | None = None


def install_backlog_metrics(engine_factory) -> None:
    global _backlog_collector
    if _backlog_collector is None:
        _backlog_collector = BacklogCollector(engine_factory)
        REGISTRY.register(_backlog_collector)


def metrics_payload() -> tuple[bytes, str]:
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        reg = CollectorRegistry()
        multiprocess.MultiProcessCollector(reg)
        if _backlog_collector is not None:
            reg.register(_backlog_collector)
        return generate_latest(reg), CONTENT_TYPE_LATEST
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST


def route_template(scope) -> str:
    route = scope.get("route")
    return getattr(route, "path", None) or "unmatched"


class MetricsMiddleware:
    """Pure ASGI middleware: times every HTTP request and labels it by route template."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start = time.perf_counter()
        status = {"code": 500}

        async def _send(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            route = route_template(scope)
            if route not in ("/metrics", "/healthz", "/readyz"):
                method = scope.get("method", "GET")
                HTTP_REQUESTS.labels(
                    method=method, route=route, status=f"{status['code'] // 100}xx"
                ).inc()
                HTTP_DURATION.labels(method=method, route=route).observe(
                    time.perf_counter() - start
                )


class JsonFormatter(logging.Formatter):
    """One JSON object per line; `extra=` fields are included, exceptions as text."""

    _STD = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        cid = correlation_id.get()
        if cid:
            out["correlation_id"] = cid
        for k, v in record.__dict__.items():
            if k not in self._STD and k != "color_message" and not k.startswith("_"):
                out[k] = v if isinstance(v, (str, int, float, bool, type(None))) else str(v)
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, ensure_ascii=False)


def configure_logging(fmt: str = "json", level: str = "INFO") -> None:
    root = logging.getLogger()
    if getattr(root, "_officeflow_configured", False):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        JsonFormatter()
        if fmt == "json"
        else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    root.handlers[:] = [handler]
    root.setLevel(level)
    # uvicorn installs its own handlers; route them through ours.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers[:] = []
        lg.propagate = True
    root._officeflow_configured = True  # type: ignore[attr-defined]
