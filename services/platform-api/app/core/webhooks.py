"""Outbound webhooks (ADR-0010): tenant-configured HTTPS endpoints receive the
organization's business events, signed per the Standard Webhooks scheme.

Pipeline:
  outbox event --(consumer "webhooks.fanout", same DB)--> one webhook_deliveries row
  per matching active subscription --(send_due, in the worker)--> HTTP POST.

Each endpoint has its own delivery rows, retries and DEAD state, so one broken
endpoint never blocks another or the in-app notifications.

Payloads are thin (ids + reason), the same as the outbox payload: receivers fetch
details through the API. No personal data is pushed to third parties by default.
"""

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import SplitResult, urlsplit

import httpx
from cryptography.exceptions import InvalidTag
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.core import crypto, outbox
from app.core.config import get_settings
from app.core.db import Base, created_at_col, uuid_pk
from app.core.domain_events import MEMBER_DEACTIVATED
from app.core.errors import UnprocessableEntity

log = logging.getLogger("officeflow.webhooks")

FANOUT_CONSUMER = "webhooks.fanout"
PING = "webhook.ping"
MAX_SUBSCRIPTIONS_PER_ORG = 10
MAX_ATTEMPTS = 8
SECRET_PREFIX = "whsec_"  # noqa: S105 - format prefix, not a secret
PREVIOUS_SECRET_GRACE = timedelta(hours=24)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")


class WebhookSubscription(Base):
    __tablename__ = "webhook_subscriptions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_webhook_subscriptions_org_id"),
        {"schema": "integration"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False, index=True
    )
    url: Mapped[str] = mapped_column(String(2000), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    event_types: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # AES-GCM encrypted (app.core.crypto, ADR-0012); read via plain_secret().
    secret: Mapped[str] = mapped_column(String(300), nullable=False)
    previous_secret: Mapped[str | None] = mapped_column(String(300))
    previous_secret_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column()
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "subscription_id"],
            [
                "integration.webhook_subscriptions.organization_id",
                "integration.webhook_subscriptions.id",
            ],
            name="fk_webhook_deliveries_subscription",
            ondelete="CASCADE",
        ),
        # message_id = outbox event id (or a fresh id for pings): the receiver's
        # de-duplication key, and ours.
        UniqueConstraint("subscription_id", "message_id", name="uq_webhook_deliveries_message"),
        CheckConstraint("status IN ('PENDING','DELIVERED','DEAD')", name="status"),
        Index("ix_webhook_deliveries_due", "status", "next_attempt_at"),
        Index("ix_webhook_deliveries_sub_created", "subscription_id", "created_at"),
        {"schema": "integration"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    subscription_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    message_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    # Envelope snapshot: outbox rows may be removed by retention before we send.
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_status_code: Mapped[int | None] = mapped_column(Integer)
    last_error: Mapped[str | None] = mapped_column(Text)
    last_duration_ms: Mapped[int | None] = mapped_column(Integer)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()


# ------------------------------------------------------------------ event catalog


def event_catalog() -> list[str]:
    from app.core import modules

    types = {MEMBER_DEACTIVATED} | {t for s in modules.registered() for t in s.events.emits}
    return sorted(types)


# ------------------------------------------------------------------ secrets / signing


def new_secret() -> str:
    return SECRET_PREFIX + base64.b64encode(secrets.token_bytes(32)).decode()


def _aad(sub: "WebhookSubscription", field: str) -> str:
    return f"webhook_subscriptions:{sub.id}:{field}"


def plain_secret(sub: "WebhookSubscription") -> str:
    return crypto.decrypt(sub.secret, _aad(sub, "secret"))


def plain_previous_secret(sub: "WebhookSubscription") -> str | None:
    if sub.previous_secret is None:
        return None
    return crypto.decrypt(sub.previous_secret, _aad(sub, "previous_secret"))


def set_secret(sub: "WebhookSubscription", plain: str) -> None:
    """New current secret; the old current one becomes `previous`."""
    sub.secret = crypto.encrypt(plain, _aad(sub, "secret"))


def reencrypt(sub: "WebhookSubscription") -> bool:
    changed = False
    if crypto.needs_reencrypt(sub.secret):
        sub.secret = crypto.encrypt(plain_secret(sub), _aad(sub, "secret"))
        changed = True
    if crypto.needs_reencrypt(sub.previous_secret):
        prev = plain_previous_secret(sub)
        if prev is not None:
            sub.previous_secret = crypto.encrypt(prev, _aad(sub, "previous_secret"))
            changed = True
    return changed


def sign(secret: str, msg_id: str, timestamp: int, body: bytes) -> str:
    key = base64.b64decode(secret.removeprefix(SECRET_PREFIX))
    content = f"{msg_id}.{timestamp}.".encode() + body
    return "v1," + base64.b64encode(hmac.new(key, content, hashlib.sha256).digest()).decode()


def signature_header(
    sub: WebhookSubscription, msg_id: str, timestamp: int, body: bytes, now: datetime
) -> str:
    """Space-separated signatures; during the rotation grace period the previous
    secret signs too, so receivers can switch keys without dropping messages."""
    sigs = [sign(plain_secret(sub), msg_id, timestamp, body)]
    if (
        sub.previous_secret
        and sub.previous_secret_expires_at
        and sub.previous_secret_expires_at > now
    ):
        prev = plain_previous_secret(sub)
        if prev is not None:
            sigs.append(sign(prev, msg_id, timestamp, body))
    return " ".join(sigs)


# ------------------------------------------------------------------ SSRF guard


def _resolve(host: str) -> list[str]:  # patched in tests
    return [str(ai[4][0]) for ai in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)]


