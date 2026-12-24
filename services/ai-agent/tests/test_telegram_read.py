"""Private channel regressions over isolated PostgreSQL and deterministic test providers."""

import copy
import hashlib
import hmac
import json
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select

from app.api import telegram_read
from app.config import get_settings
from app.db import get_sessionmaker
from app.evaluations.sandbox_platform import ALL_EMPLOYEE
from app.models import Action, Message, ToolCall
from tests.conftest import Api

# A fixed, synthetic fixture key; never a deployed credential.
TEST_KEY = "native-channel-test-only-not-a-real-secret"
DOMAIN = b"officeflow:telegram-private:v1\n"
QUESTION = "How much does the company pay for food at team events per person?"
POLICY = (
    "# Meal policy\nThe company pays for food at approved team events up to 300 UAH per person."
)


@pytest.fixture
def internal(app, monkeypatch):
    monkeypatch.setattr(get_settings(), "telegram_channel_secret", SecretStr(TEST_KEY))
    return TestClient(app, raise_server_exceptions=False)


def body(api, platform, *, account=None, update=1, question=QUESTION):
    return {
        "channel": "telegram_private",
        "operation": "read",
        "account_id": account or str(uuid.uuid4()),
        "chat_type": "private",
        "telegram_user_id": 101,
        "chat_id": 101,
        "update_id": update,
        "issued_at": int(time.time()),
        "locale": "en",
        "question": question,
        "access": copy.deepcopy(platform.sessions[api.token]),
    }


def req(client, payload, *, key=TEST_KEY, operation=None, extra_headers=None):
    op = operation or payload["operation"]
    raw = json.dumps(payload, separators=(",", ":")).encode()
    signature = hmac.new(
        key.encode(), DOMAIN + op.encode() + b"\n" + raw, hashlib.sha256
    ).hexdigest()
    return client.post(
        f"/internal/v1/telegram/{op}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-OfficeFlow-Telegram-Signature": signature,
            **(extra_headers or {}),
        },
    )


def receipt_payload(payload, receipt):
    return {
        **{k: v for k, v in payload.items() if k != "question"},
        "operation": "deliver",
        "receipt": receipt,
        "issued_at": int(time.time()),
    }


def test_disabled_and_invalid_signature_fail_closed(app, employee, platform, monkeypatch):
    monkeypatch.setattr(get_settings(), "telegram_channel_secret", None)
    client = TestClient(app, raise_server_exceptions=False)
    payload = body(employee, platform)
    assert req(client, payload).status_code == 404
    monkeypatch.setattr(get_settings(), "telegram_channel_secret", SecretStr(TEST_KEY))
    assert req(client, payload, key="incorrect-test-key").status_code == 401
    assert req(client, payload, extra_headers={"Authorization": "Bearer test"}).status_code == 401
    assert req(client, payload, extra_headers={"Cookie": "of_session=test"}).status_code == 401
    for change in (
        {"chat_type": "group"},
        {"chat_id": 102},
        {"issued_at": int(time.time()) - 120},
        {"issued_at": int(time.time()) + 60},
        {"question": " "},
        {"question": "x" * 1801},
    ):
        assert req(client, {**payload, **change}).status_code == 401
    assert (
        req(client, {**payload, "access": {**payload["access"], "is_token": True}}).status_code
        == 401
    )
    assert req(client, payload, operation="deliver").status_code == 401
    with get_sessionmaker()() as db:
        assert db.scalar(select(func.count()).select_from(Message)) == 0
    assert "/internal/v1/telegram/read" not in client.get("/openapi.json").json()["paths"]


def test_actual_rag_receipt_and_delivery_only_once(internal, organizer, employee, platform):
    assert organizer.upload("Meal policy", POLICY, kind="POLICY").status_code == 201
    payload = body(employee, platform)
    read = req(internal, payload)
    assert read.status_code == 200, read.text
    result = read.json()
    assert result["status"] == "answered"
    assert result["read_only"] is True
    assert "text" not in result and "300 UAH" not in read.text

    # Native history belongs to the same owner and is not visible until delivery.
    convs = employee.get("ai/conversations").json()
    conv = next(c for c in convs if c["title"] == "Telegram (read-only)")
    prepared = employee.get(f"ai/conversations/{conv['id']}").json()["messages"]
    assert all(m["role"] != "assistant" for m in prepared)
    assert organizer.get(f"ai/conversations/{conv['id']}").status_code == 404

    delivery = receipt_payload(payload, result["receipt"])
    r = req(internal, delivery)
    assert r.status_code == 200, r.text
    assert "300 UAH" in r.json()["text"]
    assert "Meal policy (v1)" in r.json()["text"]
    assert "no business operation was performed" in r.json()["text"]
    assert req(internal, delivery).status_code == 409
    assert req(internal, payload).status_code == 409
    history = employee.get(f"ai/conversations/{conv['id']}").json()["messages"]
    assert len(history) == 2
    assert any(m["role"] == "assistant" and "300 UAH" in m["content"] for m in history)
    assert all("access_fingerprint" not in m["data"] for m in history)
    with get_sessionmaker()() as db:
        assert db.scalar(select(func.count()).select_from(Action)) == 0
        assert db.scalar(select(func.count()).select_from(ToolCall)) == 0


