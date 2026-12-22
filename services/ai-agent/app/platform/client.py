"""Server-to-server client for the platform API, acting as the signed-in person.

The AI service holds no credentials of its own: every call forwards the person's
session cookie, CSRF token and organization header, so the platform authorizes
each action exactly as if the person had clicked it. The base URL is fixed by
configuration; tools pass only relative, code-defined paths.
"""

import re
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import get_settings

# Test hook: an httpx transport (e.g. MockTransport or an ASGI transport).
TRANSPORT: httpx.BaseTransport | None = None

_PATH = re.compile(r"^/[A-Za-z0-9/_\-.]+$")


class PlatformError(Exception):
    def __init__(self, status: int, code: str, message: str, details: Any = None):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message, self.details = status, code, message, details


@dataclass
class PlatformClient:
    session_token: str
    organization_id: str
    csrf_token: str | None = None
    request_id: str | None = None
    calls: list[dict] = field(default_factory=list)

    def _client(self) -> httpx.Client:
        s = get_settings()
        return httpx.Client(
            base_url=s.platform_api_url,
            timeout=s.platform_timeout,
            follow_redirects=False,
            transport=TRANSPORT,
            cookies={s.session_cookie_name: self.session_token},
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json: Any = None,
        idempotency_key: str | None = None,
    ) -> Any:
        if not _PATH.match(path) or ".." in path or "//" in path:
            raise ValueError(f"refusing platform path {path!r}")
        headers = {"X-Organization-Id": self.organization_id}
        if self.csrf_token:
            headers["X-CSRF-Token"] = self.csrf_token
        if self.request_id:
            headers["X-Request-ID"] = self.request_id
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        try:
            with self._client() as c:
                r = c.request(method, path, params=params, json=json, headers=headers)
        except httpx.TimeoutException as exc:
            raise PlatformError(504, "platform_timeout", "Platform API timed out") from exc
        except httpx.HTTPError as exc:
            raise PlatformError(
                502, "platform_unreachable", f"Platform API unreachable: {type(exc).__name__}"
            ) from exc
        self.calls.append({"method": method, "path": path, "status": r.status_code})
        if r.status_code >= 400:
            try:
                err = r.json()["error"]
                raise PlatformError(
                    r.status_code,
                    err.get("code") or "error",
                    err.get("message") or "",
                    err.get("details"),
                )
            except (ValueError, KeyError, TypeError):
                raise PlatformError(r.status_code, "error", r.text[:200]) from None
        if r.status_code == 204 or not r.content:
            return None
        return r.json()

    def get(self, path: str, **params) -> Any:
        return self.request(
            "GET", path, params={k: v for k, v in params.items() if v is not None} or None
        )

    def post(self, path: str, json: Any = None, *, idempotency_key: str | None = None) -> Any:
        return self.request("POST", path, json=json, idempotency_key=idempotency_key)

    def patch(self, path: str, json: Any = None, *, idempotency_key: str | None = None) -> Any:
        return self.request("PATCH", path, json=json, idempotency_key=idempotency_key)

    def delete(self, path: str, *, idempotency_key: str | None = None) -> Any:
        return self.request("DELETE", path, idempotency_key=idempotency_key)


def idempotency_key(action_id: uuid.UUID | str, step: str) -> str:
    return f"ai-{action_id}-{step}"
