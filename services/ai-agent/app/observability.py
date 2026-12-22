"""JSON logs, correlation ids and Prometheus metrics for the AI service (ADR-0019).

Labels are bounded and non-personal: provider, tool name, run kind, status. Never
prompts, answers, document titles, user ids or raw paths. Application health
(/healthz, /readyz) is separate from LLM availability (/llmz, officeflow_ai_llm_up).
"""

import contextvars
import json
import logging
import sys
import threading
import time
from datetime import UTC, datetime

import httpx
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

correlation_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "correlation_id", default=None
)

REGISTRY = CollectorRegistry(auto_describe=True)

HTTP_REQUESTS = Counter(
    "officeflow_ai_http_requests_total",
    "HTTP requests by route template and status class",
    ["method", "route", "status"],
    registry=REGISTRY,
)
HTTP_DURATION = Histogram(
    "officeflow_ai_http_request_duration_seconds",
    "HTTP request duration by route template",
    ["method", "route"],
    registry=REGISTRY,
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120),
)
RUNS = Counter(
    "officeflow_ai_runs_total",
    "Assistant/agent runs by kind and final status",
    ["kind", "status"],
    registry=REGISTRY,
)
RUN_DURATION = Histogram(
    "officeflow_ai_run_duration_seconds",
    "End-to-end time to answer one message",
    ["kind"],
    registry=REGISTRY,
    buckets=(0.1, 0.5, 1, 2.5, 5, 10, 20, 40, 60, 120),
)
LLM_CALLS = Counter(
    "officeflow_ai_llm_calls_total",
    "Language model calls by provider and result",
    ["provider", "result"],
    registry=REGISTRY,
)
LLM_LATENCY = Histogram(
    "officeflow_ai_llm_latency_seconds",
    "Language model call latency",
    ["provider"],
    registry=REGISTRY,
    buckets=(0.1, 0.5, 1, 2, 5, 10, 20, 40, 60, 120),
)
TOOL_CALLS = Counter(
    "officeflow_ai_tool_calls_total",
    "Agent tool calls by tool and result",
    ["tool", "result"],
    registry=REGISTRY,
)
INDEXING = Counter(
    "officeflow_ai_indexing_total",
    "Document version indexing by result",
    ["result"],
    registry=REGISTRY,
)
AI_GPU_QUEUE_DEPTH = Gauge(
    "officeflow_ai_gpu_queue_depth",
    "Number of requests waiting for the GPU inference semaphore",
    registry=REGISTRY,
)


def _has_ollama_model(tags: list[str], want: str) -> bool:
    if want in tags:
        return True
    if ":" not in want:
        if f"{want}:latest" in tags:
            return True
        return any(t.split(":", 1)[0] == want for t in tags)
    return False


def llm_probe(timeout: float = 2.0) -> tuple[bool, str]:
    """Is the configured language model (and embedding model, for Ollama) reachable and present?"""
    from app.config import get_settings

    s = get_settings()
    if s.llm_provider == "fake":
        return True, "deterministic test implementation"
    try:
        if s.llm_provider == "ollama":
            r = httpx.get(f"{s.llm_base_url.rstrip('/')}/api/tags", timeout=timeout)
            if r.status_code != 200:
                return False, f"HTTP {r.status_code}"
            try:
                models = [m.get("name", "") for m in r.json().get("models", [])]
            except ValueError:
                return False, "invalid tags payload"
            if not _has_ollama_model(models, s.llm_model):
                return False, f"model {s.llm_model} not found"
            if s.embedding_provider == "ollama":
                if s.embedding_base_url.rstrip("/") == s.llm_base_url.rstrip("/"):
                    emb_models = models
                else:
                    er = httpx.get(f"{s.embedding_base_url.rstrip('/')}/api/tags", timeout=timeout)
                    if er.status_code != 200:
                        return False, f"embedding HTTP {er.status_code}"
                    try:
                        emb_models = [m.get("name", "") for m in er.json().get("models", [])]
                    except ValueError:
                        return False, "invalid embedding tags payload"
                if not _has_ollama_model(emb_models, s.embedding_model):
                    return False, f"embedding model {s.embedding_model} not found"
            return True, "ok"
        headers = {"Authorization": f"Bearer {s.llm_api_key}"} if s.llm_api_key else {}
        r = httpx.get(f"{s.llm_base_url.rstrip('/')}/models", headers=headers, timeout=timeout)
        return r.status_code == 200, f"HTTP {r.status_code}"
    except httpx.HTTPError as e:
        return False, type(e).__name__


class LlmUpCollector(Collector):
    """officeflow_ai_llm_up, probed at most every 30 s so scrapes never wait on the GPU host."""

    def __init__(self, ttl: float = 30.0):
        self._ttl, self._at, self._up = ttl, 0.0, 0.0
        self._lock = threading.Lock()

    def describe(self):
        return []

    def collect(self):
        with self._lock:
            if time.monotonic() - self._at > self._ttl:
                self._up = 1.0 if llm_probe()[0] else 0.0
                self._at = time.monotonic()
            up = self._up
        g = GaugeMetricFamily("officeflow_ai_llm_up", "1 if the language model endpoint answers")
        g.add_metric([], up)
        yield g


REGISTRY.register(LlmUpCollector())


def metrics_payload() -> tuple[bytes, str]:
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
            if route not in ("/metrics", "/healthz", "/readyz", "/llmz"):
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