def test_doc_acl_and_role_changes_suppress_receipt(internal, admin, employee, platform):
    doc = admin.upload("Meal policy", POLICY, kind="POLICY").json()
    payload = body(employee, platform)
    read = req(internal, payload)
    assert read.status_code == 200, read.text
    receipt = receipt_payload(payload, read.json()["receipt"])
    assert (
        admin.patch(
            f"knowledge/documents/{doc['id']}",
            {"visibility": "ROLES", "allowed_roles": ["org_admin"]},
        ).status_code
        == 200
    )
    res = req(internal, receipt)
    assert res.status_code == 409
    assert "300 UAH" not in res.text and "Meal policy" not in res.text

    assert (
        admin.patch(f"knowledge/documents/{doc['id']}", {"visibility": "ORGANIZATION"}).status_code
        == 200
    )
    payload = {**payload, "update_id": 2}
    read = req(internal, payload)
    assert read.status_code == 200, read.text
    receipt = receipt_payload(payload, read.json()["receipt"])
    receipt["access"]["roles"] = [{"role": "office_manager", "department_id": None}]
    res = req(internal, receipt)
    assert res.status_code == 409
    assert "300 UAH" not in res.text


def test_other_tenant_link_and_user_do_not_read_history(
    internal, app, organizer, employee, platform
):
    assert organizer.upload("Meal policy", POLICY, kind="POLICY").status_code == 201
    payload = body(employee, platform)
    r = req(internal, payload)
    assert r.status_code == 200, r.text
    delivery = receipt_payload(payload, r.json()["receipt"])
    wrong = {**delivery, "account_id": str(uuid.uuid4())}
    assert req(internal, wrong).status_code == 401
    wrong = {**delivery, "access": {**delivery["access"], "user_id": str(uuid.uuid4())}}
    assert req(internal, wrong).status_code == 401
    outsider = Api(app, platform, ALL_EMPLOYEE, org_id=str(uuid.uuid4()))
    other = body(outsider, platform)
    read = req(internal, other)
    assert read.status_code == 200, read.text
    assert read.json()["status"] == "abstained"
    ans = req(internal, receipt_payload(other, read.json()["receipt"]))
    assert ans.status_code == 200, ans.text
    assert "300 UAH" not in ans.json()["text"] and "Meal policy" not in ans.json()["text"]


def test_history_uses_only_previous_user_questions_for_same_link(
    internal, employee, platform, monkeypatch
):
    questions, searches = [], []

    def safe_answer(_db, _access, question, queries=()):
        questions.append(question)
        searches.append(queries)
        return {"answer": "No evidence", "grounded": False, "abstained": True, "citations": []}

    monkeypatch.setattr(telegram_read.rag, "answer", safe_answer)
    payload = body(employee, platform, question="What is our meal policy?")
    first = req(internal, payload)
    assert first.status_code == 200, first.text
    assert req(internal, receipt_payload(payload, first.json()["receipt"])).status_code == 200
    second = req(internal, {**payload, "update_id": 2, "question": "What about travel?"})
    assert second.status_code == 200, second.text
    assert "What is our meal policy?" in questions[1] and "What about travel?" in questions[1]
    assert searches[1] == (
        "What about travel?",
        "What about travel?\nWhat is our meal policy?",
    )
    assert "No evidence" not in questions[1] and "no business operation" not in questions[1]
    third = req(
        internal,
        {**payload, "account_id": str(uuid.uuid4()), "update_id": 3, "question": "New link"},
    )
    assert third.status_code == 200, third.text
    assert questions[2] == "New link"


def test_a_second_question_searches_for_itself(internal, organizer, employee, platform):
    """Earlier questions and the wording around them must not decide what is found."""
    assert organizer.upload("Meal policy", POLICY, kind="POLICY").status_code == 201
    payload = body(
        employee,
        platform,
        question="Which laptop models, monitors, keyboards and headsets can new engineers "
        "request from the warehouse during their first onboarding week in Lviv?",
    )
    first = req(internal, payload)
    assert first.json()["status"] == "abstained"
    second = req(internal, {**payload, "update_id": 2, "question": QUESTION})
    assert second.status_code == 200, second.text
    assert second.json()["status"] == "answered"


def test_native_text_includes_conflict_notice_when_sources_disagree():
    base = {
        "answer": "Policy A says 300 UAH [S1], Policy B says 500 UAH [S2].",
        "grounded": True,
        "abstained": False,
        "conflict": True,
        "conflict_note": "Policy A and Policy B state different meal limits.",
        "citations": [
            {"ref": "S1", "title": "Policy A", "version_no": 1},
            {"ref": "S2", "title": "Policy B", "version_no": 2},
        ],
    }
    en = telegram_read._native_text(base, "en")
    assert "Note: sources disagree. Policy A and Policy B state different meal limits." in en
    assert "[S1] Policy A (v1)" in en

    uk = telegram_read._native_text({**base, "conflict_note": None}, "uk")
    assert "Примітка: джерела суперечать одне одному" in uk

    abstained = telegram_read._native_text({**base, "abstained": True}, "en")
    assert "sources disagree" not in abstained

    no_conflict = telegram_read._native_text({**base, "conflict": False}, "en")
    assert "sources disagree" not in no_conflict
