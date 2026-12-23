"""Postgres, real linked user, event service + audit. AI decision transport is a test boundary."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.channels import telegram_rsvp_grant as g
from app.core import telegram
from app.core.db import session_factory
from app.core.models import AuditEvent
from app.modules.events.models import Event, EventParticipant
from tests.conftest import add_member
from tests.test_telegram import _published, link, tg  # noqa: F401

TG = 45441
MID = 2785


@pytest.fixture
def stage(admin, tg):  # noqa: F811
    actor = add_member(admin)
    link(actor, TG)
    ev = _published(admin, [actor], title="Synthetic RSVP")
    with session_factory().begin() as db:
        acc = db.scalar(
            select(telegram.TelegramAccount).where(telegram.TelegramAccount.telegram_user_id == TG)
        )
        event = db.get(Event, uuid.UUID(ev["id"]))
        person = db.scalar(
            select(EventParticipant).where(
                EventParticipant.event_id == event.id, EventParticipant.user_id == acc.user_id
            )
        )
        a = g.BoundAction(
            uuid.uuid4(),
            acc.id,
            event.organization_id,
            acc.user_id,
            event.id,
            event.version,
            g._participant_revision(person),
            "ACCEPTED",
            datetime.now(UTC) + timedelta(minutes=3),
        )
        card = g.create(db, tg_id=TG, action=a, locale="uk")
        assert card is not None
    return card


def send(card):
    with session_factory().begin() as db:
        assert g.presented(db, card, chat_id=TG, message_id=MID)


def click(card, button=0, *, tid=TG, msg=MID, mode="private", receipt=None):
    payload = {
        "from": {"id": tid, "is_bot": False},
        "message": {"message_id": msg, "chat": {"type": mode, "id": tid}},
        "data": card.markup["inline_keyboard"][0][button]["callback_data"],
    }

    def synthetic_decision(a, d):
        assert a == card.action
        return g.DecisionReceipt(a.action_id, a.digest, a.account_id, d)

    with session_factory().begin() as db:
        return g.decide(db, callback=payload, confirm_at_ai=receipt or synthetic_decision)


def observed(card):
    with session_factory()() as db:
        p = db.scalar(
            select(EventParticipant).where(
                EventParticipant.event_id == card.action.event_id,
                EventParticipant.user_id == card.action.user_id,
            )
        )
        audits = db.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.action == "event.rsvp", AuditEvent.entity_id == str(card.action.event_id)
            )
        )
        return p.rsvp_status, audits


def test_single_personal_rsvp_exact_domain_and_replay(stage):
    card = stage
    assert click(card) == "ignored"
    send(card)
    assert click(card, mode="supergroup") == "ignored"
    assert click(card, tid=TG + 1) == "ignored"
    assert click(card, msg=MID + 1) == "ignored"
    assert (
        click(card, receipt=lambda a, d: g.DecisionReceipt(a.action_id, "0" * 64, a.account_id, d))
        == "not_confirmed"
    )
    assert observed(card)[1] == 0
    assert click(card) == "executed"
    assert observed(card) == ("ACCEPTED", 1)
    assert click(card) == "ignored" and click(card, 1) == "ignored"
    assert observed(card) == ("ACCEPTED", 1)


def test_cancel_no_effect_and_opposite_click_rejected(stage):
    send(stage)
    before = observed(stage)
    assert click(stage, 1) == "cancelled" and click(stage) == "ignored"
    assert observed(stage) == before


@pytest.mark.parametrize("change", ["expired", "event_version", "participant_version"])
def test_stale_no_effect(stage, change):
    send(stage)
    with session_factory().begin() as db:
        if change == "expired":
            db.get(g.RsvpGrant, stage.action.action_id).expires_at = datetime.now(UTC) - timedelta(
                seconds=1
            )
        elif change == "event_version":
            db.get(Event, stage.action.event_id).title = "Updated synthetic title"
        else:
            person = db.scalar(
                select(EventParticipant).where(
                    EventParticipant.event_id == stage.action.event_id,
                    EventParticipant.user_id == stage.action.user_id,
                )
            )
            person.rsvp_status = "TENTATIVE"
    before = observed(stage)
    assert click(stage, receipt=lambda *_: pytest.fail("stale intent reached AI")) == "stale"
    assert observed(stage) == before


def test_racing_confirm_and_cancel_only_one_terminal_outcome(stage):
    from concurrent.futures import ThreadPoolExecutor

    send(stage)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(click, stage, i) for i in (0, 1)]
        results = [future.result(timeout=10) for future in jobs]
    assert sorted(results) in (["executed", "ignored"], ["cancelled", "ignored"])
    assert observed(stage)[1] == int("executed" in results)


def test_unlinked_person_cannot_confirm_old_card(stage):
    send(stage)
    with session_factory().begin() as db:
        db.delete(db.get(telegram.TelegramAccount, stage.action.account_id))
    before = observed(stage)
    assert (
        click(stage, receipt=lambda *_: pytest.fail("unlinked confirmation reached AI"))
        == "ignored"
    )
    assert observed(stage) == before
