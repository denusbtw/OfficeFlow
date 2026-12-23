"""Opt-in: real candidate AI peer + Ollama and Postgres; no real Telegram send or user."""

import os
import uuid

import pytest
from sqlalchemy import select

from app.channels import telegram_rsvp_grant as g
from app.channels import telegram_rsvp_rpc as rpc
from app.core import telegram
from app.core import telegram_ai_channel as channel
from app.core.db import session_factory
from app.modules.events.models import EventParticipant
from tests.conftest import add_member
from tests.test_telegram import _published, link, tg  # noqa: F401

pytestmark = pytest.mark.usefixtures("tg")


@pytest.mark.skipif(
    os.getenv("OFFICEFLOW_RSVP_TEST_READY") != "isolated-loopback",
    reason="requires disposable loopback AI peer",
)
def test_real_private_signed_service_to_ollama_to_domain_to_portal(admin, monkeypatch):
    actor = add_member(admin)
    tg_id = 52305
    link(actor, tg_id)
    ev = _published(admin, [actor], title="Synthetic safety training")
    _published(admin, [actor], title="Synthetic spring walk")
    with session_factory()() as db:
        account = db.scalar(
            select(telegram.TelegramAccount).where(
                telegram.TelegramAccount.telegram_user_id == tg_id
            )
        )
        b = channel.PrivateBinding(account.id, tg_id, tg_id, "private", 145604, "en")
    _, fp = channel._resolve(b)
    card = rpc.prepare_card(
        b, "I will attend the Synthetic safety training. Mark me as going to that event.", fp
    )
    assert card and str(card.action.event_id) == ev["id"] and card.action.choice == "ACCEPTED"
    with session_factory().begin() as db:
        # Test supplies simulated Bot API response; it does not claim Telegram delivery.
        assert g.presented(db, card, chat_id=tg_id, message_id=835)
    with session_factory().begin() as db:
        db.add(telegram.TelegramUpdate(update_id=145605))

    def click():
        cb = {
            "from": {"id": tg_id, "is_bot": False},
            "message": {"message_id": 835, "chat": {"id": tg_id, "type": "private"}},
            "data": card.markup["inline_keyboard"][0][0]["callback_data"],
        }
        with session_factory().begin() as db:
            return rpc.handle_callback(db, cb, 145605)

    assert click() == "executed" and click() == "ignored"
    with session_factory()() as db:
        assert (
            db.scalar(
                select(EventParticipant.rsvp_status).where(
                    EventParticipant.event_id == uuid.UUID(ev["id"]),
                    EventParticipant.user_id == uuid.UUID(actor.user_id),
                )
            )
            == "ACCEPTED"
        )
    assert rpc.reconcile_one() and not rpc.reconcile_one()
    rows = admin.get("events/" + ev["id"] + "/participants").json()["items"]
    assert any(
        str(r["user_id"]) == str(actor.user_id) and r["rsvp_status"] == "ACCEPTED" for r in rows
    )
