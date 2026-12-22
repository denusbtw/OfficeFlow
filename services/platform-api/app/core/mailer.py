"""E-mail delivery (ADR-0016): notification e-mails and invitations over SMTP.

Same shape as the Telegram queue: an outbox consumer (or a direct call for
invitations) writes rows to `integration.email_messages`; the worker sends them
with retry and backoff. Bodies that carry a secret (invitation links) are stored
encrypted and wiped after sending.
"""

import logging
import smtplib
import ssl
import uuid
from datetime import UTC, datetime, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    delete,
    select,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.core import crypto, outbox
from app.core.config import get_settings
from app.core.db import Base, created_at_col, uuid_pk
from app.core.l10n import T, render, resolve
from app.core.models import Membership, Organization, User

log = logging.getLogger(__name__)

CONSUMER = "email.direct"
MAX_ATTEMPTS = 8
REDACTED = "[removed after sending]"


class EmailMessageRow(Base):
    __tablename__ = "email_messages"
    __table_args__ = (
        CheckConstraint("kind IN ('NOTIFICATION','INVITATION','PASSWORD')", name="kind"),
        CheckConstraint("status IN ('PENDING','SENT','DEAD','SUPPRESSED')", name="status"),
        UniqueConstraint("source_delivery_id", "to_address", name="uq_email_messages_source"),
        Index("ix_email_messages_due", "next_attempt_at", postgresql_where="status = 'PENDING'"),
        {"schema": "integration"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("core.organizations.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("identity.users.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    to_address: Mapped[str] = mapped_column(String(320), nullable=False)
    subject: Mapped[str] = mapped_column(String(300), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    body_encrypted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)
    source_delivery_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("integration.outbox_deliveries.id", ondelete="SET NULL")
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()


def enabled() -> bool:
    return get_settings().email_mode != "off"


def _clean_header(v: str) -> str:
    # Header injection: titles come from users. EmailMessage also refuses CR/LF,
    # but a failed send would only retry forever; strip instead.
    return " ".join(v.replace("\r", " ").replace("\n", " ").split())[:250]


def queue(
    db: Session,
    *,
    to: str,
    subject: str,
    body: str,
    kind: str,
    organization_id=None,
    user_id=None,
    source_delivery_id=None,
    sensitive: bool = False,
) -> None:
    mid = uuid.uuid4()
    stored = crypto.encrypt(body, f"email_messages:{mid}:body") if sensitive else body
    stmt = insert(EmailMessageRow).values(
        id=mid,
        organization_id=organization_id,
        user_id=user_id,
        kind=kind,
        to_address=to,
        subject=_clean_header(subject),
        body=stored,
        body_encrypted=sensitive,
        status="PENDING",
        attempts=0,
        next_attempt_at=datetime.now(UTC),
        source_delivery_id=source_delivery_id,
    )
    if source_delivery_id is not None:
        stmt = stmt.on_conflict_do_nothing(constraint="uq_email_messages_source")
    db.execute(stmt)


# ------------------------------------------------------------------ producers


def _accepts(db: Session, org_id: uuid.UUID, event_type: str) -> bool:
    return enabled()


def _consume(db: Session, event: outbox.OutboxEvent, delivery: outbox.OutboxDelivery) -> None:
    """Recipients are exactly the in-app notification recipients (module builders
    decide who may see what), restricted to active human members who did not
    opt out."""
    from app.core import notifications

    messages = notifications.build(db, event)
    if not messages:
        return
    rows = db.execute(
        select(User.id, User.email).where(
            User.id.in_({m.user_id for m in messages}),
            User.status == "ACTIVE",
            User.email_notifications.is_(True),
            User.id == Membership.user_id,
            Membership.organization_id == event.organization_id,
            Membership.status == "ACTIVE",
            Membership.kind == "MEMBER",
        )
    ).all()
    address = dict(rows)
    base = get_settings().public_web_url.rstrip("/")
    for m in messages:
        if m.user_id in address:
            body = (m.body + "\n\n" if m.body else "") + T(
                "Open OfficeFlow: {base}/\n\nYou receive this because of your OfficeFlow "
                "notification settings.",
                "Відкрити OfficeFlow: {base}/\n\nВи отримали цей лист відповідно до своїх "
                "налаштувань сповіщень в OfficeFlow.",
                base=base,
            ).render(m.locale)
            queue(
                db,
                to=address[m.user_id],
                subject=m.title,
                body=body,
                kind="NOTIFICATION",
                organization_id=event.organization_id,
                user_id=m.user_id,
                source_delivery_id=delivery.id,
            )


def subscribe(event_type: str) -> None:
    outbox.subscribe(CONSUMER, event_type)


outbox.register_consumer(outbox.Consumer(CONSUMER, _consume, accepts=_accepts))


def queue_invitation(
    db: Session,
    *,
    organization_id,
    organization_name: str,
    to: str,
    inviter_name: str,
    token: str,
    expires_at: datetime,
    locale: str | None = None,
) -> bool:
    if not enabled():
        return False
    link = f"{get_settings().public_web_url.rstrip('/')}/invite?token={token}"
    body = T(
        "{inviter} invited you to {organization} on OfficeFlow.\n\n"
        "Accept the invitation: {link}\n\n"
        "The link expires at {expires} UTC. If you did not expect this e-mail, ignore it.",
        "{inviter} запрошує вас до {organization} в OfficeFlow.\n\n"
        "Прийняти запрошення: {link}\n\n"
        "Посилання діє до {expires} UTC. Якщо ви не чекали на цей лист, проігноруйте його.",
        inviter=inviter_name,
        organization=organization_name,
        link=link,
        expires=f"{expires_at:%Y-%m-%d %H:%M}",
    )
    queue(
        db,
        to=to,
        subject=T(
            "Invitation to {organization} on OfficeFlow",
            "Запрошення до {organization} в OfficeFlow",
            organization=organization_name,
        ).render(locale),
        body=body.render(locale),
        kind="INVITATION",
        organization_id=organization_id,
        sensitive=True,
    )
    return True


def _user_locale(db: Session, user: User) -> str:
    """For account e-mails, which belong to no organization: the user's language,
    or the language of the first organization they are an active member of."""
    org = db.scalar(
        select(Organization.locale)
        .join(Membership, Membership.organization_id == Organization.id)
        .where(Membership.user_id == user.id, Membership.status == "ACTIVE")
        .order_by(Membership.created_at)
        .limit(1)
    )
    return resolve(user.locale, org)


def _queue_account(db: Session, user: User, subject: T, body: T, *, sensitive: bool) -> None:
    locale = _user_locale(db, user)
    queue(
        db,
        to=user.email,
        subject=render(subject, locale),
        body=render(body, locale),
        kind="PASSWORD",
        user_id=user.id,
        sensitive=sensitive,
    )


def queue_password_reset(db: Session, user: User, *, token: str, expires_at: datetime) -> None:
    # In the fragment: it is never sent to a server, so it stays out of access logs.
    link = f"{get_settings().public_web_url.rstrip('/')}/reset-password#token={token}"
    _queue_account(
        db,
        user,
        T("Reset your OfficeFlow password", "Скидання пароля OfficeFlow"),
        T(
            "Somebody asked to reset the password of your OfficeFlow account.\n\n"
            "Choose a new password: {link}\n\n"
            "The link works once and expires at {expires} UTC. If this was not you, "
            "ignore this e-mail; your password stays the same.",
            "Хтось попросив скинути пароль вашого облікового запису OfficeFlow.\n\n"
            "Задати новий пароль: {link}\n\n"
            "Посилання одноразове й діє до {expires} UTC. Якщо це були не ви, "
            "проігноруйте цей лист: пароль не зміниться.",
            link=link,
            expires=f"{expires_at:%Y-%m-%d %H:%M}",
        ),
        sensitive=True,
    )


def queue_password_changed(db: Session, user: User) -> None:
    if not enabled():
        return
    _queue_account(
        db,
        user,
        T("Your OfficeFlow password was changed", "Пароль OfficeFlow змінено"),
        T(
            "The password of your OfficeFlow account was changed and your other sessions "
            "were signed out. If this was not you, reset the password right away: {link}",
            "Пароль вашого облікового запису OfficeFlow змінено, інші сеанси завершено. "
            "Якщо це були не ви, негайно скиньте пароль: {link}",
            link=f"{get_settings().public_web_url.rstrip('/')}/forgot-password",
        ),
        sensitive=False,
    )


def queue_telegram_linked(db: Session, user: User) -> None:
    if not enabled():
        return
    _queue_account(
        db,
        user,
        T("Telegram was linked to your OfficeFlow account", "До OfficeFlow підключено Telegram"),
        T(
            "A Telegram account was linked to your OfficeFlow account and can sign in to it. "
            "If this was not you, reset the password right away; this also removes the "
            "Telegram account: {link}",
            "До вашого облікового запису OfficeFlow підключено Telegram, з якого тепер можна "
            "входити. Якщо це були не ви, негайно скиньте пароль; це також відключить "
            "Telegram: {link}",
            link=f"{get_settings().public_web_url.rstrip('/')}/forgot-password",
        ),
        sensitive=False,
    )


# ------------------------------------------------------------------ sender

# Test hook: callable(host, port, timeout, security) -> smtplib.SMTP-like object.
SMTP_FACTORY: Any = None


def _connect():
    s = get_settings()
    if SMTP_FACTORY is not None:
        return SMTP_FACTORY(s.smtp_host, s.smtp_port, s.smtp_timeout_seconds, s.smtp_security)
    ctx = ssl.create_default_context()
    if s.smtp_security == "ssl":
        conn = smtplib.SMTP_SSL(
            s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_seconds, context=ctx
        )
    else:
        conn = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_seconds)
        if s.smtp_security == "starttls":
            conn.starttls(context=ctx)
    if s.smtp_username and s.smtp_password:
        conn.login(s.smtp_username, s.smtp_password.get_secret_value())
    return conn


def _build(m: EmailMessageRow) -> EmailMessage:
    s = get_settings()
    body = crypto.decrypt(m.body, f"email_messages:{m.id}:body") if m.body_encrypted else m.body
    msg = EmailMessage()
    name, addr = parseaddr(s.email_from)
    user, _, domain = addr.partition("@")
    msg["From"] = Address(name, user, domain)
    msg["To"] = m.to_address
    msg["Subject"] = m.subject
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(idstring=m.id.hex, domain=domain or None)
    msg["Auto-Submitted"] = "auto-generated"  # RFC 3834: no auto-replies
    msg.set_content(body)
    return msg


def _classify(exc: Exception) -> str:
    """retry | dead"""
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "dead"
    code = getattr(exc, "smtp_code", None)
    if isinstance(code, int) and 500 <= code < 600:
        return "dead"
    return "retry"  # 4xx, disconnects, timeouts, DNS: transient


def send_due(
    session_factory: sessionmaker, *, limit: int = 20, now: datetime | None = None
) -> dict[str, int]:
    stats = {"sent": 0, "retried": 0, "dead": 0}
    if not enabled():
        return stats
    mode = get_settings().email_mode
    conn = None
    try:
        for _ in range(limit):
            with session_factory() as db:
                current = now or datetime.now(UTC)
                m = db.scalar(
                    select(EmailMessageRow)
                    .where(
                        EmailMessageRow.status == "PENDING",
                        EmailMessageRow.next_attempt_at <= current,
                    )
                    .order_by(EmailMessageRow.next_attempt_at)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
                if m is None:
                    break
                m.attempts += 1
                error, outcome = None, "sent"
                try:
                    msg = _build(m)
                    if mode == "console":
                        log.info("email (console mode) to=%s subject=%r", m.to_address, m.subject)
                    else:
                        if conn is None:
                            conn = _connect()
                        conn.send_message(msg)
                except Exception as exc:  # noqa: BLE001 - classified and recorded
                    error = f"{type(exc).__name__}: {getattr(exc, 'smtp_code', '')}".strip()
                    outcome = _classify(exc)
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:  # noqa: BLE001, S110 - already failing
                            pass
                        conn = None
                m.last_error = error
                if outcome == "sent":
                    m.status, m.sent_at = "SENT", current
                    if m.body_encrypted:
                        m.body, m.body_encrypted = REDACTED, False
                    stats["sent"] += 1
                elif outcome == "retry" and m.attempts < MAX_ATTEMPTS:
                    m.next_attempt_at = current + outbox.backoff(m.attempts)
                    stats["retried"] += 1
                else:
                    m.status = "DEAD"
                    if m.body_encrypted:
                        m.body, m.body_encrypted = REDACTED, False
                    stats["dead"] += 1
                db.commit()
    finally:
        if conn is not None:
            try:
                conn.quit()
            except Exception:  # noqa: BLE001, S110 - best effort
                pass
    return stats


def suppress_pending_for_user(db: Session, organization_id: uuid.UUID, user_id: uuid.UUID) -> int:
    """Suppress queued PENDING emails for a deactivated member in an organization."""
    rows = db.scalars(
        select(EmailMessageRow)
        .where(
            EmailMessageRow.organization_id == organization_id,
            EmailMessageRow.user_id == user_id,
            EmailMessageRow.status == "PENDING",
        )
        .with_for_update()
    ).all()
    for m in rows:
        m.status = "SUPPRESSED"
        if m.body_encrypted:
            m.body, m.body_encrypted = REDACTED, False
    return len(rows)


def reencrypt_pending(db: Session, batch_size: int) -> int:
    """Re-encrypt PENDING sensitive emails under the active keyring kid."""
    kid = crypto.active_kid()
    if kid is None:
        return 0
    current = f"{crypto.PREFIX}{kid}:%"
    rows = db.scalars(
        select(EmailMessageRow)
        .where(
            EmailMessageRow.status == "PENDING",
            EmailMessageRow.body_encrypted.is_(True),
            ~EmailMessageRow.body.like(current),
        )
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    ).all()
    changed = 0
    for m in rows:
        aad = f"email_messages:{m.id}:body"
        if crypto.needs_reencrypt(m.body):
            m.body = crypto.encrypt(crypto.decrypt(m.body, aad), aad)
            changed += 1
    return changed


def cleanup(db: Session, now: datetime) -> dict:
    s = get_settings()
    ids = (
        select(EmailMessageRow.id)
        .where(
            EmailMessageRow.status != "PENDING",
            EmailMessageRow.created_at < now - timedelta(days=s.outbox_retention_days),
        )
        .limit(s.job_batch_size)
    )
    n = int(
        getattr(
            db.execute(
                delete(EmailMessageRow).where(EmailMessageRow.id.in_(ids.scalar_subquery()))
            ),
            "rowcount",
            0,
        )
        or 0
    )
    return {"email_messages": n}
