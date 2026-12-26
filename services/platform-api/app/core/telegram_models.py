"""Tables of the Telegram channel. Imports no behaviour, so every part of it may use them."""

import hashlib
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, created_at_col, uuid_pk


def digest(value: str) -> str:
    """How one-time codes and replay keys are stored."""
    return hashlib.sha256(value.encode()).hexdigest()


class TelegramAccount(Base):
    __tablename__ = "telegram_accounts"
    __table_args__ = {"schema": "identity"}

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String(64))  # display only
    first_name: Mapped[str | None] = mapped_column(String(200))
    notifications_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    blocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    linked_at: Mapped[datetime] = created_at_col()


class TelegramLinkCode(Base):
    """One-time codes. USER: /start <code> in a private chat claims it, the web
    session confirms. GROUP: /connect <code> in a group binds that chat to the org."""

    __tablename__ = "telegram_link_codes"
    __table_args__ = (
        CheckConstraint("purpose IN ('USER','GROUP')", name="purpose"),
        CheckConstraint("purpose = 'USER' OR organization_id IS NOT NULL", name="group_org"),
        Index("ix_telegram_link_codes_user", "user_id"),
        {"schema": "identity"},
    )

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(10), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id", ondelete="CASCADE"), nullable=False
    )
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("core.organizations.id", ondelete="CASCADE")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    claimed_telegram_user_id: Mapped[int | None] = mapped_column(BigInteger)
    claimed_username: Mapped[str | None] = mapped_column(String(64))
    claimed_first_name: Mapped[str | None] = mapped_column(String(200))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()


class TelegramAuthReplay(Base):
    """initData already exchanged for a session (replay protection)."""

    __tablename__ = "telegram_auth_replays"
    __table_args__ = {"schema": "identity"}

    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TelegramUpdate(Base):
    """Processed update ids: Telegram redelivers until it gets a 2xx."""

    __tablename__ = "telegram_updates"
    __table_args__ = {"schema": "integration"}

    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    received_at: Mapped[datetime] = created_at_col()


class TelegramDestination(Base):
    __tablename__ = "telegram_destinations"
    __table_args__ = (
        CheckConstraint("status IN ('ACTIVE','REVOKED')", name="status"),
        Index(
            "uq_telegram_destinations_active_chat",
            "chat_id",
            unique=True,
            postgresql_where="status = 'ACTIVE'",
        ),
        Index("ix_telegram_destinations_org", "organization_id"),
        {"schema": "integration"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id", ondelete="CASCADE"), nullable=False
    )
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    chat_type: Mapped[str] = mapped_column(String(20), nullable=False)
    event_types: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()


class TelegramMessage(Base):
    __tablename__ = "telegram_messages"
    __table_args__ = (
        CheckConstraint("kind IN ('DIRECT','GROUP','REPLY')", name="kind"),
        CheckConstraint("status IN ('PENDING','SENT','DEAD','SUPPRESSED')", name="status"),
        UniqueConstraint("source_delivery_id", "chat_id", name="uq_telegram_messages_source"),
        Index("ix_telegram_messages_due", "next_attempt_at", postgresql_where="status = 'PENDING'"),
        {"schema": "integration"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("core.organizations.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("identity.users.id", ondelete="CASCADE")
    )
    destination_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("integration.telegram_destinations.id", ondelete="CASCADE")
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    reply_markup: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)
    source_delivery_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("integration.outbox_deliveries.id", ondelete="SET NULL")
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()
