import re
import uuid

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.observability import correlation_id

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class CorrelationIdMiddleware(BaseHTTPMiddleware):
    """Accepts a well-formed X-Request-ID or generates one; echoes it back. Also keeps
    tenant and personal data out of browser and proxy caches."""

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
        response.headers.setdefault("Cache-Control", "no-store")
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
