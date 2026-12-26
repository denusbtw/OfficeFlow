import asyncio
import re
import uuid
from weakref import WeakKeyDictionary

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.observability import correlation_id

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_W3C_TRACEPARENT = re.compile(r"^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$")


class CorrelationIdMiddleware(BaseHTTPMiddleware):
    """Accepts a well-formed X-Request-ID and W3C traceparent or generates them;
    echoes them back. Keeps tenant and personal data out of browser and proxy caches."""

    async def dispatch(self, request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        cid = incoming if _SAFE_ID.match(incoming) else str(uuid.uuid4())
        incoming_tp = request.headers.get("traceparent", "").strip().lower()
        traceparent = (
            incoming_tp
            if _W3C_TRACEPARENT.match(incoming_tp)
            else f"00-{uuid.uuid4().hex}-{uuid.uuid4().hex[:16]}-01"
        )
        request.state.correlation_id = cid
        request.state.traceparent = traceparent
        token = correlation_id.set(cid)
        try:
            response = await call_next(request)
        finally:
            correlation_id.reset(token)
        response.headers["X-Request-ID"] = cid
        response.headers["traceparent"] = traceparent
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


class BodySizeLimitMiddleware:
    """Rejects bodies over the limit: at once when Content-Length says so, otherwise as soon
    as the bytes received exceed it (a chunked body declares no length).

    Pure ASGI, so that `receive` can be wrapped. The exception raised there surfaces while
    the endpoint reads the body and is rendered by the normal error handlers.
    """

    def __init__(self, app: ASGIApp, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        length = Headers(scope=scope).get("content-length")
        if length is not None and (not length.isdigit() or int(length) > self.max_bytes):
            response = JSONResponse(
                {
                    "error": {
                        "code": "payload_too_large",
                        "message": "Request body too large",
                        "details": None,
                        "correlation_id": scope.get("state", {}).get("correlation_id"),
                    }
                },
                status_code=413,
            )
            await response(scope, receive, send)
            return
        received = 0

        async def limited() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise HTTPException(413, "Request body too large")
            return message

        await self.app(scope, limited, send)


UNLIMITED_PATHS = frozenset({"/healthz", "/readyz", "/metrics"})


class ConcurrencyLimitMiddleware:
    """Keeps in-flight requests below the database pool.

    Sync dependencies and endpoints run in separate thread pool steps, so a request
    can hold a connection while waiting for a thread. With more requests than
    connections that starves every thread; excess requests wait here instead,
    holding nothing.
    """

    def __init__(self, app, limit: int) -> None:
        self.app = app
        self.limit = limit
        # One per event loop: asyncio primitives must not be shared between loops.
        self._slots: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
            WeakKeyDictionary()
        )

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope["path"] in UNLIMITED_PATHS:
            await self.app(scope, receive, send)
            return
        loop = asyncio.get_running_loop()
        slots = self._slots.get(loop) or self._slots.setdefault(loop, asyncio.Semaphore(self.limit))
        async with slots:
            await self.app(scope, receive, send)
