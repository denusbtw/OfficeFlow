import threading
import time
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core import audit
from app.core.config import get_settings
from app.core.context import CurrentPrincipal, DbSession
from app.core.errors import AppError, Conflict, RateLimited, Unauthenticated
from app.core.models import Membership, Organization, RoleAssignment, User, UserSession
from app.core.schemas import (
    LoginIn,
    LoginOut,
    MembershipSummary,
    MeOut,
    RoleAssignmentOut,
    SignupIn,
    UserOut,
)
from app.core.security import (
    hash_password,
    needs_rehash,
    new_token,
    token_digest,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["auth"])

_RATE_LOCK = threading.Lock()
_RATE_BUCKETS: dict[tuple[str, str], deque[float]] = defaultdict(deque)
_WINDOW_SECONDS = 60.0
_MAX_BUCKETS = 10_000


def reset_auth_rate_limits() -> None:
    with _RATE_LOCK:
        _RATE_BUCKETS.clear()


def _client_ip(request: Request) -> str:
    """Only the X-Forwarded-For entries appended by our own proxies are believable:
    with N trusted hops that is the Nth from the right. Anything further left is
    whatever the caller typed."""
    hops = get_settings().trusted_proxy_hops
    if hops:
        parts = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",")]
        if len(parts) >= hops and parts[-hops]:
            return parts[-hops]
    return request.client.host if request.client else "unknown"


def check_auth_rate_limit(request: Request, bucket: str) -> None:
    limit = get_settings().auth_rate_limit_per_minute
    if limit <= 0:
        return
    ip = _client_ip(request)
    now = time.monotonic()
    cutoff = now - _WINDOW_SECONDS
    with _RATE_LOCK:
        if len(_RATE_BUCKETS) >= _MAX_BUCKETS:
            for key in [k for k, v in _RATE_BUCKETS.items() if not v or v[-1] <= cutoff]:
                del _RATE_BUCKETS[key]
        dq = _RATE_BUCKETS[(bucket, ip)]
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= limit:
            retry = max(1, int(_WINDOW_SECONDS - (now - dq[0])) + 1)
            raise RateLimited("Too many requests; please slow down", retry_after=retry)
        dq.append(now)


class TooManyAttempts(AppError):
    status_code = 429
    code = "too_many_attempts"


