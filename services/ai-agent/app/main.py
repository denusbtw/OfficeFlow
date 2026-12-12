import re
import uuid

from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app import errors
from app.api import ai, knowledge
from app.config import get_settings

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class CorrelationIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        request.state.correlation_id = incoming if _SAFE_ID.match(incoming) else str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.correlation_id
        return response


class BodyLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        limit = get_settings().max_upload_bytes + 64 * 1024
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > limit:
            return JSONResponse({"error": {"code": "payload_too_large",
                                           "message": "Request body too large", "details": None,
                                           "correlation_id": None}}, status_code=413)
        return await call_next(request)


def create_app() -> FastAPI:
    app = FastAPI(title="OfficeFlow AI service", version="0.1.0",
                  description="Knowledge assistant (RAG) and workplace agent with human "
                              "confirmation. Acts only with the signed-in person's session.")
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(CorrelationIdMiddleware)
    errors.install(app)
    app.include_router(ai.router, prefix="/api/v1")
    app.include_router(knowledge.router, prefix="/api/v1")

    @app.get("/healthz", tags=["health"])
    def healthz():
        return {"status": "ok"}

    return app


app = create_app()
