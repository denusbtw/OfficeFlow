"""Organization API tokens for integrations such as n8n (ADR-0011).

A token belongs to a service account: an identity.users row without a password
plus a SERVICE membership in exactly one organization. Requests authenticate
with `Authorization: Bearer oft_...`; the organization comes from the token,
permissions from the token's scopes (a subset of the creator's org-wide
permissions, minus administrative ones). Only the SHA-256 of the token is stored.
"""

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Header, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, and_, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Mapped, mapped_column

from app.core import audit
from app.core.config import get_settings
from app.core.context import DbSession, Tenant, TenantContext
from app.core.db import Base, created_at_col, uuid_pk
from app.core.errors import Conflict, Forbidden, NotFound, RateLimited, UnprocessableEntity
from app.core.idempotency import run_idempotent
from app.core.models import Membership, User
from app.core.permissions import Perm, all_permissions, extra_forbidden_token_scopes
from app.core.schemas import Strict
from app.core.security import token_digest

TOKEN_PREFIX = "oft_"  # noqa: S105 - format prefix, not a secret
MAX_ACTIVE_TOKENS_PER_ORG = 20

# Never grantable to a token: administration and approval decisions stay with
# people (an automated approver would void segregation of duties).
FORBIDDEN_SCOPES = frozenset(
    {
        Perm.ORGANIZATION_MANAGE,
        Perm.USERS_INVITE,
        Perm.USERS_ASSIGN_ROLES,
        Perm.MODULES_CONFIGURE,
        Perm.WEBHOOKS_MANAGE,
        Perm.API_TOKENS_MANAGE,
        Perm.CALENDARS_MANAGE,
        Perm.TELEGRAM_MANAGE,
        Perm.KNOWLEDGE_MANAGE_ACL,
        Perm.AI_USE_TOOLS,
        Perm.EVENTS_APPROVE,
        Perm.FINANCE_APPROVE,
        Perm.FINANCE_MANAGE_POLICIES,
    }
)
GRANTABLE_SCOPES = sorted(p.value for p in Perm if p not in FORBIDDEN_SCOPES)


def grantable_scopes() -> list[str]:
    forbidden = {p.value for p in FORBIDDEN_SCOPES} | set(extra_forbidden_token_scopes())
    return sorted(all_permissions() - forbidden)


class ApiToken(Base):
    __tablename__ = "api_tokens"
    __table_args__ = (
        Index("ix_api_tokens_org", "organization_id"),
        {"schema": "identity"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    service_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False, unique=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    # After rotation the previous token keeps working until previous_expires_at.
    previous_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    previous_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    display_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()


class ApiTokenUsage(Base):
    """Fixed one-minute windows per token, in PostgreSQL so that every API
    replica enforces the same limit. Old windows are removed by core.cleanup."""

    __tablename__ = "api_token_usage"
    __table_args__ = {"schema": "identity"}

    token_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.api_tokens.id", ondelete="CASCADE"), primary_key=True
    )
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False)


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def looks_like_token(value: str) -> bool:
    return value.startswith(TOKEN_PREFIX)


def lookup(db, raw: str, now: datetime) -> ApiToken | None:
    d = token_digest(raw)
    return db.scalar(
        select(ApiToken).where(
            or_(
                ApiToken.token_hash == d,
                and_(ApiToken.previous_token_hash == d, ApiToken.previous_expires_at > now),
            )
        )
    )


def count_request(db, t: ApiToken, now: datetime) -> None:
    """Count this request; raise 429 over the limit. The caller commits, so the
    count survives even if the request itself fails later."""
    window = now.replace(second=0, microsecond=0)
    used = db.scalar(
        insert(ApiTokenUsage)
        .values(token_id=t.id, window_start=window, count=1)
        .on_conflict_do_update(
            index_elements=["token_id", "window_start"], set_={"count": ApiTokenUsage.count + 1}
        )
        .returning(ApiTokenUsage.count)
    )
    limit = get_settings().api_token_rate_limit_per_minute
    if used > limit:
        db.commit()
        retry = 60 - now.second
        raise RateLimited(
            f"API token rate limit of {limit} requests per minute exceeded",
            retry_after=max(retry, 1),
        )


# ------------------------------------------------------------------ API

router = APIRouter(prefix="/api-tokens", tags=["integrations"])


class TokenCreate(Strict):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(min_length=1, max_length=100)
    expires_in_days: int = Field(90, ge=1, le=365)

    @field_validator("scopes")
    @classmethod
    def _known(cls, v: list[str]) -> list[str]:
        bad = sorted(set(v) - set(grantable_scopes()))
        if bad:
            raise ValueError(f"Scopes not grantable to tokens: {', '.join(bad)}")
        return sorted(set(v))


class TokenOut(BaseModel):
    id: uuid.UUID
    name: str
    display_prefix: str
    scopes: list[str]
    service_user_id: uuid.UUID
    created_by_user_id: uuid.UUID
    expires_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None
    previous_expires_at: datetime | None
    created_at: datetime


class TokenRotate(Strict):
    expires_in_days: int = Field(90, ge=1, le=365)
    # How long the old token keeps working, so the integration can be updated.
    grace_hours: int = Field(24, ge=0, le=168)


class TokenCreated(TokenOut):
    token: str  # shown once


def _out(t: ApiToken, cls=TokenOut, **extra):
    return cls.model_validate({**{k: getattr(t, k) for k in TokenOut.model_fields}, **extra})


def _require_person(ctx: TenantContext) -> None:
    """Tokens never manage tokens: that would let a leaked token persist itself."""
    if ctx.token_scopes is not None:
        raise Forbidden("API tokens cannot manage API tokens", code="person_required")
    ctx.require(Perm.API_TOKENS_MANAGE)


