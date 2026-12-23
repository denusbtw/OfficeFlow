import asyncio
import hmac
import logging
import re
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, Response
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import errors
from app.api import ai, knowledge, telegram_booking_cancel, telegram_read, telegram_rsvp
from app.checkpoints.saver import close_pool
from app.config import get_settings
from app.db import get_engine
from app.ingestion.pipeline import recover_interrupted
from app.observability import (
    MetricsMiddleware,
    configure_logging,
    correlation_id,
    llm_probe,
    metrics_payload,
)
from app.openapi import install_openapi

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class CorrelationIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        request.state.correlation_id = incoming if _SAFE_ID.match(incoming) else str(uuid.uuid4())
        token = correlation_id.set(request.state.correlation_id)
        try:
            response = await call_next(request)
        finally:
            correlation_id.reset(token)
        response.headers["X-Request-ID"] = request.state.correlation_id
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


@asynccontextmanager
async def lifespan(_: FastAPI):
    stop = asyncio.Event()

    async def recover() -> None:
        while not stop.is_set():
            try:
                await asyncio.to_thread(recover_interrupted)
            except Exception:
                logging.getLogger(__name__).exception("Ingestion recovery failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=30)
            except TimeoutError:
                continue

    worker = asyncio.create_task(recover())
    try:
        yield
    finally:
        stop.set()
        await worker
        close_pool()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_format, settings.log_level)
    app = FastAPI(
        title="OfficeFlow AI service",
        lifespan=lifespan,
        version="0.1.0",
        description="Knowledge assistant (RAG) and workplace agent with human "
        "confirmation. Acts only with the signed-in person's session.",
    )
    app.add_middleware(MetricsMiddleware)  # innermost: sees the matched route
    # Uploads: the file limit plus room for the multipart envelope.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_upload_bytes + 64 * 1024)
    app.add_middleware(CorrelationIdMiddleware)
    errors.install(app)
    app.include_router(ai.router, prefix="/api/v1")
    app.include_router(knowledge.router, prefix="/api/v1")
    app.include_router(telegram_read.router)
    app.include_router(telegram_rsvp.router)
    app.include_router(telegram_booking_cancel.router)

    @app.get("/healthz", tags=["health"])
    def healthz():
        return {"status": "ok"}

    @app.get("/readyz", tags=["health"])
    def readyz():
        # Application readiness: its own database. Deliberately NOT the LLM (see /llmz),
        # so a GPU host outage does not take the knowledge base and history offline.
        try:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
        except SQLAlchemyError as exc:
            raise errors.ApiError("Database is unavailable", code="not_ready", status=503) from exc
        return {"status": "ready"}

    @app.get("/llmz", tags=["health"])
    def llmz(response: Response):
        up, detail = llm_probe()
        response.status_code = 200 if up else 503
        return {"llm": "up" if up else "down", "provider": settings.llm_provider, "detail": detail}

    @app.get("/metrics", tags=["health"], include_in_schema=False)
    def metrics(authorization: str | None = Header(default=None)):
        token = settings.metrics_token.get_secret_value() if settings.metrics_token else ""
        if token and not hmac.compare_digest(
            (authorization or "").encode(), f"Bearer {token}".encode()
        ):
            return Response(status_code=401)
        body, ctype = metrics_payload()
        return Response(body, media_type=ctype)

    install_openapi(app)
    return app


app = create_app()
