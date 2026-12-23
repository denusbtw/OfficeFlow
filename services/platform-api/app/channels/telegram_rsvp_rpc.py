"""Platform-only private RSVP orchestration. Explicit dispatcher registration is required."""

import hashlib
import hmac
import json
import os
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import delete, or_, select, update

from app.channels import telegram_rsvp_grant as grant
from app.core import telegram
from app.core import telegram_ai_channel as channel
from app.core.config import get_settings
from app.core.db import session_factory
from app.modules.events import service

DOMAIN = b"officeflow:telegram-private-rsvp:v1\n"


def configured() -> bool:
    return (
        os.getenv("OFFICEFLOW_TELEGRAM_RSVP_ENABLED", "").lower() == "true"
        and len(os.getenv("OFFICEFLOW_TELEGRAM_RSVP_SECRET", "").encode()) >= 32
    )


def _rpc(op: str, binding: channel.PrivateBinding, data: dict, *, expected=None):
    if not configured() or op not in {"suggest", "stage", "decide", "settle"}:
        raise channel.PrivateAiUnavailable("RSVP disabled")
    config = channel._config()  # fixed internal origin, no credentials or path in URL
    access, fp = channel._resolve(binding)
    if expected is not None and fp != expected:
        raise channel.PrivateAiUnavailable("Access changed")
    payload = {
        "issued_at": int(time.time()),
        "account_id": str(binding.account_id),
        "telegram_user_id": binding.telegram_user_id,
        "private_chat_id": binding.chat_id,
        "access": access,
        **data,
    }
    raw = json.dumps(payload, default=str, separators=(",", ":"), ensure_ascii=False).encode()
    if len(raw) > 32768:
        raise channel.PrivateAiUnavailable("RSVP unavailable")
    sig = hmac.new(
        os.environ["OFFICEFLOW_TELEGRAM_RSVP_SECRET"].encode(),
        DOMAIN + op.encode() + b"\n" + raw,
        hashlib.sha256,
    ).hexdigest()
    try:
        with httpx.Client(
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(60 if op == "suggest" else 3, connect=2),
        ) as client:
            res = client.post(
                config.base_url + "/internal/v1/telegram-rsvp/" + op,
                content=raw,
                headers={"Content-Type": "application/json", "X-OfficeFlow-RSVP-Signature": sig},
            )
        if res.status_code != 200 or len(res.content) > 2048:
            raise ValueError
        return res.json()
    except (httpx.HTTPError, ValueError):
        raise channel.PrivateAiUnavailable("RSVP unavailable") from None


def _wire(a):
    return {"kind": "telegram_private_rsvp_v1", **vars(a), "expires_at": a.expires_at.isoformat()}


def prepare_card(b: channel.PrivateBinding, question: str, expected: channel.AccessFingerprint):
    """Only the private worker calls this. Never hold DB locks during inference."""
    if not configured() or not question or len(question) > 600:
        return None
    _, fresh = channel._resolve(b)
    if fresh != expected:
        return None
    with session_factory().begin() as db:
        current = grant._ctx(db, b.telegram_user_id)
        if not current:
            return None
        acc, ctx = current
        if (acc.id, ctx.user_id, ctx.org_id) != (
            b.account_id,
            expected.user_id,
            expected.organization_id,
        ):
            return None
        now = datetime.now(UTC)
        events, _ = service.list_events(db, ctx, status="SCHEDULED", starts_from=now, limit=8)
        items = [
            (e.id, e.version, grant._snap(db, ctx, e), e.title, e.starts_at.isoformat())
            for e in events
            if "rsvp" in e.capabilities and (e.registration_deadline or e.starts_at) > now
        ]
    if not items:
        return None
    suggestion = _rpc(
        "suggest",
        b,
        {
            "question": {
                "question": question,
                "visible_events": [
                    {"title": title, "starts_at": start} for _, _, _, title, start in items
                ],
            }
        },
        expected=expected,
    ).get("selection")
    if not isinstance(suggestion, dict) or set(suggestion) != {"event_index", "choice"}:
        return None
    i = suggestion["event_index"]
    choice = suggestion["choice"]
    if (
        type(i) is not int
        or not 1 <= i <= len(items)
        or choice not in ("ACCEPTED", "DECLINED", "TENTATIVE")
    ):
        return None
    if channel._resolve(b)[1] != expected:
        return None
    event, version, pver, _, _ = items[i - 1]
    a = grant.BoundAction(
        uuid.uuid4(),
        b.account_id,
        expected.organization_id,
        expected.user_id,
        event,
        version,
        pver,
        choice,
        datetime.now(UTC) + timedelta(minutes=4),
    )
    if _rpc("stage", b, {"action": _wire(a)}, expected=expected).get("proposal_hash") != a.digest:
        return None
    with session_factory().begin() as db:
        from app.core.telegram_profile_grants import lock

        lock(db, b.telegram_user_id)
        if channel._resolve(b)[1] != expected:
            return None
        return grant.create(db, tg_id=b.telegram_user_id, action=a, locale=b.locale)


