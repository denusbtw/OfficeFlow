"""Web-proven profile authorization and private Telegram selection.

One existing TelegramAccount remains the unique active channel principal. Grant
ownership is proven by the target password session AND a verified private chat.
The active projection changes atomically; groups are not part of these tables.
"""

import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import NoReturn

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, String, select, text, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core import audit, telegram
from app.core.context import Principal, resolve_tenant_context
from app.core.db import Base, created_at_col, uuid_pk
from app.core.errors import Conflict, Forbidden
from app.core.models import Membership, Organization, User, UserSession


class Scope(Base):
    """Durable Telegram ownership survives removal of any one OfficeFlow user."""

    __tablename__ = "telegram_profile_scopes"
    __table_args__ = {"schema": "identity"}
    account_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    epoch: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    switched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    blocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    membership_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("core.memberships.id", ondelete="SET NULL")
    )

    @property
    def organization_id(self) -> uuid.UUID | None:
        # This is an identity preference for one *verified membership*, not an
        # organization-wide record. Resolving it always uses the current DB role's
        # actual membership row, then rechecks the active owner and permissions.
        from sqlalchemy.orm import object_session

        db = object_session(self)
        membership = db.get(Membership, self.membership_id) if db and self.membership_id else None
        return membership.organization_id if membership and membership.status == "ACTIVE" else None


class ProfileGrant(Base):
    __tablename__ = "telegram_profile_grants"
    __table_args__ = {"schema": "identity"}
    id: Mapped[uuid.UUID] = uuid_pk()
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.telegram_profile_scopes.account_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    notifications_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    linked_at: Mapped[datetime] = created_at_col()


class Selection(Base):
    __tablename__ = "telegram_profile_selections"
    __table_args__ = {"schema": "identity"}
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    grant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.telegram_profile_grants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id", ondelete="CASCADE"), nullable=False
    )
    epoch: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Proof(Base):
    __tablename__ = "telegram_profile_proofs"
    __table_args__ = {"schema": "identity"}
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    web_session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.sessions.id", ondelete="CASCADE"), nullable=False
    )
    claimed_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("identity.telegram_profile_scopes.account_id", ondelete="CASCADE")
    )
    used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SessionOrigin(Base):
    __tablename__ = "telegram_session_origins"
    __table_args__ = {"schema": "identity"}
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.sessions.id", ondelete="CASCADE"), primary_key=True
    )
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    # Immutable provenance, not a cascading FK: deleting a binding must not
    # convert an issued Mini App cookie into an apparently ordinary Web cookie.
    account_id: Mapped[uuid.UUID | None] = mapped_column()
    epoch: Mapped[int | None] = mapped_column(BigInteger)


def _deny() -> NoReturn:
    raise Forbidden("Profile action unavailable", code="profile_unavailable")


def lock(db, tg_id):
    # Stable for both active and temporarily unbound profiles. Always take this
    # before a TelegramAccount row or a profile capability/selection row.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:v,0))"),
        {"v": "officeflow:telegram-scope:" + str(tg_id)},
    )


