import threading
import time
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from app.core import audit, mailer, telegram
from app.core.config import get_settings
from app.core.context import CurrentPrincipal, DbSession
from app.core.errors import (
    AppError,
    Conflict,
    RateLimited,
    Unauthenticated,
    UnprocessableEntity,
)
from app.core.models import (
    Membership,
    Organization,
    PasswordResetToken,
    RoleAssignment,
    User,
    UserSession,
)
from app.core.permissions import Role
from app.core.schemas import (
    LoginIn,
    LoginOut,
    MembershipSummary,
    MeOut,
    PasswordChangeIn,
    PasswordResetConfirmIn,
    PasswordResetIn,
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


def _count_failure(user: User, now: datetime) -> None:
    s = get_settings()
    user.failed_login_count += 1
    if user.failed_login_count >= s.login_max_failures:
        user.locked_until = now + timedelta(minutes=s.login_lockout_minutes)
        user.failed_login_count = 0


@router.post("/login", response_model=LoginOut)
def login(body: LoginIn, db: DbSession, request: Request, response: Response):
    check_auth_rate_limit(request, "login")
    now = datetime.now(UTC)
    user = db.scalar(select(User).where(User.email == body.email).with_for_update())
    if user is not None and user.locked_until is not None and user.locked_until > now:
        raise TooManyAttempts("Too many failed attempts; try again later")
    ok = verify_password(user.password_hash if user else None, body.password)
    if not ok or user is None or user.status != "ACTIVE":
        if user is not None:
            _count_failure(user, now)
            db.commit()
        raise Unauthenticated("Invalid email or password", code="invalid_credentials")

    user.failed_login_count = 0
    user.locked_until = None
    if user.password_hash is not None and needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
    return start_session(db, user, request, response, method="password")


def start_session(
    db, user: User, request: Request, response: Response, *, method: str, telegram_actor=None
) -> LoginOut:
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
    from app.core import telegram_profile_grants as profiles

    if profiles.enabled():
        if method == "telegram_mini_app" and (
            telegram_actor is None or telegram_actor.user_id != user.id
        ):
            raise Unauthenticated("Inactive Telegram profile", code="telegram_profile_changed")
        db.flush()
        db.add(
            profiles.SessionOrigin(
                session_id=sess.id,
                method=method,
                account_id=telegram_actor.account_id if telegram_actor else None,
                epoch=telegram_actor.epoch if telegram_actor else None,
            )
        )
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
    if principal.session is not None:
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


def _set_password(
    db, user: User, password: str, *, action: str, request: Request, keep: UserSession | None = None
) -> None:
    """Store the new password and end every session but `keep`: whoever knew the
    old password must not stay signed in. The owner is told by e-mail."""
    now = datetime.now(UTC)
    user.password_hash = hash_password(password)
    user.failed_login_count = 0
    user.locked_until = None
    db.execute(delete(PasswordResetToken).where(PasswordResetToken.user_id == user.id))
    others = update(UserSession).where(
        UserSession.user_id == user.id, UserSession.revoked_at.is_(None)
    )
    if keep is not None:
        others = others.where(UserSession.id != keep.id)
    db.execute(others.values(revoked_at=now))
    audit.record(
        db,
        action=action,
        entity_type="user",
        entity_id=user.id,
        organization_id=None,
        actor_user_id=user.id,
        correlation_id=request.state.correlation_id,
    )
    mailer.queue_password_changed(db, user)


@router.post("/me/password", status_code=204)
def change_password(
    body: PasswordChangeIn, principal: CurrentPrincipal, db: DbSession, request: Request
):
    """Ends all other sessions; this one stays signed in."""
    check_auth_rate_limit(request, "password")
    now = datetime.now(UTC)
    user = db.scalar(
        select(User)
        .where(User.id == principal.user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if user is None:
        raise Unauthenticated("User not found")
    if user.password_hash is None:
        raise Conflict(
            "This account signs in through an identity provider", code="password_not_set"
        )
    if user.locked_until is not None and user.locked_until > now:
        raise TooManyAttempts("Too many failed attempts; try again later")
    if not verify_password(user.password_hash, body.current_password):
        # A stolen session must not become a way to guess the password. Not a 401:
        # the session itself is fine.
        _count_failure(user, now)
        db.commit()
        raise UnprocessableEntity("The current password is wrong", code="wrong_password")
    if body.new_password == body.current_password:
        raise UnprocessableEntity("Choose a different password", code="password_unchanged")
    _set_password(
        db,
        user,
        body.new_password,
        action="user.password_changed",
        request=request,
        keep=principal.session,
    )
    db.commit()


_RESET_INTERVAL = timedelta(minutes=1)


class PasswordResetOut(BaseModel):
    status: str = "accepted"


@router.post("/password-reset", status_code=202, response_model=PasswordResetOut)
def request_password_reset(body: PasswordResetIn, db: DbSession, request: Request):
    """Always the same answer, so it does not reveal who has an account. Nothing is
    sent for unknown, disabled or single-sign-on accounts."""
    check_auth_rate_limit(request, "password-reset")
    now = datetime.now(UTC)
    user = db.scalar(select(User).where(User.email == body.email).with_for_update())
    if (
        user is None
        or user.status != "ACTIVE"
        or user.password_hash is None
        or not mailer.enabled()
    ):
        return PasswordResetOut()
    current = db.get(PasswordResetToken, user.id)
    if current is not None and current.created_at > now - _RESET_INTERVAL:
        return PasswordResetOut()  # do not let a stranger flood somebody's mailbox
    token = new_token()
    expires = now + timedelta(minutes=get_settings().password_reset_ttl_minutes)
    if current is None:
        current = PasswordResetToken(user_id=user.id)
        db.add(current)
    current.token_hash, current.created_at, current.expires_at = token_digest(token), now, expires
    audit.record(
        db,
        action="user.password_reset_requested",
        entity_type="user",
        entity_id=user.id,
        organization_id=None,
        actor_user_id=None,
        correlation_id=request.state.correlation_id,
    )
    mailer.queue_password_reset(db, user, token=token, expires_at=expires)
    db.commit()
    return PasswordResetOut()


@router.post("/password-reset/confirm", status_code=204)
def confirm_password_reset(body: PasswordResetConfirmIn, db: DbSession, request: Request):
    check_auth_rate_limit(request, "password-reset-confirm")
    # Lock the user first, like every other path here, then read the token again.
    digest = token_digest(body.token)
    uid = db.scalar(
        select(PasswordResetToken.user_id).where(PasswordResetToken.token_hash == digest)
    )
    user = db.get(User, uid, with_for_update=True) if uid is not None else None
    row = db.scalar(select(PasswordResetToken).where(PasswordResetToken.token_hash == digest))
    if (
        user is None
        or row is None
        or row.expires_at <= datetime.now(UTC)
        or user.status != "ACTIVE"
        or user.password_hash is None
    ):
        raise UnprocessableEntity(
            "The link is invalid, already used or expired", code="reset_token_invalid"
        )
    _set_password(db, user, body.new_password, action="user.password_reset", request=request)
    # Telegram is a sign-in method too: whoever linked it with a stolen session must lose it.
    telegram.unlink(db, user.id, user.id, request.state.correlation_id)
    db.commit()


class PreferencesIn(BaseModel):
    """Only the fields sent are changed. A null locale follows the organization."""

    model_config = {"extra": "forbid"}
    email_notifications: bool = True
    locale: str | None = Field(None, pattern="^(en|uk)$")


class PreferencesOut(BaseModel):
    model_config = {"from_attributes": True}
    email_notifications: bool
    locale: str | None


@router.get("/me/preferences", response_model=PreferencesOut)
def get_preferences(principal: CurrentPrincipal):
    return principal.user


@router.patch("/me/preferences", response_model=PreferencesOut)
def set_preferences(body: PreferencesIn, principal: CurrentPrincipal, db: DbSession):
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(principal.user, k, v)
    db.commit()
    return principal.user


@router.get("/me", response_model=MeOut)
def me(principal: CurrentPrincipal, db: DbSession):
    stmt = (
        select(Membership, Organization)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(Membership.user_id == principal.user.id, Membership.status == "ACTIVE")
        .order_by(Organization.name)
    )
    if principal.selected_org_id is not None:
        stmt = stmt.where(Organization.id == principal.selected_org_id)
    rows = db.execute(stmt).all()
    out = []
    for m, o in rows:
        roles = [
            RoleAssignmentOut(role=Role(r.role), department_id=r.department_id)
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
    return MeOut(
        is_platform_operator=principal.user.is_platform_operator,
        user=UserOut.model_validate(principal.user),
        memberships=out,
    )
