"""Same error envelope as the platform API: {"error": {code, message, details, correlation_id}}."""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError
from starlette.exceptions import HTTPException


class ApiError(Exception):
    status = 400
    code = "bad_request"
    headers: dict[str, str] | None = None

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: Any = None,
        status: int | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.code = code or self.code
        self.details = details
        if status is not None:
            self.status = status


class Unauthorized(ApiError):
    status, code = 401, "unauthenticated"
    headers = {"WWW-Authenticate": 'Bearer realm="officeflow"'}


class Forbidden(ApiError):
    status, code = 403, "permission_denied"


class NotFound(ApiError):
    status, code = 404, "not_found"


class Conflict(ApiError):
    status, code = 409, "conflict"


class Unprocessable(ApiError):
    status, code = 422, "validation_error"


class Upstream(ApiError):
    status, code = 502, "upstream_error"


class ServiceUnavailable(ApiError):
    status, code = 503, "service_unavailable"
    headers = {"Retry-After": "5"}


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


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api(request: Request, exc: ApiError):
        return JSONResponse(
            _body(request, exc.code, exc.message, exc.details),
            status_code=exc.status,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        details = [
            {"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()
        ]
        return JSONResponse(
            _body(request, "validation_error", "Invalid request", details), status_code=422
        )

    @app.exception_handler(HTTPException)
    async def _http(request: Request, exc: HTTPException):
        # Unknown route, wrong method (exc.headers carries Allow), oversized body.
        code = _HTTP_CODES.get(exc.status_code, "http_error")
        return JSONResponse(
            _body(request, code, str(exc.detail)), exc.status_code, headers=exc.headers
        )

    @app.exception_handler(DataError)
    async def _data_error(request: Request, exc: DataError):
        # A value PostgreSQL cannot represent, e.g. a NUL character in text.
        logging.getLogger("officeflow").warning("Value rejected by the database: %s", exc.orig)
        message = "A value cannot be stored: unsupported character or number out of range"
        return JSONResponse(_body(request, "validation_error", message), 422)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        # Never leak internals; the correlation id links the response to server logs.
        logging.getLogger("officeflow").exception("Unhandled error", exc_info=exc)
        return JSONResponse(_body(request, "internal_error", "Internal server error"), 500)