def _is_public(addr: str) -> bool:
    ip = ipaddress.ip_address(addr.split("%", 1)[0])
    if ip.version == 6 and (ip in _NAT64 or ip in _IPV4_COMPATIBLE or ip.is_site_local):
        return False  # `is_global` calls these public, but they can lead to internal hosts
    return ip.is_global and not ip.is_multicast


def _split(url: str) -> SplitResult:
    try:
        parts = urlsplit(url)
        _ = parts.port
        (parts.hostname or "").encode("idna")
        httpx.URL(url)
    except (ValueError, httpx.InvalidURL):
        raise UnprocessableEntity("Webhook URL is malformed", code="webhook_url_invalid") from None
    return parts


def check_url(url: str) -> None:
    """Reject URLs that would let a tenant reach internal services (SSRF).

    Checked on create/update AND before every send (DNS can change); the send
    connects to the validated address (see `_pinned`).
    """
    settings = get_settings()
    parts = _split(url)
    if parts.scheme not in {"http", "https"}:
        raise UnprocessableEntity("Webhook URL must use https", code="webhook_url_scheme")
    if (
        parts.hostname
        and parts.port
        and not (parts.username or parts.password)
        and f"{parts.hostname}:{parts.port}" in settings.internal_webhook_targets()
    ):
        return  # operator-declared internal integration runtime (e.g. n8n), ADR-0016
    if parts.scheme != "https" and not (parts.scheme == "http" and settings.webhook_allow_http):
        raise UnprocessableEntity("Webhook URL must use https", code="webhook_url_scheme")
    if not parts.hostname or parts.username or parts.password:
        raise UnprocessableEntity(
            "Webhook URL must have a host and no credentials", code="webhook_url_invalid"
        )
    if settings.webhook_allow_private_networks:
        return
    try:
        addrs = _resolve(parts.hostname)
    except OSError:
        raise UnprocessableEntity(
            "Webhook host does not resolve", code="webhook_url_unresolvable"
        ) from None
    if not all(_is_public(a) for a in addrs):
        raise UnprocessableEntity(
            "Webhook URL points to a non-public address", code="webhook_url_forbidden"
        )


# ------------------------------------------------------------------ fan-out (outbox consumer)


def envelope(ev: outbox.OutboxEvent) -> dict[str, Any]:
    return {
        "id": str(ev.id),
        "type": ev.event_type,
        "organization_id": str(ev.organization_id),
        "created_at": ev.created_at.isoformat(),
        "payload_version": ev.payload_version,
        "data": ev.payload,
    }


