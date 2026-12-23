"""Native private expense actions against the existing Finance service; no real Telegram."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.channels import telegram_finance_native as native
from app.core import telegram
from app.core.db import session_factory
from app.core.models import User
from tests.conftest import add_member, future
from tests.test_telegram import _private, _update, link, tg  # noqa: F401 (pytest fixture)

pytestmark = pytest.mark.usefixtures("tg")


def command(tg_id, name, arg=None):
    with session_factory()() as db:
        acc = db.scalar(
            select(telegram.TelegramAccount).where(
                telegram.TelegramAccount.telegram_user_id == tg_id
            )
        )
        owner = db.get(User, acc.user_id)
        result = native.finance_command(db, acc, owner, "en", name, arg)
        db.commit()
        return result


def latest_confirmation(tg_id):
    with session_factory()() as db:
        rows = db.scalars(
            select(telegram.TelegramMessage)
            .where(telegram.TelegramMessage.chat_id == tg_id)
            .order_by(telegram.TelegramMessage.created_at.desc())
        ).all()
        for row in rows:
            for buttons in (row.reply_markup or {}).get("inline_keyboard", []):
                for button in buttons:
                    data = button.get("callback_data", "")
                    if data.startswith("tf:"):
                        assert len(data.encode()) <= 64
                        return row.text, data
    return "", ""


def click(tg_id, data, chat_type="private"):
    with session_factory()() as db:
        result = native.finance_callback(
            db,
            {
                "id": "synthetic-native-finance",
                "from": {"id": tg_id, "language_code": "en"},
                "message": {"chat": {"id": tg_id, "type": chat_type}},
                "data": data,
            },
        )
        db.commit()
        return result


def requests(api):
    result = api.get("finance/requests", params={"mine": True})
    assert result.status_code == 200, result.text
    return result.json()["items"]


def create_native(admin, requester, tg_id, title="Synthetic train expense"):
    cat = admin.post("finance/categories", {"name": "Transport"})
    assert cat.status_code == 201, cat.text
    day = future(48).date().isoformat()
    assert (
        command(tg_id, "finance_new", f"125.50 UAH | Transport | {day} | {title}")
        == "finance_confirmation"
    )
    assert requests(requester) == []
    text, data = latest_confirmation(tg_id)
    assert title in text and "125.50 UAH" in text and "Transport" in text
    assert "org_admin" in text and "no payment" in text.lower()
    assert click(tg_id, data) == "finance_created"
    rows = requests(requester)
    assert len(rows) == 1
    created = rows[0]
    assert created["status"] == "PENDING_APPROVAL"
    assert created["estimated_amount_minor"] == 12550 and created["currency"] == "UAH"
    assert created["category_id"] == cat.json()["id"]
    assert click(tg_id, data) == "callback_replayed"
    assert len(requests(requester)) == 1
    return created


def test_native_confirmed_request_and_approval(admin):
    user = add_member(admin)
    link(user, 2101)
    link(admin, 2102)
    request = create_native(admin, user, 2101)
    assert command(2102, "approvals_chat") == "native_approvals"
    text, data = latest_confirmation(2102)
    assert request["id"] in text and "125.50 UAH" in text and "Transport" in text
    assert "Current step: 1 / org_admin" in text
    assert click(2102, data) == "finance_approved"
    row = user.get(f"finance/requests/{request['id']}").json()
    assert row["status"] == "APPROVED"
    assert row["approved_amount_minor"] == 12550
    assert row["steps"][0]["status"] == "APPROVED"
    assert row["payout_status"] == "UNPAID"
    assert click(2102, data) == "callback_replayed"


def test_native_confirmed_rejection_requires_reason(admin):
    user = add_member(admin)
    link(user, 2111)
    link(admin, 2112)
    request = create_native(admin, user, 2111)
    assert command(2112, "finance_reject", f"{request['id']} | ") == "finance_input_rejected"
    assert latest_confirmation(2112)[1] == ""
    assert (
        command(2112, "finance_reject", f"{request['id']} | Use existing equipment")
        == "finance_confirmation"
    )
    text, data = latest_confirmation(2112)
    assert "125.50 UAH" in text and "Transport" in text
    assert "Use existing equipment" in text and "Current step: 1" in text
    assert user.get(f"finance/requests/{request['id']}").json()["status"] == "PENDING_APPROVAL"
    assert click(2112, data) == "finance_declined"
    row = user.get(f"finance/requests/{request['id']}").json()
    assert row["status"] == "REJECTED"
    assert row["status_reason"] == "Use existing equipment"
    assert row["payout_status"] == "UNPAID"
    assert click(2112, data) == "callback_replayed"


def test_native_failed_input_does_not_create_or_confirm(admin):
    user = add_member(admin)
    link(user, 2121)
    assert admin.post("finance/categories", {"name": "Transport"}).status_code == 201
    day = future(48).date().isoformat()
    for arg in (
        f"0 UAH | Transport | {day} | Zero",
        f"10.001 UAH | Transport | {day} | Fraction",
        f"10.00 USD | Transport | {day} | Wrong currency",
        f"10.00 UAH | Missing | {day} | Wrong category",
        "10.00 UAH | Transport | 2000-01-01 | Past date",
        f"10.00 UAH | Transport | {day} | First\nSecond",
    ):
        assert command(2121, "finance_new", arg) == "finance_input_rejected"
    assert latest_confirmation(2121)[1] == ""
    assert requests(user) == []


def test_native_stale_approval_does_not_repeat_or_change_next_step(admin):
    user = add_member(admin)
    link(user, 2131)
    link(admin, 2132)
    request = create_native(admin, user, 2131)
    assert command(2132, "finance_approve", request["id"]) == "finance_confirmation"
    _, data = latest_confirmation(2132)
    # Another ordinary authorized decision through the web API supersedes the saved button.
    assert (
        admin.post(
            f"finance/requests/{request['id']}/approve", {"comment": "Web decision"}
        ).status_code
        == 200
    )
    assert click(2132, data) == "finance_rejected"
    row = user.get(f"finance/requests/{request['id']}").json()
    assert row["status"] == "APPROVED"
    assert row["steps"][0]["comment"] == "Web decision"


def test_native_private_and_expired_confirmation(admin, monkeypatch):
    user = add_member(admin)
    link(user, 2141)
    assert admin.post("finance/categories", {"name": "Transport"}).status_code == 201
    day = future(48).date().isoformat()
    assert (
        command(2141, "finance_new", f"125.50 UAH | Transport | {day} | Expiring")
        == "finance_confirmation"
    )
    _, data = latest_confirmation(2141)
    assert click(2141, data, chat_type="group") == "ignored"
    assert requests(user) == []

    class Late(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(UTC) + timedelta(seconds=native.TTL + 1)

    monkeypatch.setattr(native, "datetime", Late)
    assert click(2141, data) == "callback_expired"
    assert requests(user) == []


def test_finance_native_webhook_dispatch(admin):
    user = add_member(admin)
    link(user, 2199)
    category = admin.post("finance/categories", {"name": "Synthetic routing"})
    assert category.status_code == 201
    day = future(48).date().isoformat()
    message = f"/finance_new 100.00 UAH | Synthetic routing | {day} | Test route"
    assert _update(user, _private(2199, message)).json()["outcome"] == "finance_confirmation"
    assert requests(user) == []
    _, data = latest_confirmation(2199)
    callback = {
        "id": "native-finance-route",
        "from": {"id": 2199},
        "message": {"chat": {"id": 2199, "type": "private"}},
        "data": data,
    }
    assert _update(user, callback_query=callback).json()["outcome"] == "finance_created"
    assert requests(user)[0]["estimated_amount_minor"] == 10000