@router.post("/signup", status_code=201, response_model=UserOut)
def signup(body: SignupIn, db: DbSession, request: Request):
    check_auth_rate_limit(request, "signup")
    if db.scalar(select(User.id).where(User.email == body.email)) is not None:
        # Account enumeration via signup is accepted for now; see docs/security.
        raise Conflict("Email is already registered", code="email_taken")
    user = User(
        email=body.email, full_name=body.full_name, password_hash=hash_password(body.password)
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Email is already registered", code="email_taken") from None
    audit.record(
        db,
        action="user.signup",
        entity_type="user",
        entity_id=user.id,
        organization_id=None,
        actor_user_id=user.id,
        correlation_id=request.state.correlation_id,
    )
    db.commit()
    return user


def _set_cookies(response: Response, token: str, csrf: str, max_age: int) -> None:
    s = get_settings()
    response.set_cookie(
        s.session_cookie_name,
        token,
        max_age=max_age,
        httponly=True,
        secure=s.cookie_secure,
        samesite="lax",
        path="/",
    )
    # Readable by the SPA so it can echo it in X-CSRF-Token.
    response.set_cookie(
        s.csrf_cookie_name,
        csrf,
        max_age=max_age,
        httponly=False,
        secure=s.cookie_secure,
        samesite="lax",
        path="/",
    )


@router.post("/login", response_model=LoginOut)
def login(body: LoginIn, db: DbSession, request: Request, response: Response):
    check_auth_rate_limit(request, "login")
    s = get_settings()
    now = datetime.now(UTC)
    user = db.scalar(select(User).where(User.email == body.email).with_for_update())
    if user is not None and user.locked_until is not None and user.locked_until > now:
        raise TooManyAttempts("Too many failed attempts; try again later")
    ok = verify_password(user.password_hash if user else None, body.password)
    if not ok or user is None or user.status != "ACTIVE":
        if user is not None:
            user.failed_login_count += 1
            if user.failed_login_count >= s.login_max_failures:
                user.locked_until = now + timedelta(minutes=s.login_lockout_minutes)
                user.failed_login_count = 0
            db.commit()
        raise Unauthenticated("Invalid email or password", code="invalid_credentials")

    user.failed_login_count = 0
    user.locked_until = None
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
    return start_session(db, user, request, response, method="password")


def start_session(db, user: User, request: Request, response: Response, *, method: str) -> LoginOut:
    """Create a cookie session (+ CSRF token), commit, set cookies."""
    s = get_settings()
    now = datetime.now(UTC)
    token, csrf = new_token(), new_token()
    ttl = timedelta(hours=s.session_absolute_timeout_hours)
    sess = UserSession(
        user_id=user.id,
        token_hash=token_digest(token),
        csrf_hash=token_digest(csrf),
        last_seen_at=now,
        expires_at=now + ttl,
        user_agent=(request.headers.get("user-agent") or "")[:300],
    )
    db.add(sess)
    audit.record(
        db,
        action="user.login",
        entity_type="user",
        entity_id=user.id,
        organization_id=None,
        actor_user_id=user.id,
        correlation_id=request.state.correlation_id,
        data={"method": method},
    )
    db.commit()
    _set_cookies(response, token, csrf, int(ttl.total_seconds()))
    return LoginOut(user=UserOut.model_validate(user), csrf_token=csrf, expires_at=sess.expires_at)


def _clear(response: Response) -> None:
    s = get_settings()
    response.delete_cookie(s.session_cookie_name, path="/")
    response.delete_cookie(s.csrf_cookie_name, path="/")


@router.post("/logout", status_code=204)
def logout(principal: CurrentPrincipal, db: DbSession, response: Response):
    principal.session.revoked_at = datetime.now(UTC)
    db.commit()
    _clear(response)


@router.post("/logout-all", status_code=204)
def logout_all(principal: CurrentPrincipal, db: DbSession, response: Response):
    db.execute(
        update(UserSession)
        .where(UserSession.user_id == principal.user.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    db.commit()
    _clear(response)


class PreferencesIn(BaseModel):
    model_config = {"extra": "forbid"}
    email_notifications: bool


class PreferencesOut(BaseModel):
    email_notifications: bool


@router.get("/me/preferences", response_model=PreferencesOut)
def get_preferences(principal: CurrentPrincipal):
    return PreferencesOut(email_notifications=principal.user.email_notifications)


@router.patch("/me/preferences", response_model=PreferencesOut)
def set_preferences(body: PreferencesIn, principal: CurrentPrincipal, db: DbSession):
    principal.user.email_notifications = body.email_notifications
    db.commit()
    return PreferencesOut(email_notifications=principal.user.email_notifications)


@router.get("/me", response_model=MeOut)
def me(principal: CurrentPrincipal, db: DbSession):
    rows = db.execute(
        select(Membership, Organization)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(Membership.user_id == principal.user.id, Membership.status == "ACTIVE")
        .order_by(Organization.name)
    ).all()
    out = []
    for m, o in rows:
        roles = [
            RoleAssignmentOut(role=r.role, department_id=r.department_id)
            for r in db.scalars(select(RoleAssignment).where(RoleAssignment.membership_id == m.id))
        ]
        out.append(
            MembershipSummary(
                organization_id=o.id,
                organization_name=o.name,
                organization_slug=o.slug,
                membership_id=m.id,
                roles=roles,
            )
        )
    return MeOut(user=UserOut.model_validate(principal.user), memberships=out)
