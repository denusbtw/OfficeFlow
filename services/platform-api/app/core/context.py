"""Request authentication and tenant context.

Tenant selection: the client sends X-Organization-Id. The value is never trusted
as such; it only selects among the caller's ACTIVE memberships. A non-member gets
the same 404 as a non-existent organization, so organization ids cannot be probed.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated

if TYPE_CHECKING:
    from app.core.api_tokens import ApiToken

from fastapi import Depends, Header, Request, Security
from fastapi.security import APIKeyCookie, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import Forbidden, NotFound, Unauthenticated
from app.core.models import Membership, Organization, RoleAssignment, User, UserSession
from app.core.permissions import Perm, Role, perm_name, role_permissions
from app.core.security import digest_equals, token_digest
from app.core.tenancy import enter_tenant

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

# Documentation only (OpenAPI security schemes and the Authorize button): get_principal and
# get_caller read and verify the credentials themselves.
_session_cookie = APIKeyCookie(
    name="of_session",
    scheme_name="session",
    description="Session cookie; unsafe methods also need X-CSRF-Token",
    auto_error=False,
)
_api_token = HTTPBearer(
    scheme_name="api_token", description="Organization API token", auto_error=False
)

DbSession = Annotated[Session, Depends(get_db)]


@dataclass
class Principal:
    user: User
    session: UserSession | None
    # Set for API-token callers (ADR-0011); then session is None.
    token: "ApiToken | None" = None
    # A Mini App session may use only the organization selected in Telegram, if there is one.
    selected_org_id: uuid.UUID | None = None


@dataclass
class TenantContext:
    user: User
    organization: Organization
    membership: Membership
    # (role, department_id or None for organization-wide)
    assignments: list[tuple[Role, uuid.UUID | None]] = field(default_factory=list)
    correlation_id: str | None = None
    # API-token callers: permissions are exactly these scopes, organization-wide;
    # role assignments are ignored. None for people.
    token_scopes: frozenset[str] | None = None

    @property
    def org_id(self) -> uuid.UUID:
        return self.organization.id

    @property
    def user_id(self) -> uuid.UUID:
        return self.user.id

    def has(self, perm: Perm | str, department_id: uuid.UUID | None = None) -> bool:
        """True if an org-wide assignment grants `perm`, or a department-scoped one
        grants it for exactly `department_id`."""
        p = perm_name(perm)
        if self.token_scopes is not None:
            return p in self.token_scopes
        for role, scope in self.assignments:
            if p in role_permissions(role) and (scope is None or scope == department_id):
                return True
        return False

    def has_org_wide(self, perm: Perm | str) -> bool:
        p = perm_name(perm)
        if self.token_scopes is not None:
            return p in self.token_scopes
        return any(p in role_permissions(r) and s is None for r, s in self.assignments)

    def scoped_departments(self, perm: Perm | str) -> set[uuid.UUID]:
        p = perm_name(perm)
        if self.token_scopes is not None:
            return set()
        return {s for r, s in self.assignments if s is not None and p in role_permissions(r)}

    def has_any_scope(self, perm: Perm | str) -> bool:
        p = perm_name(perm)
        if self.token_scopes is not None:
            return p in self.token_scopes
        return any(p in role_permissions(r) for r, _ in self.assignments)

    def require(self, perm: Perm | str, department_id: uuid.UUID | None = None) -> None:
        if not self.has(perm, department_id):
            p = perm_name(perm)
            raise Forbidden(
                f"Missing permission: {p}",
                code="permission_denied",
                details={"permission": p},
            )


def _now() -> datetime:
    return datetime.now(UTC)


def get_principal(
    request: Request,
    db: DbSession,
    _cookie: Annotated[str | None, Security(_session_cookie)] = None,
) -> Principal:
    settings = get_settings()
    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        raise Unauthenticated("Authentication required")
    row = db.execute(
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(UserSession.token_hash == token_digest(token))
    ).first()
    now = _now()
    if row is None:
        raise Unauthenticated("Session expired or revoked")
    sess, user = row
    if sess.revoked_at is not None or sess.expires_at <= now:
        raise Unauthenticated("Session expired or revoked")
    idle = timedelta(minutes=settings.session_idle_timeout_minutes)
    if sess.last_seen_at + idle <= now:
        raise Unauthenticated("Session expired or revoked")
    if user.status != "ACTIVE":
        raise Unauthenticated("Account is not active")

    if request.method not in SAFE_METHODS:
        csrf = request.headers.get("x-csrf-token", "")
        if not csrf or not digest_equals(csrf, sess.csrf_hash):
            raise Forbidden("CSRF token missing or invalid", code="csrf_failed")

    # Throttle last_seen writes to one per minute.
    if now - sess.last_seen_at > timedelta(minutes=1):
        sess.last_seen_at = now
        db.commit()
    from app.core import telegram_profile_grants as profiles

    selected = profiles.check_session(db, user, sess)
    return Principal(
        user=user, session=sess, selected_org_id=selected.org_id if selected is not None else None
    )


# Session-only: identity endpoints (logout, me, create organization, accept
# invitation, platform) are for people. A bearer token there gets 401.
CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def get_caller(
    request: Request,
    db: DbSession,
    _cookie: Annotated[str | None, Security(_session_cookie)] = None,
    _bearer: Annotated[HTTPAuthorizationCredentials | None, Security(_api_token)] = None,
) -> Principal:
    """Tenant endpoints: a person's session, or an organization API token."""
    auth = request.headers.get("authorization")
    if not auth:
        return get_principal(request, db)
    from app.core import api_tokens

    scheme, _, raw = auth.partition(" ")
    raw = raw.strip()
    if scheme.lower() != "bearer" or not api_tokens.looks_like_token(raw):
        raise Unauthenticated("Unsupported Authorization header")
    now = _now()
    t = api_tokens.lookup(db, raw, now)
    if t is None or t.revoked_at is not None or t.expires_at <= now:
        raise Unauthenticated("API token is invalid, expired or revoked")
    user = db.get(User, t.service_user_id)
    if user is None or user.status != "ACTIVE":
        raise Unauthenticated("API token is invalid, expired or revoked")
    api_tokens.count_request(db, t, now)
    if t.last_used_at is None or now - t.last_used_at > timedelta(minutes=1):
        t.last_used_at = now
    db.commit()
    # No CSRF check: a bearer token is not an ambient browser credential.
    return Principal(user=user, session=None, token=t)


