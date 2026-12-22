import asyncio
import re
import uuid
from weakref import WeakKeyDictionary

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.core.observability import correlation_id

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class CorrelationIdMiddleware(BaseHTTPMiddleware):
    """Accepts a well-formed X-Request-ID or generates one; echoes it back."""

    async def dispatch(self, request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        cid = incoming if _SAFE_ID.match(incoming) else str(uuid.uuid4())
        request.state.correlation_id = cid
        token = correlation_id.set(cid)
        try:
            response = await call_next(request)
        finally:
            correlation_id.reset(token)
        response.headers["X-Request-ID"] = cid
        return response


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    """Rejects requests whose declared Content-Length exceeds the limit.

    Chunked bodies without Content-Length are not covered here; a reverse proxy
    (nginx client_max_body_size) is the primary control in deployment.
    """

    def __init__(self, app, max_bytes: int):
        super().__init__(app)
        self.max_bytes = max_bytes

    async def dispatch(self, request: Request, call_next):
        length = request.headers.get("content-length")
        if length is not None and (not length.isdigit() or int(length) > self.max_bytes):
            cid = getattr(request.state, "correlation_id", None)
            return JSONResponse(
                {
                    "error": {
                        "code": "payload_too_large",
                        "message": "Request body too large",
                        "details": None,
                        "correlation_id": cid,
                    }
                },
                status_code=413,
            )
        return await call_next(request)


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
