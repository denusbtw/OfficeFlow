"""Who is calling. The platform is the only authority: the AI service asks it for
the caller's effective access on every request and never caches a decision."""

import uuid
from dataclasses import dataclass, field

from fastapi import Request

from app.config import get_settings
from app.errors import ApiError, Forbidden, Unauthorized
from app.platform.client import PlatformClient, PlatformError

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass(frozen=True)
class Access:
    user_id: uuid.UUID
    organization_id: uuid.UUID
    timezone: str
    currency: str
    department_id: uuid.UUID | None
    roles: tuple[tuple[str, uuid.UUID | None], ...]
    organization_permissions: frozenset[str]
    department_permissions: dict[uuid.UUID, frozenset[str]] = field(default_factory=dict)
    # None when the platform does not report enabled_modules (backward-compatible fallback).
    enabled_modules: frozenset[str] | None = None

    @classmethod
    def from_platform(cls, body: dict) -> "Access":
        def u(v):
            return uuid.UUID(v) if v else None

        raw_modules = body.get("enabled_modules")
        enabled_modules = frozenset(raw_modules) if isinstance(raw_modules, list) else None
        return cls(
            user_id=uuid.UUID(body["user_id"]),
            organization_id=uuid.UUID(body["organization_id"]),
            timezone=body["timezone"],
            currency=body["currency"],
            department_id=u(body.get("department_id")),
            roles=tuple((r["role"], u(r.get("department_id"))) for r in body["roles"]),
            organization_permissions=frozenset(body["organization_permissions"]),
            department_permissions={
                uuid.UUID(d["department_id"]): frozenset(d["permissions"])
                for d in body["department_permissions"]
            },
            enabled_modules=enabled_modules,
        )

    def has(
        self,
        perm: str,
        department_id: uuid.UUID | None = None,
        *,
        any_department: bool = False,
    ) -> bool:
        """Org-wide grant satisfies any department; dept-scoped grant satisfies only
        matching department_id (or None only when any_department=True)."""
        if perm in self.organization_permissions:
            return True
        if department_id is not None:
            return perm in self.department_permissions.get(department_id, frozenset())
        if any_department:
            return any(perm in ps for ps in self.department_permissions.values())
        return False

    def has_org_wide(self, perm: str) -> bool:
        return perm in self.organization_permissions

    def module_enabled(self, module: str) -> bool:
        return self.enabled_modules is None or module in self.enabled_modules

    @property
    def role_names(self) -> frozenset[str]:
        return frozenset(r for r, _ in self.roles)

    @property
    def departments(self) -> frozenset[uuid.UUID]:
        ids = {d for _, d in self.roles if d is not None}
        if self.department_id:
            ids.add(self.department_id)
        return frozenset(ids)


@dataclass
class Caller:
    access: Access
    platform: PlatformClient
    request_id: str | None


def get_caller(request: Request) -> Caller:
    if request.headers.get("authorization"):
        raise Unauthorized(
            "The AI service acts only for signed-in people; API tokens are not accepted",
            code="tokens_not_accepted",
        )
    token = request.cookies.get(get_settings().session_cookie_name)
    if not token:
        raise Unauthorized("Not signed in")
    org = request.headers.get("x-organization-id")
    if not org:
        raise ApiError("X-Organization-Id header is required", code="organization_required")
    client = PlatformClient(
        session_token=token,
        organization_id=org,
        csrf_token=request.headers.get("x-csrf-token"),
        request_id=getattr(request.state, "correlation_id", None),
    )
    try:
        if request.method in SAFE_METHODS:
            body = client.get("/organizations/current/my-access")
        else:  # the platform verifies the CSRF token for us
            body = client.post("/organizations/current/my-access/verify")
    except PlatformError as exc:
        if exc.status in (400, 401, 403, 404):
            raise ApiError(exc.message, code=exc.code, status=exc.status) from None
        raise ApiError(
            "Platform API unavailable", code="platform_unavailable", status=503
        ) from None
    if body.get("is_token"):
        raise Forbidden("API tokens are not accepted", code="tokens_not_accepted")
    return Caller(access=Access.from_platform(body), platform=client, request_id=client.request_id)


def require(
    caller: Caller,
    perm: str,
    department_id: uuid.UUID | None = None,
    *,
    any_department: bool = False,
) -> None:
    if not caller.access.has(perm, department_id, any_department=any_department):
        raise Forbidden(f"Missing permission {perm}")
