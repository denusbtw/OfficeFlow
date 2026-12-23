"""Dedicated, private, read-only Telegram knowledge jobs. Never queue answer plaintext.

The verified Telegram webhook owns enqueue's transaction. Its response is immediate;
a dedicated worker handles inference. Claims are irreversible: after a crash/timeout
the worker never repeats a send whose outcome might be unknown.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    delete,
    func,
    select,
    update,
)
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.core import crypto, telegram
from app.core import telegram_ai_channel as channel
from app.core.config import get_settings
from app.core.db import Base, created_at_col
from app.core.l10n import resolve
from app.core.models import User

PENDING_TTL = timedelta(minutes=5)
CLAIM_TIMEOUT = timedelta(minutes=8)
RETAIN = timedelta(days=1)
ACTIVE = ("PENDING", "RUNNING", "SENDING")
TERMINAL = ("SENT", "MOCK_SENT", "SUPPRESSED", "UNCERTAIN")
MAX_ACTIVE = 64
MAX_REQUESTS_PER_MINUTE = 5


class PrivateQuestionJob(Base):
    __tablename__ = "telegram_ai_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING','RUNNING','SENDING','SENT','MOCK_SENT','SUPPRESSED','UNCERTAIN')",
            name="status",
        ),
        CheckConstraint(
            "(status = 'PENDING') = (encrypted_question IS NOT NULL)", name="question_state"
        ),
        CheckConstraint(
            "encrypted_question IS NULL OR encrypted_question LIKE 'enc:v1:%'", name="encrypted"
        ),
        Index("ix_telegram_ai_jobs_due", "created_at", postgresql_where="status = 'PENDING'"),
        Index("ix_telegram_ai_jobs_account_time", "account_id", "created_at"),
        {"schema": "integration"},
    )
    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.telegram_accounts.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id", ondelete="CASCADE"))
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id", ondelete="CASCADE")
    )
    telegram_user_id: Mapped[int] = mapped_column(BigInteger)
    locale: Mapped[str] = mapped_column(String(2))
    access_hash: Mapped[str] = mapped_column(String(64))
    encrypted_question: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = created_at_col()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def enabled() -> bool:
    if (
        os.environ.get("OFFICEFLOW_TELEGRAM_AI_ENABLED", "").lower() != "true"
        or not telegram.enabled()
    ):
        return False
    try:
        channel._config()
        return crypto.active_kid() is not None
    except (ValueError, channel.PrivateAiUnavailable):
        return False


def _aad(update_id: int, account: uuid.UUID, org: uuid.UUID) -> str:
    return f"telegram_ai_jobs:{org}:{account}:{update_id}:question"


def enqueue_private_question(
    db: Session, *, update_id: int, chat: dict[str, Any], sender: dict[str, Any], question: str
) -> str:
    """Called ONLY after webhook verification + new TelegramUpdate insertion; no commit."""
    if not enabled():
        return "private_ai_disabled"
    tg = sender.get("id")
    if (
        chat.get("type") != "private"
        or type(tg) is not int
        or tg <= 0
        or tg >= 2**63
        or type(chat.get("id")) is not int
        or chat.get("id") != tg
        or sender.get("is_bot") is True
        or type(update_id) is not int
        or not 0 <= update_id < 2**63
    ):
        return "ignored"
    if not isinstance(question, str) or not 0 < len(question.strip()) <= 1800:
        return "private_ai_invalid"
    now = datetime.now(UTC)
    verified = db.get(telegram.TelegramUpdate, update_id)
    if verified is None or verified.received_at < now - timedelta(seconds=90):
        return "ignored"
    from app.core.telegram_profile_grants import lock

    lock(db, tg)
    row = db.execute(
        select(telegram.TelegramAccount, User)
        .join(User, User.id == telegram.TelegramAccount.user_id)
        .where(
            telegram.TelegramAccount.telegram_user_id == tg,
            telegram.TelegramAccount.blocked_at.is_(None),
            User.status == "ACTIVE",
        )
    ).first()
    if row is None:
        return "private_ai_link_required"
    acc, owner = row
    locale = resolve(owner.locale, sender.get("language_code"))
    binding = channel.PrivateBinding(acc.id, tg, tg, "private", update_id, locale)
    try:
        _, scope = channel._resolve(binding)
    except channel.PrivateAiUnavailable:
        return "private_ai_unavailable"
    # Serialize only the tiny admission section across replicas; never wait for inference.
    if not db.scalar(select(func.pg_try_advisory_xact_lock(728011, 1))):
        return "private_ai_busy"
    if db.get(PrivateQuestionJob, update_id) is not None:
        return "duplicate"
    active = (
        select(func.count())
        .select_from(PrivateQuestionJob)
        .where(PrivateQuestionJob.status.in_(ACTIVE))
    )
    recent = (
        select(func.count())
        .select_from(PrivateQuestionJob)
        .where(
            PrivateQuestionJob.account_id == acc.id,
            PrivateQuestionJob.created_at >= now - timedelta(minutes=1),
        )
    )
    if (
        db.scalar(active.where(PrivateQuestionJob.account_id == acc.id))
        or (db.scalar(active) or 0) >= MAX_ACTIVE
        or (db.scalar(recent) or 0) >= MAX_REQUESTS_PER_MINUTE
    ):
        return "private_ai_busy"
    sealed = crypto.encrypt(question.strip(), _aad(update_id, acc.id, scope.organization_id))
    if not sealed.startswith(crypto.PREFIX):
        return "private_ai_unavailable"
    db.add(
        PrivateQuestionJob(
            update_id=update_id,
            account_id=acc.id,
            user_id=scope.user_id,
            organization_id=scope.organization_id,
            telegram_user_id=tg,
            locale=locale,
            access_hash=scope.sha256,
            encrypted_question=sealed,
            status="PENDING",
            expires_at=now + PENDING_TTL,
        )
    )
    db.flush()
    return "private_ai_queued"


@dataclass(frozen=True)
class Claim:
    binding: channel.PrivateBinding
    expected: channel.AccessFingerprint
    encrypted_question: str = field(repr=False)
    expires_at: datetime


def _housekeeping(db: Session, now: datetime) -> None:
    db.execute(
        update(PrivateQuestionJob)
        .where(PrivateQuestionJob.status == "PENDING", PrivateQuestionJob.expires_at <= now)
        .values(status="SUPPRESSED", encrypted_question=None, finished_at=now)
    )
    for state, result in (("RUNNING", "SUPPRESSED"), ("SENDING", "UNCERTAIN")):
        db.execute(
            update(PrivateQuestionJob)
            .where(
                PrivateQuestionJob.status == state,
                PrivateQuestionJob.claimed_at < now - CLAIM_TIMEOUT,
            )
            .values(status=result, finished_at=now)
        )
    db.execute(
        delete(PrivateQuestionJob).where(
            PrivateQuestionJob.status.in_(TERMINAL), PrivateQuestionJob.finished_at < now - RETAIN
        )
    )


def _claim(sessions: sessionmaker[Session]) -> Claim | None:
    now = datetime.now(UTC)
    with sessions.begin() as db:
        _housekeeping(db, now)
        job = db.scalar(
            select(PrivateQuestionJob)
            .where(PrivateQuestionJob.status == "PENDING")
            .order_by(PrivateQuestionJob.created_at, PrivateQuestionJob.update_id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if job is None or job.encrypted_question is None:
            return None
        b = channel.PrivateBinding(
            job.account_id,
            job.telegram_user_id,
            job.telegram_user_id,
            "private",
            job.update_id,
            job.locale,
        )
        fp = channel.AccessFingerprint(job.user_id, job.organization_id, job.access_hash)
        claim = Claim(b, fp, job.encrypted_question, job.expires_at)
        job.status, job.claimed_at, job.encrypted_question = "RUNNING", now, None
        return claim


def _advance(sessions: sessionmaker[Session], key: int, old: str, new: str) -> bool:
    now = datetime.now(UTC)
    stmt = update(PrivateQuestionJob).where(
        PrivateQuestionJob.update_id == key, PrivateQuestionJob.status == old
    )
    if new == "SENDING":
        stmt = stmt.where(PrivateQuestionJob.expires_at > now)
    with sessions.begin() as db:
        changed = db.scalar(
            stmt.values(status=new, finished_at=now if new in TERMINAL else None).returning(
                PrivateQuestionJob.update_id
            )
        )
        return changed is not None


def _send_once(delivery: channel.NativeDelivery) -> str:
    # An ephemeral unsaved object for the existing Bot API transport. Do not add it
    # to a Session, retry it, or persist Telegram's raw error/body.
    if get_settings().telegram_mode == "mock":
        return "MOCK_SENT"
    if get_settings().telegram_mode != "live":
        return "SUPPRESSED"
    message = telegram.TelegramMessage(
        kind="REPLY", chat_id=delivery.binding.chat_id, text=delivery.text
    )
    with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as client:
        outcome, _, _ = telegram._send(client, message)
    return "SENT" if outcome == "sent" else "UNCERTAIN"


def process_one(
    sessions: sessionmaker[Session], *, rsvp_consumer=None, booking_cancel_consumer=None
) -> str:
    if not enabled():
        return "disabled"
    claim = _claim(sessions)
    if claim is None:
        return "idle"
    b, expected = claim.binding, claim.expected
    state = "RUNNING"
    outcome = "SUPPRESSED"
    try:
        _, fresh = channel._resolve(b)
        if fresh != expected:
            raise channel.PrivateAiUnavailable("Access changed")
        question = crypto.decrypt(
            claim.encrypted_question, _aad(b.update_id, b.account_id, expected.organization_id)
        )
        consumers = {"/ai_rsvp ": rsvp_consumer, "/ai_cancel_booking ": booking_cancel_consumer}
        prefix = next((p for p in consumers if question.startswith(p)), None)
        if prefix is not None:
            consumer = consumers[prefix]
            if consumer is None or not _advance(sessions, b.update_id, "RUNNING", "SENDING"):
                _advance(sessions, b.update_id, "RUNNING", "SUPPRESSED")
                return "suppressed"
            state = "SENDING"
            outcome = consumer(b, question[len(prefix) :].strip(), expected, claim.expires_at)
            _advance(sessions, b.update_id, state, outcome)
            return outcome.lower()
        receipt = channel.prepare_private(b, question)
        if (
            receipt.binding != b
            or receipt.access != expected
            or datetime.now(UTC) >= claim.expires_at
        ):
            raise channel.PrivateAiUnavailable("Access changed")
        # Commit no-retry barrier BEFORE consuming the one-use receipt or attempting a send.
        if not _advance(sessions, b.update_id, "RUNNING", "SENDING"):
            _advance(sessions, b.update_id, "RUNNING", "SUPPRESSED")
            return "suppressed"
        state = "SENDING"
        delivery = channel.consume_private(receipt)
        if (
            delivery.binding != b
            or delivery.access != expected
            or datetime.now(UTC) >= claim.expires_at
            or not channel.still_authorized(delivery)
        ):
            raise channel.PrivateAiUnavailable("Access changed")
        # Final actor check and the single external delivery are serialized
        # with every profile switch. Never retain the answer for a retry.
        from app.core.telegram_profile_grants import lock

        with sessions.begin() as guard:
            lock(guard, b.telegram_user_id)
            if not channel.still_authorized(delivery):
                raise channel.PrivateAiUnavailable("Access changed")
            outcome = _send_once(delivery)
    except channel.PrivateAiUnavailable:
        outcome = "SUPPRESSED"
    except Exception:  # noqa: BLE001 - never log sensitive question, answer, token or provider exception
        outcome = "UNCERTAIN" if state == "SENDING" else "SUPPRESSED"
    _advance(sessions, b.update_id, state, outcome)
    return outcome.lower()