def transport(db, tg_id):
    lock(db, tg_id)
    st = db.scalar(select(Scope).where(Scope.telegram_user_id == tg_id))
    acc = db.scalar(
        select(telegram.TelegramAccount)
        .where(telegram.TelegramAccount.telegram_user_id == tg_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if st is None and acc is not None:
        st = _state(db, acc)
    return st, acc


def _account(db, tg_id):
    lock(db, tg_id)
    account = db.scalar(
        select(telegram.TelegramAccount)
        .where(telegram.TelegramAccount.telegram_user_id == tg_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if account is None or account.blocked_at is not None:
        _deny()
    owner = db.get(User, account.user_id, populate_existing=True)
    if owner is None or owner.status != "ACTIVE":
        _deny()
    return account


def _state(db, account):
    # Caller holds the stable account row lock (the serialization point).
    scope = db.get(Scope, account.id, populate_existing=True)
    if scope is None:
        scope = Scope(
            account_id=account.id,
            telegram_user_id=account.telegram_user_id,
            epoch=0,
            blocked_at=account.blocked_at,
        )
        db.add(scope)
        db.flush()
        db.add(
            ProfileGrant(
                account_id=account.id,
                user_id=account.user_id,
                notifications_enabled=account.notifications_enabled,
            )
        )
        db.flush()
    return scope


def _password_session(db, principal: Principal):
    session = principal.session
    if not session or session.user_id != principal.user.id or principal.user.status != "ACTIVE":
        _deny()
    origin = db.get(SessionOrigin, session.id)
    now = datetime.now(UTC)
    if (
        not origin
        or origin.method != "password"
        or session.revoked_at is not None
        or session.expires_at <= now
        or session.created_at < now - timedelta(minutes=15)
    ):
        raise Forbidden(
            "A fresh password sign-in is required for profile linking",
            code="profile_web_signin_required",
        )
    return session


def issue(db: Session, principal: Principal, token: str | None = None) -> str:
    session = _password_session(db, principal)
    db.scalar(select(User.id).where(User.id == principal.user.id).with_for_update())
    db.execute(
        update(Proof)
        .where(Proof.user_id == principal.user.id, Proof.used.is_(False))
        .values(used=True)
    )
    if db.scalar(select(ProfileGrant.id).where(ProfileGrant.user_id == principal.user.id)):
        raise Conflict("Profile already linked", code="profile_linked")
    token = token or secrets.token_urlsafe(24)
    db.add(
        Proof(
            digest=telegram._digest(token),
            user_id=principal.user.id,
            web_session_id=session.id,
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )
    return token


def _open(db, token):
    if not isinstance(token, str) or len(token) != 32:
        _deny()
    proof = db.scalar(
        select(Proof)
        .where(
            Proof.digest == telegram._digest(token),
            Proof.used.is_(False),
            Proof.expires_at > datetime.now(UTC),
        )
        .with_for_update()
    )
    if proof is None:
        _deny()
    return proof


def claim(
    db: Session, *, verified_private_sender: int, chat_id: int, chat_type: str, token: str
) -> None:
    # Reachable only from an already webhook-authenticated private update.
    if chat_type != "private" or chat_id != verified_private_sender:
        _deny()
    scope, account = transport(db, verified_private_sender)
    if scope is None or scope.blocked_at is not None or (account and account.blocked_at):
        _deny()
    proof = _open(db, token)
    if proof.claimed_account_id is not None:
        _deny()
    proof.claimed_account_id = scope.account_id


def confirm_proof(db: Session, principal: Principal, proof: Proof) -> ProfileGrant:
    session = _password_session(db, principal)
    db.scalar(select(User.id).where(User.id == principal.user.id).with_for_update())
    if (
        proof.web_session_id != session.id
        or proof.user_id != principal.user.id
        or not proof.claimed_account_id
    ):
        _deny()
    # Refuse to adopt an existing one-to-one binding or another active grant.
    bound = db.scalar(
        select(telegram.TelegramAccount.id).where(
            telegram.TelegramAccount.user_id == principal.user.id
        )
    )
    if bound or db.scalar(select(ProfileGrant.id).where(ProfileGrant.user_id == principal.user.id)):
        raise Conflict("Profile already linked", code="profile_linked")
    scope = db.get(Scope, proof.claimed_account_id)
    if scope is None or scope.blocked_at is not None:
        _deny()
    grant = ProfileGrant(account_id=scope.account_id, user_id=principal.user.id)
    db.add(grant)
    proof.used = True
    audit.record(
        db,
        action="telegram.profile_granted",
        entity_type="user",
        entity_id=principal.user.id,
        organization_id=None,
        actor_user_id=principal.user.id,
        data={},
    )
    db.flush()
    return grant


@dataclass(frozen=True)
class Actor:
    account_id: uuid.UUID
    user_id: uuid.UUID
    org_id: uuid.UUID | None
    epoch: int


def member_orgs(db: Session, account: telegram.TelegramAccount) -> list[uuid.UUID]:
    """Active organizations this person works in, narrowed to the one selected in Telegram.

    A profile that was switched or unlinked has a positive epoch; if its selected
    membership is gone, nothing is left to use.
    """
    stmt = (
        select(Membership.organization_id)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(
            Membership.user_id == account.user_id,
            Membership.status == "ACTIVE",
            Membership.kind == "MEMBER",
            Organization.status == "ACTIVE",
        )
    )
    scope = db.get(Scope, account.id)
    if scope is not None and (scope.epoch or scope.membership_id is not None):
        stmt = stmt.where(Membership.id == scope.membership_id)
    return list(db.scalars(stmt))


def actor(db: Session, tg_id: int) -> Actor:
    """The verified active profile. Does not confine the session to its organization:
    account endpoints also write rows that belong to no organization."""
    acc = _account(db, tg_id)
    scope = _state(db, acc)
    selected = scope.organization_id
    if (scope.epoch or selected is not None) and selected not in member_orgs(db, acc):
        _deny()
    return Actor(acc.id, acc.user_id, selected, scope.epoch)


def eligible_context(db, user, org_id):
    ctx = resolve_tenant_context(db, user, org_id)
    if ctx.membership.kind != "MEMBER":
        _deny()
    return ctx


def switch(
    db,
    *,
    verified_private_sender: int,
    chat_id: int,
    chat_type: str,
    grant_id,
    org_id,
    expected_epoch: int,
):
    if chat_type != "private" or verified_private_sender != chat_id:
        _deny()
    scope, acc = transport(db, verified_private_sender)
    if scope is None or scope.blocked_at is not None or (acc and acc.blocked_at):
        _deny()
    grant = db.scalar(
        select(ProfileGrant)
        .where(ProfileGrant.id == grant_id, ProfileGrant.account_id == scope.account_id)
        .with_for_update()
    )
    if not grant or scope.epoch != expected_epoch or org_id is None:
        _deny()
    target = db.get(User, grant.user_id, populate_existing=True)
    if not target or target.status != "ACTIVE":
        _deny()
    ctx = eligible_context(db, target, org_id)
    if acc and grant.user_id == acc.user_id and scope.organization_id == ctx.org_id:
        return actor(db, verified_private_sender)
    # Legacy sessions have no trustworthy method; never assume they are ordinary
    # Web logins. Refuse switching until they expire or the owner signs them out.
    now = datetime.now(UTC)
    unknown = db.scalar(
        select(UserSession.id)
        .outerjoin(SessionOrigin, SessionOrigin.session_id == UserSession.id)
        .where(
            UserSession.user_id.in_((acc.user_id if acc else grant.user_id, grant.user_id)),
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now,
            SessionOrigin.session_id.is_(None),
        )
        .limit(1)
    )
    if unknown:
        raise Conflict("Legacy sessions must be signed out first", code="profile_legacy_sessions")
    if acc:
        old_grant = db.scalar(
            select(ProfileGrant).where(
                ProfileGrant.account_id == scope.account_id, ProfileGrant.user_id == acc.user_id
            )
        )
        if not old_grant:
            _deny()
        old_grant.notifications_enabled = acc.notifications_enabled
    else:
        acc = telegram.TelegramAccount(
            id=scope.account_id, telegram_user_id=verified_private_sender, user_id=target.id
        )
        db.add(acc)
    # Sender revalidates the immutable delivery ticket under the same channel
    # lock. Do not acquire private message locks here (opposite lock order).
    db.execute(
        update(UserSession)
        .where(
            UserSession.id.in_(
                select(SessionOrigin.session_id).where(
                    SessionOrigin.account_id == acc.id, SessionOrigin.method == "telegram_mini_app"
                )
            ),
            UserSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    acc.user_id = target.id
    acc.notifications_enabled = grant.notifications_enabled
    scope.epoch += 1
    scope.switched_at = now
    scope.membership_id = ctx.membership.id
    db.flush()
    audit.record(
        db,
        action="telegram.profile_selected",
        entity_type="user",
        entity_id=target.id,
        organization_id=ctx.org_id,
        actor_user_id=target.id,
        data={"epoch": scope.epoch},
    )
    return Actor(acc.id, target.id, ctx.org_id, scope.epoch)


class DeliveryEpoch(Base):
    __tablename__ = "telegram_private_delivery_epochs"
    __table_args__ = {"schema": "integration"}
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integration.telegram_messages.id", ondelete="CASCADE"), primary_key=True
    )
    # Retain binding ID even after complete unlink to reject stale queued
    # content if a fresh account is subsequently linked at the same Telegram ID.
    account_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    epoch: Mapped[int] = mapped_column(BigInteger, nullable=False)


def enabled():
    return True  # always enforce stored lineage after schema upgrade


def switching_enabled():
    from app.core.config import get_settings

    return get_settings().telegram_multi_profile_enabled


def lookup(db, tg_id):
    lock(db, tg_id)
    stmt = select(telegram.TelegramAccount).where(
        telegram.TelegramAccount.telegram_user_id == tg_id
    )
    if enabled():
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    account = db.scalar(stmt)
    if account:
        _state(db, account)
    return account


def signature_scope(acc):
    if not enabled():
        return str(acc.id)
    from sqlalchemy.orm import object_session

    db = object_session(acc)
    if db is None:
        _deny()
    scope = db.get(Scope, acc.id)
    return str(acc.id) if not scope or not scope.epoch else f"{acc.id}:{acc.user_id}:{scope.epoch}"


def prepare_ticket(db, chat_id, user_id, org_id):
    acc = lookup(db, chat_id)
    if not acc:
        st = db.scalar(select(Scope).where(Scope.telegram_user_id == chat_id))
        return (
            (st.account_id, st.epoch, user_id is not None)
            if st
            else (None, None, user_id is not None)
        )
    if user_id is not None and acc.user_id != user_id:
        return None, None, True
    scope = db.get(Scope, acc.id)
    if (
        scope
        and (scope.epoch or scope.organization_id)
        and org_id is not None
        and scope.organization_id != org_id
    ):
        return None, None, True
    return acc.id, scope.epoch if scope else 0, False


def deliverable(db, message):
    ticket = db.get(DeliveryEpoch, message.id)
    acc = lookup(db, message.chat_id)
    if not acc:
        st = db.scalar(select(Scope).where(Scope.telegram_user_id == message.chat_id))
        if st:
            return bool(
                message.kind == "REPLY"
                and message.user_id is None
                and st.blocked_at is None
                and ticket
                and ticket.account_id == st.account_id
                and ticket.epoch == st.epoch
            )
        return message.user_id is None and ticket is None
    scope = db.get(Scope, acc.id)
    epoch = scope.epoch if scope else 0
    if acc.blocked_at is not None or (
        message.user_id is not None and message.user_id != acc.user_id
    ):
        return False
    if ticket is None:
        if epoch:
            return False
    elif ticket.account_id != acc.id or ticket.epoch != epoch:
        return False
    if message.kind == "DIRECT" and not acc.notifications_enabled:
        return False
    owner = db.get(User, acc.user_id)
    if owner is None or owner.status != "ACTIVE":
        return False
    if message.organization_id is not None:
        if (
            scope
            and (scope.epoch or scope.organization_id)
            and scope.organization_id != message.organization_id
        ):
            return False
        return (
            db.scalar(
                select(Membership.id)
                .join(Organization, Organization.id == Membership.organization_id)
                .where(
                    Membership.user_id == acc.user_id,
                    Membership.organization_id == message.organization_id,
                    Membership.status == "ACTIVE",
                    Membership.kind == "MEMBER",
                    Organization.status == "ACTIVE",
                )
            )
            is not None
        )
    return True


def check_session(db, user, sess):
    from app.core.errors import Unauthenticated

    origin = db.get(SessionOrigin, sess.id)
    if origin is None or origin.method != "telegram_mini_app":
        return None
    acc = db.get(telegram.TelegramAccount, origin.account_id)
    if acc is None:
        raise Unauthenticated("Telegram profile unavailable")
    current = actor(db, acc.telegram_user_id)
    if current.user_id != user.id or current.epoch != origin.epoch:
        raise Unauthenticated("Reopen the Mini App", code="telegram_profile_changed")
    return current


def remove_grant(db, user_id):
    """Detach only the requested user. A dormant transport is not an identity."""
    from sqlalchemy import delete

    row = db.execute(
        select(Scope.telegram_user_id, ProfileGrant.id)
        .join(ProfileGrant, ProfileGrant.account_id == Scope.account_id)
        .where(ProfileGrant.user_id == user_id)
    ).first()
    if row is None:
        acc = db.scalar(
            select(telegram.TelegramAccount).where(telegram.TelegramAccount.user_id == user_id)
        )
        if not acc:
            return False
        _state(db, acc)
        row = (acc.telegram_user_id, None)
    st, acc = transport(db, row[0])
    if not st:
        return False
    grant = db.scalar(
        select(ProfileGrant)
        .where(ProfileGrant.account_id == st.account_id, ProfileGrant.user_id == user_id)
        .with_for_update()
    )
    if not grant:
        return False
    # User's pending output cannot be sent after explicit unlink or erasure.
    db.execute(delete(Proof).where(Proof.user_id == user_id))
    db.execute(
        delete(telegram.TelegramLinkCode).where(
            telegram.TelegramLinkCode.user_id == user_id,
            telegram.TelegramLinkCode.purpose == "USER",
        )
    )
    if acc and acc.user_id == user_id:
        st.epoch += 1
        st.switched_at = datetime.now(UTC)
        st.membership_id = None
        st.blocked_at = acc.blocked_at
        db.execute(
            update(UserSession)
            .where(
                UserSession.id.in_(
                    select(SessionOrigin.session_id).where(
                        SessionOrigin.account_id == st.account_id,
                        SessionOrigin.method == "telegram_mini_app",
                    )
                ),
                UserSession.revoked_at.is_(None),
            )
            .values(revoked_at=st.switched_at)
        )
        db.delete(acc)
    db.delete(grant)
    db.flush()
    if not db.scalar(
        select(ProfileGrant.id).where(ProfileGrant.account_id == st.account_id).limit(1)
    ):
        db.delete(st)
    db.flush()
    return True


def member_choices(db, tg_id):
    st, acc = transport(db, tg_id)
    if not st or st.blocked_at is not None or (acc and acc.blocked_at):
        return []
    return db.execute(
        select(ProfileGrant, User, Organization, Membership)
        .join(User, User.id == ProfileGrant.user_id)
        .join(Membership, Membership.user_id == User.id)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(
            ProfileGrant.account_id == st.account_id,
            User.status == "ACTIVE",
            Membership.kind == "MEMBER",
            Membership.status == "ACTIVE",
            Organization.status == "ACTIVE",
        )
        .order_by(User.full_name, Organization.name, Organization.id)
        .limit(25)
    ).all()


def show_choices(db, tg_id, locale):
    from sqlalchemy import delete

    from app.core.l10n import T

    choices = member_choices(db, tg_id)
    st, acc = transport(db, tg_id)
    if not choices or not st:
        return "help_unlinked"
    # At most one menu per proven transport; no click can resurrect an old
    # selection after a newer menu or a scope change.
    db.execute(
        delete(Selection).where(
            Selection.grant_id.in_(
                select(ProfileGrant.id).where(ProfileGrant.account_id == st.account_id)
            )
        )
    )
    rows = []
    for grant, owner, org, _membership in choices:
        token = secrets.token_urlsafe(18)
        db.add(
            Selection(
                digest=telegram._digest(token),
                grant_id=grant.id,
                organization_id=org.id,
                epoch=st.epoch,
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
        name = " ".join(owner.full_name.split())[:70]
        label = " ".join(org.name.split())[:70]
        rows.append([{"text": f"{name} · {label}", "callback_data": f"pf:{token}"}])
    text = T(
        "Select a verified account and organization to activate.",
        "Виберіть підтверджений обліковий запис і організацію для активації.",
    ).render(locale)
    telegram.queue(
        db,
        chat_id=tg_id,
        user_id=acc.user_id if acc else None,
        kind="REPLY",
        text=text,
        reply_markup={"inline_keyboard": rows},
    )
    return "profile_choices"


def choose(db, callback):
    from app.core.errors import AppError
    from app.core.l10n import T

    sender = callback.get("from") or {}
    chat = (callback.get("message") or {}).get("chat") or {}
    tg_id = sender.get("id")
    data = callback.get("data")
    if (
        type(tg_id) is not int
        or sender.get("is_bot") is not False
        or chat.get("type") != "private"
        or chat.get("id") != tg_id
        or not isinstance(data, str)
        or not data.startswith("pf:")
        or len(data) != 27
        or not switching_enabled()
    ):
        return "ignored"
    st, _ = transport(db, tg_id)
    if not st:
        return "ignored"
    selection = db.scalar(
        select(Selection)
        .join(ProfileGrant, ProfileGrant.id == Selection.grant_id)
        .where(
            Selection.digest == telegram._digest(data[3:]),
            ProfileGrant.account_id == st.account_id,
            Selection.epoch == st.epoch,
            Selection.expires_at > datetime.now(UTC),
        )
        .with_for_update()
    )
    if not selection:
        return "profile_choice_expired"
    try:
        with db.begin_nested():
            next_actor = switch(
                db,
                verified_private_sender=tg_id,
                chat_id=tg_id,
                chat_type="private",
                grant_id=selection.grant_id,
                org_id=selection.organization_id,
                expected_epoch=selection.epoch,
            )
    except AppError as e:
        return (
            "profile_legacy_sessions"
            if e.code == "profile_legacy_sessions"
            else "profile_unavailable"
        )
    db.delete(selection)
    acc = db.get(telegram.TelegramAccount, next_actor.account_id)
    owner = db.get(User, next_actor.user_id)
    from app.core.l10n import resolve

    locale = resolve(owner.locale, sender.get("language_code"))
    org = db.get(Organization, next_actor.org_id)
    telegram._refresh_menu(
        db,
        acc,
        locale,
        T(
            "Active: {name} · {org}. /profile shows your current role.",
            "Активний профіль: {name} · {org}. /profile показує поточну роль.",
            name=" ".join(owner.full_name.split())[:120],
            org=" ".join(org.name.split())[:120],
        ),
    )
    return "profile_switched"
