import hmac
import re
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, Response
from sqlalchemy import text
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app import errors
from app.api import ai, knowledge
from app.checkpoints.saver import close_pool
from app.config import get_settings
from app.db import get_engine
from app.observability import (
    MetricsMiddleware,
    configure_logging,
    correlation_id,
    llm_probe,
    metrics_payload,
)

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
        return response


class BodyLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        limit = get_settings().max_upload_bytes + 64 * 1024
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > limit:
            return JSONResponse(
                {
                    "error": {
                        "code": "payload_too_large",
                        "message": "Request body too large",
                        "details": None,
                        "correlation_id": None,
                    }
                },
                status_code=413,
            )
        return await call_next(request)


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    close_pool()  # the LangGraph checkpoint pool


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
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(CorrelationIdMiddleware)
    errors.install(app)
    app.include_router(ai.router, prefix="/api/v1")
    app.include_router(knowledge.router, prefix="/api/v1")

    @app.get("/healthz", tags=["health"])
    def healthz():
        return {"status": "ok"}

    @app.get("/readyz", tags=["health"])
    def readyz():
        # Application readiness: its own database. Deliberately NOT the LLM (see /llmz),
        # so a GPU host outage does not take the knowledge base and history offline.
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "ready"}

    @app.get("/llmz", tags=["health"])
    def llmz(response: Response):
        up, detail = llm_probe()
        response.status_code = 200 if up else 503
        return {"llm": "up" if up else "down", "provider": settings.llm_provider, "detail": detail}

    @app.get("/metrics", tags=["health"], include_in_schema=False)
    def metrics(authorization: str | None = Header(default=None)):
        token = settings.metrics_token.get_secret_value() if settings.metrics_token else ""
        if token and not hmac.compare_digest(authorization or "", f"Bearer {token}"):
            return Response(status_code=401)
        body, ctype = metrics_payload()
        return Response(body, media_type=ctype)

    return app


app = create_app()
