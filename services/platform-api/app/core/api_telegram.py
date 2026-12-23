"""Telegram endpoints (ADR-0015): personal linking, Mini App sign-in, bot
webhook, organization group destinations."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Body, Header, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.core import audit, telegram
from app.core.api_auth import start_session
from app.core.config import get_settings
from app.core.context import CurrentPrincipal, DbSession, Tenant
from app.core.errors import AppError, Conflict, Forbidden, NotFound, Unauthenticated
from app.core.models import User
from app.core.paging import Paging, paginate
from app.core.permissions import Perm
from app.core.schemas import LoginOut, Page, Strict

router = APIRouter(tags=["telegram"])


class TelegramDisabled(AppError):
    status_code = 404
    code = "telegram_disabled"


def _require_enabled() -> None:
    if not telegram.enabled():
        raise TelegramDisabled("Telegram integration is not configured")


# ------------------------------------------------------------------ personal


class LinkedOut(BaseModel):
    active_profile: bool = True
    telegram_user_id: int
    username: str | None
    first_name: str | None
    notifications_enabled: bool
    blocked: bool
    linked_at: datetime


class PendingOut(BaseModel):
    username: str | None
    first_name: str | None
    claimed_at: datetime


class TelegramStatusOut(BaseModel):
    profile_switch_available: bool = False
    enabled: bool
    bot_username: str | None
    linked: LinkedOut | None
    pending: PendingOut | None


class LinkCodeOut(BaseModel):
    deep_link: str
    expires_at: datetime


class TelegramPrefsIn(Strict):
    notifications_enabled: bool


def _status(db, user_id) -> TelegramStatusOut:
    acc = db.scalar(
        select(telegram.TelegramAccount).where(telegram.TelegramAccount.user_id == user_id)
    )
    from app.core import telegram_profile_grants as profiles

    inactive = (
        db.execute(
            select(profiles.ProfileGrant, profiles.Scope)
            .join(profiles.Scope, profiles.Scope.account_id == profiles.ProfileGrant.account_id)
            .where(profiles.ProfileGrant.user_id == user_id)
        ).first()
        if acc is None
        else None
    )
    claim = telegram.pending_claim(db, user_id)
    return TelegramStatusOut(
        profile_switch_available=profiles.switching_enabled(),
        enabled=telegram.enabled(),
        bot_username=get_settings().telegram_bot_username,
        linked=LinkedOut(
            telegram_user_id=acc.telegram_user_id,
            username=acc.username,
            first_name=acc.first_name,
            notifications_enabled=acc.notifications_enabled,
            blocked=acc.blocked_at is not None,
            linked_at=acc.linked_at,
        )
        if acc
        else LinkedOut(
            active_profile=False,
            telegram_user_id=inactive[1].telegram_user_id,
            username=None,
            first_name=None,
            notifications_enabled=inactive[0].notifications_enabled,
            blocked=inactive[1].blocked_at is not None,
            linked_at=inactive[0].linked_at,
        )
        if inactive
        else None,
        pending=PendingOut(
            username=claim.claimed_username,
            first_name=claim.claimed_first_name,
            claimed_at=claim.claimed_at,
        )
        if claim and claim.claimed_at is not None
        else None,
    )


@router.get("/me/telegram", response_model=TelegramStatusOut)
def my_telegram(principal: CurrentPrincipal, db: DbSession):
    return _status(db, principal.user.id)


@router.post("/me/telegram/link-code", response_model=LinkCodeOut, status_code=201)
def create_link_code(principal: CurrentPrincipal, db: DbSession):
    """The code is only ever shown inside the deep link; a new code replaces the
    previous one (and discards a claim nobody confirmed)."""
    _require_enabled()
    if db.scalar(
        select(telegram.TelegramAccount.id).where(
            telegram.TelegramAccount.user_id == principal.user.id
        )
    ):
        raise Conflict("Unlink the current Telegram account first", code="telegram_linked")
    code, expires = telegram.new_link_code(db, principal.user.id, "USER")
    from app.core import telegram_profile_grants as profiles

    if profiles.switching_enabled():
        profiles.issue(db, principal, token=code)
    db.commit()
    bot = get_settings().telegram_bot_username
    return LinkCodeOut(deep_link=f"https://t.me/{bot}?start={code}", expires_at=expires)


@router.post("/me/telegram/confirm", response_model=TelegramStatusOut)
def confirm_link(principal: CurrentPrincipal, db: DbSession, request: Request):
    _require_enabled()
    from app.core import telegram_profile_grants as profiles

    claim = telegram.pending_claim(db, principal.user.id)
    proof = db.get(profiles.Proof, claim.code_hash, with_for_update=True) if claim else None
    if proof or profiles.switching_enabled():
        session = profiles._password_session(db, principal)
        if (
            not profiles.switching_enabled()
            or not proof
            or not claim
            or proof.used
            or proof.expires_at <= datetime.now(UTC)
            or proof.web_session_id != session.id
            or proof.user_id != principal.user.id
        ):
            raise Forbidden(
                "Sign in again and create a new link", code="profile_web_confirmation_required"
            )
        if proof.claimed_account_id:
            profiles.confirm_proof(db, principal, proof)
            claim.used_at = datetime.now(UTC)
            db.commit()
            return _status(db, principal.user.id)
        proof.used = True
    telegram.confirm_link(db, principal.user, request.state.correlation_id)
    db.commit()
    return _status(db, principal.user.id)


@router.patch("/me/telegram", response_model=TelegramStatusOut)
def update_prefs(body: TelegramPrefsIn, principal: CurrentPrincipal, db: DbSession):
    acc = db.scalar(
        select(telegram.TelegramAccount).where(
            telegram.TelegramAccount.user_id == principal.user.id
        )
    )
    from app.core import telegram_profile_grants as profiles

    if acc is None:
        inactive = db.scalar(
            select(profiles.ProfileGrant)
            .where(profiles.ProfileGrant.user_id == principal.user.id)
            .with_for_update()
        )
        if not inactive:
            raise NotFound("No linked Telegram account")
        inactive.notifications_enabled = body.notifications_enabled
    else:
        acc.notifications_enabled = body.notifications_enabled
    db.commit()
    return _status(db, principal.user.id)


@router.delete("/me/telegram", status_code=204)
def unlink(principal: CurrentPrincipal, db: DbSession, request: Request):
    if not telegram.unlink(db, principal.user.id, principal.user.id, request.state.correlation_id):
        raise NotFound("No linked Telegram account")
    db.commit()
    return Response(status_code=204)


# ------------------------------------------------------------------ Mini App sign-in


class MiniAppAuthIn(Strict):
    init_data: str = Field(min_length=1, max_length=8192)


@router.post("/auth/telegram/mini-app", response_model=LoginOut)
def mini_app_auth(body: MiniAppAuthIn, db: DbSession, request: Request, response: Response):
    """Exchanges signed Mini App initData (verified server-side, used once) for a
    normal cookie session of the linked user. Tenant membership is then checked
    on every request as for any session."""
    _require_enabled()
    try:
        data = telegram.validate_init_data(body.init_data)
    except telegram.InitDataError as e:
        raise Unauthenticated(
            f"Invalid Telegram init data: {e}", code="invalid_init_data"
        ) from None
    if not telegram.consume_init_data(db, data):
        raise Unauthenticated("Telegram init data was already used", code="init_data_replayed")
    from app.core import telegram_profile_grants as profiles

    acc = profiles.lookup(db, data["telegram_user_id"])
    auth_actor = None
    if profiles.enabled() and acc is not None:
        auth_actor = profiles.actor(db, acc.telegram_user_id)
        scope = db.get(profiles.Scope, acc.id)
        # Missing lineage or initData predating the switch cannot authenticate the active user.
        if scope is None or (
            scope.switched_at is not None
            and int(data["auth_date"].timestamp()) <= int(scope.switched_at.timestamp())
        ):
            db.commit()
            raise Unauthenticated("Reopen the Mini App", code="telegram_profile_changed")
    user = db.get(User, acc.user_id) if acc else None
    if user is None or user.status != "ACTIVE":
        db.commit()  # keep the replay record
        raise Unauthenticated(
            "This Telegram account is not linked to an active OfficeFlow account",
            code="telegram_not_linked",
        )
    return start_session(
        db, user, request, response, method="telegram_mini_app", telegram_actor=auth_actor
    )


# ------------------------------------------------------------------ bot webhook


@router.post("/telegram/webhook", include_in_schema=False)
def webhook(
    update: Annotated[dict, Body()],
    db: DbSession,
    secret: Annotated[str | None, Header(alias="X-Telegram-Bot-Api-Secret-Token")] = None,
):
    _require_enabled()
    if not telegram.verify_webhook_secret(secret):
        raise Unauthenticated("Bad webhook secret", code="bad_webhook_secret")
    outcome = telegram.handle_update(db, update)
    db.commit()
    if "callback_query" in update:
        telegram.log.info("telegram callback outcome=%s", outcome)
    telegram.acknowledge_callback(update.get("callback_query"), outcome)
    return {"ok": True, "outcome": outcome}


# ------------------------------------------------------------------ group destinations


class DestinationOut(BaseModel):
    model_config = {"from_attributes": True}
    id: uuid.UUID
    chat_id: int
    title: str
    chat_type: str
    event_types: list[str]
    status: str
    created_at: datetime
    revoked_at: datetime | None


class DestinationUpdate(Strict):
    event_types: list[str] = Field(max_length=50)

    @field_validator("event_types")
    @classmethod
    def _known(cls, v: list[str]) -> list[str]:
        unknown = set(v) - set(telegram.group_event_types())
        if unknown:
            raise ValueError(f"not group-safe event types: {sorted(unknown)}")
        return sorted(set(v))


class GroupCodeOut(BaseModel):
    command: str
    expires_at: datetime


class GroupMessageOut(BaseModel):
    model_config = {"from_attributes": True}
    id: uuid.UUID
    destination_id: uuid.UUID | None
    text: str
    status: str
    attempts: int
    last_error: str | None
    created_at: datetime
    sent_at: datetime | None


def _dest(db, ctx, dest_id, *, lock=False) -> telegram.TelegramDestination:
    stmt = select(telegram.TelegramDestination).where(
        telegram.TelegramDestination.organization_id == ctx.org_id,
        telegram.TelegramDestination.id == dest_id,
    )
    d = db.scalar(stmt.with_for_update() if lock else stmt)
    if d is None:
        raise NotFound("Telegram destination not found")
    return d


@router.get("/telegram/group-event-types", response_model=list[str])
def group_event_types(ctx: Tenant):
    ctx.require(Perm.TELEGRAM_MANAGE)
    return telegram.group_event_types()


@router.get("/telegram/destinations", response_model=list[DestinationOut])
def list_destinations(ctx: Tenant, db: DbSession):
    ctx.require(Perm.TELEGRAM_MANAGE)
    return db.scalars(
        select(telegram.TelegramDestination)
        .where(telegram.TelegramDestination.organization_id == ctx.org_id)
        .order_by(telegram.TelegramDestination.created_at)
    ).all()


@router.post("/telegram/destinations/link-code", response_model=GroupCodeOut, status_code=201)
def group_link_code(ctx: Tenant, db: DbSession):
    ctx.require(Perm.TELEGRAM_MANAGE)
    _require_enabled()
    code, expires = telegram.new_link_code(db, ctx.user_id, "GROUP", ctx.org_id)
    audit.record(
        db,
        action="telegram.group_code_created",
        entity_type="organization",
        entity_id=ctx.org_id,
        organization_id=ctx.org_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
    )
    db.commit()
    bot = get_settings().telegram_bot_username
    return GroupCodeOut(command=f"/connect@{bot} {code}", expires_at=expires)


@router.patch("/telegram/destinations/{dest_id}", response_model=DestinationOut)
def update_destination(dest_id: uuid.UUID, body: DestinationUpdate, ctx: Tenant, db: DbSession):
    ctx.require(Perm.TELEGRAM_MANAGE)
    d = _dest(db, ctx, dest_id, lock=True)
    d.event_types = body.event_types
    audit.record(
        db,
        action="telegram.destination_updated",
        entity_type="telegram_destination",
        entity_id=d.id,
        organization_id=ctx.org_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
        data={"event_types": body.event_types},
    )
    db.commit()
    return d


@router.post("/telegram/destinations/{dest_id}/revoke", response_model=DestinationOut)
def revoke_destination(dest_id: uuid.UUID, ctx: Tenant, db: DbSession):
    ctx.require(Perm.TELEGRAM_MANAGE)
    d = _dest(db, ctx, dest_id, lock=True)
    if d.status != "REVOKED":
        d.status, d.revoked_at = "REVOKED", datetime.now(UTC)
        audit.record(
            db,
            action="telegram.destination_revoked",
            entity_type="telegram_destination",
            entity_id=d.id,
            organization_id=ctx.org_id,
            actor_user_id=ctx.user_id,
            correlation_id=ctx.correlation_id,
        )
        db.commit()
    return d


@router.get("/telegram/group-messages", response_model=Page[GroupMessageOut])
def group_messages(
    ctx: Tenant,
    db: DbSession,
    paging: Paging,
):
    """Delivery log of group announcements. Direct messages are never listed:
    their text is private to the recipient."""
    ctx.require(Perm.TELEGRAM_MANAGE)
    stmt = select(telegram.TelegramMessage).where(
        telegram.TelegramMessage.organization_id == ctx.org_id,
        telegram.TelegramMessage.kind == "GROUP",
    )
    ordered = stmt.order_by(telegram.TelegramMessage.created_at.desc(), telegram.TelegramMessage.id)
    return paginate(db, ordered, paging)
