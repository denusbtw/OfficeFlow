"""What every private Telegram channel shares: a signed body and the access it claims.

The platform signs the exact bytes with the channel's own key, over a domain that names the
channel and the operation, so a request cannot be moved to another channel or operation.
"""

import hashlib
import hmac
import re
import uuid
from typing import Literal

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from app.errors import NotFound, Unauthorized, Unprocessable

MAX_BYTES = 32_768


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class RoleClaim(Strict):
    role: str = Field(min_length=1, max_length=100)
    department_id: uuid.UUID | None


class DepartmentClaim(Strict):
    department_id: uuid.UUID
    permissions: list[str] = Field(max_length=256)


class AccessClaim(Strict):
    user_id: uuid.UUID
    organization_id: uuid.UUID
    membership_kind: Literal["MEMBER"]
    timezone: str = Field(min_length=1, max_length=100)
    currency: str = Field(min_length=3, max_length=3)
    department_id: uuid.UUID | None
    roles: list[RoleClaim] = Field(max_length=100)
    organization_permissions: list[str] = Field(max_length=256)
    department_permissions: list[DepartmentClaim] = Field(max_length=100)
    enabled_modules: list[str] = Field(max_length=100)
    is_token: Literal[False]


async def signed_body(
    request: Request, *, secret: str | None, domain: bytes, operation: str, header: str
) -> bytes:
    """The request's body, once its signature is proven. Never a browser or token request."""
    if secret is None or len(secret.encode()) < 32:
        raise NotFound("Channel unavailable")
    if request.headers.get("cookie") or request.headers.get("authorization"):
        raise Unauthorized("Invalid channel request")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BYTES:
            raise Unprocessable("Invalid channel request")
        raw.extend(chunk)
    supplied = request.headers.get(header, "")
    expected = hmac.new(
        secret.encode(), domain + operation.encode() + b"\n" + raw, hashlib.sha256
    ).hexdigest()
    if not re.fullmatch(r"[0-9a-f]{64}", supplied) or not hmac.compare_digest(expected, supplied):
        raise Unauthorized("Invalid channel request")
    return bytes(raw)