def fanout(db: Session, ev: outbox.OutboxEvent, _delivery: outbox.OutboxDelivery) -> None:
    subs = db.scalars(
        select(WebhookSubscription).where(
            WebhookSubscription.organization_id == ev.organization_id,
            WebhookSubscription.active.is_(True),
        )
    )
    body = envelope(ev)
    now = datetime.now(UTC)
    for sub in subs:
        if ev.event_type not in sub.event_types:
            continue
        # Idempotent: a replayed outbox delivery does not duplicate webhook rows.
        db.execute(
            insert(WebhookDelivery)
            .values(
                id=uuid.uuid4(),
                organization_id=sub.organization_id,
                subscription_id=sub.id,
                message_id=ev.id,
                event_type=ev.event_type,
                body=body,
                status="PENDING",
                attempts=0,
                next_attempt_at=now,
            )
            .on_conflict_do_nothing(constraint="uq_webhook_deliveries_message")
        )


def has_subscribers(db: Session, organization_id: uuid.UUID, event_type: str) -> bool:
    return (
        db.scalar(
            select(
                select(WebhookSubscription.id)
                .where(
                    WebhookSubscription.organization_id == organization_id,
                    WebhookSubscription.active.is_(True),
                    WebhookSubscription.event_types.contains([event_type]),
                )
                .exists()
            )
        )
        is True
    )


def subscribe_all_business_events() -> None:
    for t in event_catalog():
        outbox.subscribe(FANOUT_CONSUMER, t)


def register() -> None:
    outbox.register_consumer(outbox.Consumer(FANOUT_CONSUMER, fanout, accepts=has_subscribers))
    subscribe_all_business_events()


# ------------------------------------------------------------------ sender (worker)

# Load HTTPX's usual verified CA configuration once at process startup. On Windows
# trust-store loading alone can exceed a short delivery deadline. Restart the worker
# after changing its CA configuration. Clients, cookies and connections remain per send.
_TLS_CONTEXT = httpx.create_ssl_context()
_transport: httpx.AsyncBaseTransport | None = None  # tests inject httpx.MockTransport


async def _post(url: str, **request: Any) -> int:
    """The status code. The timeout covers the whole attempt (httpx counts it per read)
    and the body is not read, so a receiver cannot hold the worker."""
    seconds = get_settings().webhook_timeout_seconds
    async with (
        asyncio.timeout(seconds),
        httpx.AsyncClient(
            verify=_TLS_CONTEXT, timeout=seconds, follow_redirects=False, transport=_transport
        ) as client,
        client.stream("POST", url, **request) as response,
    ):
        return response.status_code