def handle_callback(db, callback, update_id: int):
    if not configured() or type(update_id) is not int or update_id < 0:
        return "ignored"
    event = db.get(telegram.TelegramUpdate, update_id)
    if not event or event.received_at < datetime.now(UTC) - timedelta(seconds=90):
        return "ignored"

    def authoritative(a, decision):
        tg = callback["from"]["id"]
        b = channel.PrivateBinding(a.account_id, tg, tg, "private", update_id, "uk")
        _, before = channel._resolve(b)
        if (before.organization_id, before.user_id) != (a.organization_id, a.user_id):
            raise channel.PrivateAiUnavailable("Access changed")
        out = _rpc("decide", b, {"action": _wire(a), "decision": decision}, expected=before)
        if channel._resolve(b)[1] != before:
            raise channel.PrivateAiUnavailable("Access changed")
        return grant.DecisionReceipt(
            uuid.UUID(out["action_id"]),
            out["proposal_hash"],
            uuid.UUID(out["actor_account_id"]),
            out["decision"],
        )

    return grant.decide(db, callback=callback, confirm_at_ai=authoritative)


def deliver_card(binding, question, expected, claim_deadline):
    """Dedicated worker after its durable no-retry barrier. No retry after an ambiguous send."""
    card = prepare_card(binding, question, expected)
    if (
        not card
        or channel._resolve(binding)[1] != expected
        or datetime.now(UTC) >= min(claim_deadline, card.action.expires_at)
    ):
        return "SUPPRESSED"
    if get_settings().telegram_mode != "live":
        # A mock send has no actual message ID to bind. Never invent one.
        return "SUPPRESSED"
    result = {}

    def inspect(response):
        response.read()
        try:
            m = response.json()["result"]
            if (
                response.status_code == 200
                and m["chat"]["type"] == "private"
                and m["chat"]["id"] == binding.chat_id
                and type(m["message_id"]) is int
            ):
                result["id"] = m["message_id"]
        except (ValueError, KeyError, TypeError):
            pass

    with session_factory().begin() as db:
        from app.core.telegram_profile_grants import lock

        lock(db, binding.telegram_user_id)
        if channel._resolve(binding)[1] != expected:
            return "SUPPRESSED"
        live = grant._ctx(db, binding.telegram_user_id)
        if (
            not live
            or live[0].id != binding.account_id
            or live[1].org_id != expected.organization_id
        ):
            return "SUPPRESSED"
        ev = service.get_visible(db, live[1], card.action.event_id, lock=True)
        if (
            ev.version != card.action.event_version
            or grant._snap(db, live[1], ev) != card.action.participant_revision
        ):
            return "SUPPRESSED"
        message = telegram.TelegramMessage(
            kind="REPLY", chat_id=binding.chat_id, text=card.text, reply_markup=card.markup
        )
        with httpx.Client(
            timeout=8.0,
            follow_redirects=False,
            trust_env=False,
            event_hooks={"response": [inspect]},
        ) as client:
            outcome, _, _ = telegram._send(client, message)
        if outcome != "sent" or not result:
            return "UNCERTAIN"
        ok = grant.presented(db, card, chat_id=binding.chat_id, message_id=result["id"])
    return "SENT" if ok else "UNCERTAIN"


def reconcile_one() -> bool:
    """Report committed local outcomes to the AI ledger without running domain operations."""
    if not configured():
        return False
    now = datetime.now(UTC)
    with session_factory().begin() as db:
        db.execute(
            update(grant.RsvpGrant)
            .where(
                grant.RsvpGrant.status.in_(("CREATED", "PRESENTED")),
                grant.RsvpGrant.expires_at <= now,
            )
            .values(status="STALE")
        )
        db.execute(
            delete(grant.RsvpGrant).where(grant.RsvpGrant.expires_at < now - timedelta(days=1))
        )
        row = db.scalar(
            select(grant.RsvpGrant)
            .where(
                grant.RsvpGrant.status.in_(("EXECUTED", "CANCELLED", "STALE")),
                grant.RsvpGrant.reported_at.is_(None),
                or_(
                    grant.RsvpGrant.next_report_at.is_(None), grant.RsvpGrant.next_report_at <= now
                ),
            )
            .order_by(grant.RsvpGrant.expires_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if not row:
            return False
        a = grant.BoundAction(
            row.action_id,
            row.account_id,
            row.organization_id,
            row.user_id,
            row.event_id,
            row.event_version,
            row.participant_revision,
            row.choice,
            row.expires_at,
        )
        acc = db.get(telegram.TelegramAccount, row.account_id)
        if not acc:
            return False
        b = channel.PrivateBinding(
            acc.id, acc.telegram_user_id, acc.telegram_user_id, "private", 0, "en"
        )
        row.next_report_at = now + timedelta(minutes=2)
        outcome = row.status
    receipt = _rpc("settle", b, {"action": _wire(a), "outcome": outcome})
    if receipt != {"action_id": str(a.action_id), "outcome": outcome}:
        return False
    with session_factory().begin() as db:
        db.execute(
            update(grant.RsvpGrant)
            .where(grant.RsvpGrant.action_id == a.action_id, grant.RsvpGrant.status == outcome)
            .values(reported_at=datetime.now(UTC))
        )
    return True