def requested_org_id(principal: Principal, header: str | None) -> uuid.UUID:
    """The organization the X-Organization-Id header selects, if this caller may select it."""
    if not header:
        raise AppHeaderMissing()
    try:
        org_id = uuid.UUID(header)
    except ValueError:
        raise NotFound("Organization not found") from None
    if principal.selected_org_id not in (None, org_id):
        raise NotFound("Organization not found")
    return org_id


def get_tenant(
    request: Request,
    db: DbSession,
    principal: Annotated[Principal, Depends(get_caller)],
    x_organization_id: Annotated[str | None, Header()] = None,
) -> TenantContext:
    token = principal.token
    if token is not None:
        # The token fixes the organization; a conflicting header is a client bug.
        org_id = token.organization_id
        if x_organization_id and x_organization_id != str(org_id):
            raise NotFound("Organization not found")
    else:
        org_id = requested_org_id(principal, x_organization_id)
    return resolve_tenant_context(
        db,
        principal.user,
        org_id,
        correlation_id=getattr(request.state, "correlation_id", None),
        token_scopes=frozenset(str(s) for s in token.scopes) if token is not None else None,
    )


def resolve_tenant_context(
    db: Session,
    user: User,
    org_id: uuid.UUID,
    *,
    correlation_id: str | None = None,
    token_scopes: frozenset[str] | None = None,
    allow_suspended: bool = False,
) -> TenantContext:
    """Resolve a tenant for an already authenticated principal; never authenticates a caller."""
    if user.status != "ACTIVE":
        raise Unauthenticated("Account is not active")
    row = db.execute(
        select(Membership, Organization)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(
            Membership.organization_id == org_id,
            Membership.user_id == user.id,
            Membership.status == "ACTIVE",
        )
    ).first()
    if row is None:
        raise NotFound("Organization not found")
    membership, org = row
    if org.status != "ACTIVE" and not (allow_suspended and org.status == "SUSPENDED"):
        raise Forbidden("Organization is not active", code="organization_inactive")
    # From here on PostgreSQL itself refuses other organizations' rows (DB-06).
    enter_tenant(db, org.id)
    if token_scopes is not None:
        return TenantContext(
            user=user,
            organization=org,
            membership=membership,
            assignments=[],
            correlation_id=correlation_id,
            token_scopes=token_scopes,
        )
    assignments = [
        (Role(r), d)
        for r, d in db.execute(
            select(RoleAssignment.role, RoleAssignment.department_id).where(
                RoleAssignment.organization_id == org.id,
                RoleAssignment.membership_id == membership.id,
            )
        )
    ]
    return TenantContext(
        user=user,
        organization=org,
        membership=membership,
        assignments=assignments,
        correlation_id=correlation_id,
    )


class AppHeaderMissing(Forbidden):
    status_code = 400
    code = "organization_header_required"

    def __init__(self):
        super().__init__("X-Organization-Id header is required")


Tenant = Annotated[TenantContext, Depends(get_tenant)]