def _audit(db, ctx, action, t: ApiToken, data=None):
    audit.record(
        db,
        action=action,
        entity_type="api_token",
        entity_id=t.id,
        organization_id=ctx.org_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
        data=data,
    )


@router.get("/scopes", response_model=list[str])
def scopes(ctx: Tenant):
    _require_person(ctx)
    return grantable_scopes()


@router.get("", response_model=list[TokenOut])
def list_tokens(ctx: Tenant, db: DbSession):
    _require_person(ctx)
    rows = db.scalars(
        select(ApiToken)
        .where(ApiToken.organization_id == ctx.org_id)
        .order_by(ApiToken.created_at.desc())
    )
    return [_out(t) for t in rows]


@router.post("", response_model=TokenCreated, status_code=201)
def create_token(body: TokenCreate, ctx: Tenant, db: DbSession):
    _require_person(ctx)
    # No privilege escalation: the creator must hold every scope organization-wide.
    missing = [s for s in body.scopes if not ctx.has_org_wide(s)]
    if missing:
        raise UnprocessableEntity(
            "You cannot grant permissions you do not hold",
            code="scope_not_held",
            details={"scopes": missing},
        )
    db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"api_tokens:{ctx.org_id}", 0)))
    )
    now = datetime.now(UTC)
    active = db.scalar(
        select(func.count())
        .select_from(ApiToken)
        .where(
            ApiToken.organization_id == ctx.org_id,
            ApiToken.revoked_at.is_(None),
            ApiToken.expires_at > now,
        )
    )
    if (active or 0) >= MAX_ACTIVE_TOKENS_PER_ORG:
        raise Conflict(
            "API token limit reached",
            code="api_token_limit",
            details={"limit": MAX_ACTIVE_TOKENS_PER_ORG},
        )
    token_id = uuid.uuid4()
    svc = User(
        email=f"svc-{token_id}@service.officeflow.invalid",
        full_name=f"API token: {body.name}",
        password_hash=None,
        status="ACTIVE",
    )
    db.add(svc)
    db.flush()
    db.add(Membership(organization_id=ctx.org_id, user_id=svc.id, kind="SERVICE", status="ACTIVE"))
    raw = new_token()
    t = ApiToken(
        id=token_id,
        organization_id=ctx.org_id,
        service_user_id=svc.id,
        name=body.name,
        token_hash=token_digest(raw),
        display_prefix=raw[:12],
        scopes=body.scopes,
        created_by_user_id=ctx.user_id,
        expires_at=now + timedelta(days=body.expires_in_days),
    )
    db.add(t)
    db.flush()
    _audit(
        db,
        ctx,
        "api_token.created",
        t,
        {"name": t.name, "scopes": t.scopes, "expires_at": t.expires_at.isoformat()},
    )
    db.commit()
    return _out(t, TokenCreated, token=raw)


@router.post("/{token_id}/rotate", response_model=TokenCreated)
def rotate_token(
    token_id: uuid.UUID,
    ctx: Tenant,
    db: DbSession,
    body: TokenRotate | None = None,
    idempotency_key: Annotated[str | None, Header()] = None,
):
    """New secret for the same service account and scopes; the old secret stays
    valid for `grace_hours` (0 = immediately invalid)."""
    _require_person(ctx)
    req_body = body or TokenRotate(expires_in_days=90, grace_hours=24)

    def _do():
        t = db.scalar(
            select(ApiToken)
            .where(ApiToken.organization_id == ctx.org_id, ApiToken.id == token_id)
            .with_for_update()
        )
        if t is None:
            raise NotFound("API token not found")
        now = datetime.now(UTC)
        if t.revoked_at is not None or t.expires_at <= now:
            raise Conflict("Only an active token can be rotated", code="api_token_inactive")
        raw = new_token()
        if req_body.grace_hours:
            t.previous_token_hash = t.token_hash
            t.previous_expires_at = min(now + timedelta(hours=req_body.grace_hours), t.expires_at)
        else:
            t.previous_token_hash = t.previous_expires_at = None
        t.token_hash, t.display_prefix = token_digest(raw), raw[:12]
        t.expires_at = now + timedelta(days=req_body.expires_in_days)
        _audit(
            db,
            ctx,
            "api_token.rotated",
            t,
            {"grace_hours": req_body.grace_hours, "expires_at": t.expires_at.isoformat()},
        )
        return _out(t, TokenCreated, token=raw)

    code, payload, replayed = run_idempotent(
        db,
        ctx,
        f"api_tokens.rotate.{token_id}",
        idempotency_key,
        req_body.model_dump(mode="json"),
        _do,
        status_code=200,
        secret=True,
    )
    headers = {"Idempotent-Replayed": "true"} if replayed else None
    return JSONResponse(payload, status_code=code, headers=headers)


@router.delete("/{token_id}", status_code=204)
def revoke_token(token_id: uuid.UUID, ctx: Tenant, db: DbSession):
    _require_person(ctx)
    t = db.scalar(
        select(ApiToken)
        .where(ApiToken.organization_id == ctx.org_id, ApiToken.id == token_id)
        .with_for_update()
    )
    if t is None:
        raise NotFound("API token not found")
    if t.revoked_at is None:
        t.revoked_at = datetime.now(UTC)
        t.previous_token_hash = t.previous_expires_at = None
        m = db.scalar(
            select(Membership).where(
                Membership.organization_id == ctx.org_id, Membership.user_id == t.service_user_id
            )
        )
        if m is not None:
            m.status = "DEACTIVATED"
        _audit(db, ctx, "api_token.revoked", t)
        db.commit()
    return Response(status_code=204)
