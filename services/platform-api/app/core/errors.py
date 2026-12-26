"""Uniform error schema: {"error": {"code", "message", "details", "correlation_id"}}."""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.observability import record_error_code


class AppError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: Any = None,
        status_code: int | None = None,
    ):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status_code:
            self.status_code = status_code
        self.details = details


class NotFound(AppError):
    status_code = 404
    code = "not_found"


class Unauthenticated(AppError):
    status_code = 401
    code = "unauthenticated"
    # RFC 9110 11.6.1: a 401 names a scheme the caller can use. Bearer (API tokens) does
    # not make browsers show their own password prompt.
    headers = {"WWW-Authenticate": 'Bearer realm="officeflow"'}


class Forbidden(AppError):
    status_code = 403
    code = "forbidden"


class Conflict(AppError):
    status_code = 409
    code = "conflict"


class InvalidState(AppError):
    status_code = 409
    code = "invalid_state_transition"


class PreconditionFailed(AppError):
    status_code = 412
    code = "precondition_failed"


class PreconditionRequired(AppError):
    status_code = 428
    code = "precondition_required"


class UnprocessableEntity(AppError):
    status_code = 422
    code = "validation_error"


class RateLimited(AppError):
    status_code = 429
    code = "rate_limited"

    def __init__(self, message: str, *, retry_after: int):
        super().__init__(message, details={"retry_after_seconds": retry_after})
        self.headers = {"Retry-After": str(retry_after)}


def _body(request: Request, code: str, message: str, details: Any = None) -> dict:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "correlation_id": getattr(request.state, "correlation_id", None),
        }
    }


_HTTP_CODES = {404: "not_found", 405: "method_not_allowed", 413: "payload_too_large"}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError):
        record_error_code(exc.code, exc.status_code)
        return JSONResponse(
            _body(request, exc.code, exc.message, exc.details),
            exc.status_code,
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        details = [
            {"loc": list(e.get("loc", ())), "msg": e.get("msg"), "type": e.get("type")}
            for e in exc.errors()
        ]
        return JSONResponse(_body(request, "validation_error", "Invalid request", details), 422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        code = _HTTP_CODES.get(exc.status_code, "http_error")
        # exc.headers carries Allow for a 405 (RFC 9110 15.5.6 requires it).
        return JSONResponse(
            _body(request, code, str(exc.detail)), exc.status_code, headers=exc.headers
        )

    @app.exception_handler(DataError)
    async def _data_error(request: Request, exc: DataError):
        # SQLSTATE class 22: PostgreSQL cannot represent a value the caller sent, e.g. a
        # NUL character in text or a number outside the column's range.
        logging.getLogger("officeflow").warning("Value rejected by the database: %s", exc.orig)
        record_error_code("validation_error", 422)
        message = "A value cannot be stored: unsupported character or number out of range"
        return JSONResponse(_body(request, "validation_error", message), 422)

    @app.exception_handler(OperationalError)
    async def _operational_error(request: Request, exc: OperationalError):
        # Deadlock victim or serialization failure: PostgreSQL rolled the whole transaction
        # back, so nothing was changed and the same request can simply be sent again.
        if getattr(exc.orig, "sqlstate", None) not in ("40P01", "40001"):
            return await _unhandled(request, exc)
        logging.getLogger("officeflow").warning("Concurrent update rolled back: %s", exc.orig)
        record_error_code("concurrent_update", 409)
        message = "Someone changed the same data at the same time. Nothing was saved; try again."
        return JSONResponse(
            _body(request, "concurrent_update", message), 409, headers={"Retry-After": "1"}
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        # Never leak internals; the correlation id links the response to server logs.
        logging.getLogger("officeflow").exception("Unhandled error", exc_info=exc)
        record_error_code("internal_error", 500)
        return JSONResponse(_body(request, "internal_error", "Internal server error"), 500)