def _pinned(url: str) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Resolve once, validate that answer, and connect to exactly that address, so a
    DNS answer cannot change between the SSRF check and the connection."""
    check_url(url)
    settings = get_settings()
    parts = urlsplit(url)
    if settings.webhook_allow_private_networks or (
        f"{parts.hostname}:{parts.port}" in settings.internal_webhook_targets()
    ):
        return url, {}, {}
    host = parts.hostname or ""
    try:
        addr = _resolve(host)[0].split("%", 1)[0]
    except (OSError, IndexError):
        raise UnprocessableEntity(
            "Webhook host does not resolve", code="webhook_url_unresolvable"
        ) from None
    if not _is_public(addr):
        raise UnprocessableEntity(
            "Webhook URL points to a non-public address", code="webhook_url_forbidden"
        )
    netloc = f"[{addr}]" if ":" in addr else addr
    if parts.port:
        netloc += f":{parts.port}"
    return (
        parts._replace(netloc=netloc).geturl(),
        {"Host": parts.netloc},
        {"sni_hostname": host},
    )


def _attempt(
    sub: WebhookSubscription, d: WebhookDelivery, now: datetime
) -> tuple[int | None, str | None, int]:
    body = json.dumps(d.body, separators=(",", ":"), sort_keys=True).encode()
    ts = int(now.timestamp())
    try:
        signature = signature_header(sub, str(d.message_id), ts, body, now)
    except (ValueError, InvalidTag) as exc:  # e.g. its key left the keyring too early
        return None, f"secret unreadable: {type(exc).__name__}", 0
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "OfficeFlow-Webhooks/1",
        "webhook-id": str(d.message_id),
        "webhook-timestamp": str(ts),
        "webhook-signature": signature,
    }
    started = time.monotonic()
    try:
        url, extra_headers, extensions = _pinned(sub.url)
        status = asyncio.run(
            _post(url, content=body, headers={**headers, **extra_headers}, extensions=extensions)
        )
    except UnprocessableEntity as exc:
        return None, f"blocked: {exc.message}", 0
    except (httpx.HTTPError, TimeoutError) as exc:
        return None, f"{type(exc).__name__}: {exc}"[:2000], int((time.monotonic() - started) * 1000)
    ms = int((time.monotonic() - started) * 1000)
    return status, None if 200 <= status < 300 else f"HTTP {status}", ms


def _lease() -> timedelta:
    # Well beyond one attempt, so only a crashed worker's delivery is ever retried early.
    return timedelta(seconds=get_settings().webhook_timeout_seconds * 4 + 60)


def send_due(
    session_factory: sessionmaker, *, limit: int = 20, now: datetime | None = None
) -> dict[str, int]:
    """Send up to `limit` due deliveries. Each is claimed by pushing its due time past
    a lease and committing, so no lock or transaction is held during the HTTP call and
    parallel workers do not double-send."""
    stats = {"delivered": 0, "retried": 0, "dead": 0}
    unreachable: set[uuid.UUID] = set()
    for _ in range(limit):
        current = now or datetime.now(UTC)
        with session_factory() as db:
            d = db.scalar(
                select(WebhookDelivery)
                .where(
                    WebhookDelivery.status == "PENDING",
                    WebhookDelivery.next_attempt_at <= current,
                    WebhookDelivery.organization_id.not_in(unreachable),
                )
                .order_by(WebhookDelivery.next_attempt_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if d is None:
                break
            sub = db.get(WebhookSubscription, d.subscription_id)
            d.attempts += 1
            if sub is None or not sub.active:
                d.status, d.last_error = "DEAD", "subscription inactive"
                stats["dead"] += 1
                db.commit()
                continue
            d.next_attempt_at = current + _lease()
            db.flush()
            db.expunge_all()  # keep the loaded values usable after commit
            db.commit()
        code, error, ms = _attempt(sub, d, current)
        if code is None:  # the other organizations go first, until the next round
            unreachable.add(d.organization_id)
        with session_factory() as db:
            row = db.get(WebhookDelivery, d.id, with_for_update=True)
            # Gone, finished, or re-claimed after our lease ran out: leave it.
            if row is None or row.status != "PENDING" or row.attempts != d.attempts:
                continue
            row.last_status_code, row.last_error, row.last_duration_ms = code, error, ms
            if error is None:
                row.status, row.delivered_at = "DELIVERED", current
                stats["delivered"] += 1
            elif row.attempts >= MAX_ATTEMPTS:
                row.status = "DEAD"
                stats["dead"] += 1
                log.error("webhook delivery %s dead: %s", row.id, error)
            else:
                row.next_attempt_at = current + outbox.backoff(row.attempts)
                stats["retried"] += 1
            db.commit()
    return stats


def enqueue_ping(db: Session, sub: WebhookSubscription) -> WebhookDelivery:
    msg = uuid.uuid4()
    now = datetime.now(UTC)
    d = WebhookDelivery(
        organization_id=sub.organization_id,
        subscription_id=sub.id,
        message_id=msg,
        event_type=PING,
        body={
            "id": str(msg),
            "type": PING,
            "organization_id": str(sub.organization_id),
            "created_at": now.isoformat(),
            "payload_version": 1,
            "data": {"subscription_id": str(sub.id)},
        },
        status="PENDING",
        attempts=0,
        next_attempt_at=now,
    )
    db.add(d)
    db.flush()
    return d
