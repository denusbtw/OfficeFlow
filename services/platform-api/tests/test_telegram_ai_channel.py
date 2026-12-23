"""Native AI worker contract tests, never call Telegram or a deployed AI service."""

import uuid
from dataclasses import replace

import pytest

from app.core import telegram_ai_channel as app
from tests.test_telegram import tg as tg


def binding():
    return app.PrivateBinding(uuid.uuid4(), 7, 7, "private", 1, "en")


def scope():
    user, org = uuid.uuid4(), uuid.uuid4()
    data = {"user_id": str(user), "organization_id": str(org), "roles": ["employee"]}
    return data, app.AccessFingerprint(user, org, app._fingerprint(data))


def test_config_disabled_and_private_binding(monkeypatch):
    monkeypatch.delenv("OFFICEFLOW_TELEGRAM_AI_SECRET", raising=False)
    monkeypatch.delenv("OFFICEFLOW_TELEGRAM_AI_BASE_URL", raising=False)
    with pytest.raises(app.PrivateAiUnavailable):
        app.prepare_private(binding(), "Question")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_SECRET", "x" * 40)
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_BASE_URL", "http://ai-agent:8100")
    for b in (
        replace(binding(), chat_type="group"),
        replace(binding(), chat_id=8),
        replace(binding(), telegram_user_id=-8),
        replace(binding(), update_id=-1),
    ):
        with pytest.raises(app.PrivateAiUnavailable):
            app.prepare_private(b, "Question")


def test_two_stage_adapter_and_fresh_guard(monkeypatch):
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_SECRET", "x" * 40)
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_BASE_URL", "http://ai-agent:8100")
    data, fp = scope()
    fresh = [fp]
    calls = []
    receipt = uuid.uuid4()
    monkeypatch.setattr(app, "_resolve", lambda _binding: (data, fresh[0]))

    def post(_config, op, _binding, _access, payload):
        calls.append((op, payload))
        if op == "read":
            return {"status": "answered", "receipt": str(receipt), "read_only": True}
        return {"text": "Grounded answer for test", "read_only": True}

    monkeypatch.setattr(app, "_post", post)
    prepared = app.prepare_private(binding(), "Question")
    assert not hasattr(prepared, "text") and prepared.receipt == receipt
    assert calls == [("read", {"question": "Question"})]
    reply = app.consume_private(prepared)
    assert reply.text == "Grounded answer for test"
    assert calls[-1] == ("deliver", {"receipt": str(receipt)})
    assert app.still_authorized(reply)
    fresh[0] = replace(fp, sha256="different")
    assert not app.still_authorized(reply)
    with pytest.raises(app.PrivateAiUnavailable):
        app.consume_private(prepared)
    assert len(calls) == 2


def test_scope_change_after_receipt_consume_discards_text(monkeypatch):
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_SECRET", "x" * 40)
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_BASE_URL", "http://ai-agent:8100")
    data, fp = scope()
    prepared = app.NativeReceipt(binding(), fp, uuid.uuid4())
    fresh = iter([fp, replace(fp, sha256="different")])
    monkeypatch.setattr(app, "_resolve", lambda _binding: (data, next(fresh)))
    monkeypatch.setattr(
        app, "_post", lambda *_args: {"text": "Confidential test answer", "read_only": True}
    )
    with pytest.raises(app.PrivateAiUnavailable) as err:
        app.consume_private(prepared)
    assert "Confidential" not in str(err.value)


def test_real_link_resolution_and_unlink_fail_closed(admin, tg):
    from sqlalchemy import select

    from app.core.db import session_factory
    from app.core.telegram import TelegramAccount
    from tests.test_telegram import link

    # Framework fixture performs the normal synthetic private link + browser confirmation;
    # Telegram is in mock mode, all data is in the fresh test database.
    link(admin, 7711)
    with session_factory()() as db:
        acc = db.scalar(select(TelegramAccount).where(TelegramAccount.telegram_user_id == 7711))
        assert acc is not None
        b = app.PrivateBinding(acc.id, 7711, 7711, "private", 1, "en")
        expected_user = acc.user_id
    claims, fp = app._resolve(b)
    assert fp.user_id == expected_user
    assert claims["is_token"] is False and claims["membership_kind"] == "MEMBER"
    assert claims["user_id"] == str(expected_user)
    assert claims["organization_id"] == str(fp.organization_id)
    assert any(r["role"] == "org_admin" for r in claims["roles"])
    with pytest.raises(app.PrivateAiUnavailable):
        app._resolve(replace(b, account_id=uuid.uuid4()))
    assert admin.delete("me/telegram", org=None).status_code == 204
    with pytest.raises(app.PrivateAiUnavailable):
        app._resolve(b)
