"""OpenAPI post-processing: document the error body the API really returns.

FastAPI describes every 422 as `HTTPValidationError` ({"detail": [...]}), but the error
handlers answer with the uniform envelope of app.core.errors. Generated clients must see the
envelope, for validation errors and for every other failure.
"""

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any = None
    correlation_id: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody


_METHODS = {"get", "put", "post", "delete", "patch"}
_REF = "#/components/schemas/{model}"


def _error(description: str) -> dict:
    schema = {"$ref": "#/components/schemas/ErrorResponse"}
    return {"description": description, "content": {"application/json": {"schema": schema}}}


def install_openapi(app: FastAPI) -> None:
    build = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        doc = build()
        schemas = doc.setdefault("components", {}).setdefault("schemas", {})
        for name in ("HTTPValidationError", "ValidationError"):
            schemas.pop(name, None)
        own = ErrorResponse.model_json_schema(ref_template=_REF)
        schemas.update(own.pop("$defs"))
        schemas["ErrorResponse"] = own
        for path in doc["paths"].values():
            for method, operation in path.items():
                if method not in _METHODS:
                    continue
                responses = operation["responses"]
                if "422" in responses:
                    responses["422"] = _error("Validation error")
                responses.setdefault("default", _error("Error"))
        app.openapi_schema = doc
        return doc

    app.openapi = openapi  # type: ignore[method-assign]
