import hmac
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Header, Response
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core import (
    api_auth,
    api_org,
    api_outbox,
    api_platform,
    api_telegram,
    api_tokens,
    api_webhooks,
    jobs,
    modules,
    notifications,
    webhooks,
)
from app.core.config import get_settings
from app.core.db import get_engine
from app.core.errors import AppError, install_error_handlers
from app.core.middleware import (
    BodySizeLimitMiddleware,
    ConcurrencyLimitMiddleware,
    CorrelationIdMiddleware,
)
from app.core.observability import (
    MetricsMiddleware,
    configure_logging,
    install_backlog_metrics,
    metrics_payload,
)
from app.core.openapi import install_openapi

API_PREFIX = "/api/v1"


def _register_modules() -> None:
    from app.modules import registry

    jobs.register()
    registry.load_all()
    from app.channels import register as channel_registry

    channel_registry.register()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_format, settings.log_level)
    install_backlog_metrics(get_engine)
    _register_modules()
    webhooks.register()  # after modules: subscribes to their business events

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        modules.migrate_modules(get_engine())
        yield

    app = FastAPI(
        lifespan=lifespan,
        title="OfficeFlow Platform API",
        version="0.1.0",
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=f"{API_PREFIX}/docs",
    )
    # Order: the last added middleware runs first; correlation id must exist
    # before the body-size check emits an error.
    # Metrics innermost: it must see the matched route, which BaseHTTPMiddleware hides.
    app.add_middleware(MetricsMiddleware)
    # A few connections stay free for readiness probes and nested sessions.
    capacity = settings.db_pool_size + settings.db_max_overflow
    app.add_middleware(ConcurrencyLimitMiddleware, limit=max(1, capacity - 8))
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_body_bytes)
    app.add_middleware(CorrelationIdMiddleware)
    install_error_handlers(app)

    api = APIRouter(prefix=API_PREFIX)
    api.include_router(api_auth.router)
    api.include_router(api_org.router)
    api.include_router(notifications.router)
    api.include_router(api_outbox.router)
    api.include_router(api_platform.router)
    api.include_router(api_webhooks.router)
    api.include_router(api_tokens.router)
    api.include_router(api_telegram.router)
    for spec in modules.registered():
        api.include_router(spec.router_factory())
    app.include_router(api)

    @app.get("/healthz", tags=["ops"])
    def healthz():
        return {"status": "ok"}

    @app.get("/metrics", tags=["ops"], include_in_schema=False)
    def metrics(authorization: str | None = Header(default=None)):
        token = settings.metrics_token.get_secret_value() if settings.metrics_token else ""
        if token and not hmac.compare_digest(
            (authorization or "").encode(), f"Bearer {token}".encode()
        ):
            return Response(status_code=401)
        body, ctype = metrics_payload()
        return Response(body, media_type=ctype)

    @app.get("/readyz", tags=["ops"])
    def readyz():
        try:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
        except SQLAlchemyError as exc:
            raise AppError("Database is unavailable", code="not_ready", status_code=503) from exc
        return {"status": "ready"}

    install_openapi(app)
    return app


app = create_app()
