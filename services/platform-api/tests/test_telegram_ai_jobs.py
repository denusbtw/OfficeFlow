"""Synthetic private AI job lifecycle on actual isolated PostgreSQL; no Telegram network."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from sqlalchemy import func, select

from app.core import crypto, telegram
from app.core import telegram_ai_channel as channel
from app.core import telegram_ai_jobs as jobs
from app.core.db import session_factory
from tests.test_telegram import _private, _update, link, tg  # noqa: F401

pytestmark = pytest.mark.usefixtures("tg")
Q = "What is our synthetic lunch allowance?"
A = "Only synthetic answers belong in this test [S1]."


@pytest.fixture
def linked(admin, monkeypatch):
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_ENABLED", "true")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_BASE_URL", "http://ai-agent:8100")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_SECRET", "x" * 48)
    link(admin, 74589)
    return admin


def enqueue(key, *, question=Q, tg_id=74589, mode="private"):
    with session_factory().begin() as db:
        if db.get(telegram.TelegramUpdate, key) is None:
            db.add(telegram.TelegramUpdate(update_id=key))
            db.flush()
        return jobs.enqueue_private_question(
            db,
            update_id=key,
            chat={"type": mode, "id": tg_id},
            sender={"id": tg_id, "is_bot": False, "language_code": "en"},
            question=question,
        )


def row(key):
    with session_factory()() as db:
        return db.get(jobs.PrivateQuestionJob, key)


def mock_post(monkeypatch):
    calls = []
    receipt = uuid.uuid4()

    def post(_config, op, _binding, _access, data):
        calls.append(op)
        if op == "read":
            assert data == {"question": Q}
            return {"status": "answered", "receipt": str(receipt), "read_only": True}
        assert data == {"receipt": str(receipt)}
        return {"text": A, "read_only": True}

    monkeypatch.setattr(channel, "_post", post)
    return calls


def test_durable_private_work_and_no_answer_in_general_queue(linked, monkeypatch):
    calls = mock_post(monkeypatch)
    assert enqueue(820001) == "private_ai_queued"
    pending = row(820001)
    assert pending.status == "PENDING" and pending.encrypted_question.startswith(crypto.PREFIX)
    assert Q not in pending.encrypted_question
    assert enqueue(820001) == "duplicate"
    assert enqueue(820002) == "private_ai_busy"
    assert jobs.process_one(session_factory()) == "mock_sent"
    assert jobs.process_one(session_factory()) == "idle"
    final = row(820001)
    assert final.status == "MOCK_SENT" and final.encrypted_question is None and final.finished_at
    assert calls == ["read", "deliver"]
    with session_factory()() as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(telegram.TelegramMessage)
                .where(telegram.TelegramMessage.text == A)
            )
            == 0
        )


def test_admission_requires_private_verified_link_and_config(linked, monkeypatch):
    assert enqueue(820003, mode="group") == "ignored"
    assert enqueue(820004, tg_id=74590) == "private_ai_link_required"
    assert enqueue(820005, question="  ") == "private_ai_invalid"
    with session_factory()() as db:
        assert (
            jobs.enqueue_private_question(
                db,
                update_id=888888,
                chat={"type": "private", "id": 74589},
                sender={"id": 74589},
                question=Q,
            )
            == "ignored"
        )
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_ENABLED", "false")
    assert enqueue(820006) == "private_ai_disabled"
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_ENABLED", "true")
    monkeypatch.setattr(crypto, "active_kid", lambda: None)
    assert enqueue(820007) == "private_ai_disabled"


def test_expiry_and_scope_change_before_delivery(linked, monkeypatch):
    calls = mock_post(monkeypatch)
    assert enqueue(820008) == "private_ai_queued"
    with session_factory().begin() as db:
        db.get(jobs.PrivateQuestionJob, 820008).expires_at = datetime.now(UTC) - timedelta(
            seconds=1
        )
    assert jobs.process_one(session_factory()) == "idle"
    assert row(820008).status == "SUPPRESSED" and row(820008).encrypted_question is None
    assert not calls
    assert enqueue(820009) == "private_ai_queued"
    monkeypatch.setattr(channel, "still_authorized", lambda _: False)
    monkeypatch.setattr(jobs, "_send_once", lambda _: pytest.fail("Unexpected send"))
    assert jobs.process_one(session_factory()) == "suppressed"
    assert row(820009).status == "SUPPRESSED" and row(820009).encrypted_question is None
    assert calls == ["read", "deliver"]


def test_one_claim_no_repeat_after_ambiguous_result(linked, monkeypatch):
    mock_post(monkeypatch)
    assert enqueue(820010) == "private_ai_queued"
    entered, release = Event(), Event()
    delivered = []

    def send(delivery):
        assert delivery.text == A
        delivered.append(1)
        entered.set()
        assert release.wait(10)
        raise TimeoutError("synthetic transport outcome unavailable")

    monkeypatch.setattr(jobs, "_send_once", send)
    with ThreadPoolExecutor(max_workers=1) as pool:
        one = pool.submit(jobs.process_one, session_factory())
        try:
            assert entered.wait(10)
            assert row(820010).status == "SENDING" and row(820010).encrypted_question is None
            assert jobs.process_one(session_factory()) == "idle"
        finally:
            release.set()
        assert one.result(timeout=10) == "uncertain"
    assert jobs.process_one(session_factory()) == "idle"
    assert len(delivered) == 1 and row(820010).status == "UNCERTAIN"


def test_unlink_before_claim_removes_pending_question(linked, monkeypatch):
    calls = mock_post(monkeypatch)
    assert enqueue(820011) == "private_ai_queued"
    assert linked.delete("me/telegram", org=None).status_code == 204
    assert row(820011) is None
    assert jobs.process_one(session_factory()) == "idle" and not calls


def test_utmost_one_inference_per_job_wipes_orphan_and_retains_no_body(linked):
    assert enqueue(820012) == "private_ai_queued"
    claim = jobs._claim(session_factory())
    assert claim is not None and row(820012).status == "RUNNING"
    assert row(820012).encrypted_question is None
    with session_factory().begin() as db:
        db.get(jobs.PrivateQuestionJob, 820012).claimed_at = datetime.now(UTC) - timedelta(
            minutes=9
        )
    assert jobs.process_one(session_factory()) == "idle"
    assert row(820012).status == "SUPPRESSED"
    with session_factory().begin() as db:
        db.get(jobs.PrivateQuestionJob, 820012).finished_at = datetime.now(UTC) - timedelta(days=2)
    assert jobs.process_one(session_factory()) == "idle" and row(820012) is None


def test_verified_webhook_enqueues_private_question_only(linked, monkeypatch):
    mock_post(monkeypatch)
    assert _update(linked, _private(74589, "/ai")).json()["outcome"] == "native_ai_ready"
    assert _update(linked, _private(74589, Q)).json()["outcome"] == "private_ai_queued"
    with session_factory()() as db:
        queued = db.scalars(
            select(jobs.PrivateQuestionJob).where(
                jobs.PrivateQuestionJob.account_id.is_not(None),
                jobs.PrivateQuestionJob.status == "PENDING",
            )
        ).all()
        assert len(queued) == 1 and queued[0].encrypted_question.startswith(crypto.PREFIX)
    assert jobs.process_one(session_factory()) == "mock_sent"
