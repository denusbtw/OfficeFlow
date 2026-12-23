"""Native private Finance read/confirm flows against the real API and database."""

import pytest
from sqlalchemy import select

from app.core import telegram
from app.core.db import session_factory
from tests.conftest import add_member, future
from tests.test_telegram import _private, _update, link
from tests.test_telegram import tg as tg
from tests.test_telegram_finance_native import click, command, latest_confirmation, requests

pytestmark = pytest.mark.usefixtures("tg")


def last(tgid):
    with session_factory()() as db:
        return db.scalar(
            select(telegram.TelegramMessage.text)
            .where(telegram.TelegramMessage.chat_id == tgid)
            .order_by(telegram.TelegramMessage.created_at.desc())
            .limit(1)
        )


def setup_request(admin, user, tgid):
    cat = admin.post("finance/categories", {"name": "Travel"}).json()["id"]
    center = admin.post(
        "finance/cost-centers", {"code": "DEMO-OPS", "name": "Demo operations"}
    ).json()["id"]
    link(user, tgid)
    day = future(48).date().isoformat()
    arg = f"125.50 UAH | {cat} | {day} | Train | Ticket for site visit | DEMO-OPS"
    return center, arg


def test_signed_dimensions_history_rbac_and_no_payment(admin):
    requester, other = add_member(admin), add_member(admin)
    center, arg = setup_request(admin, requester, 2801)
    link(other, 2802)
    link(admin, 2803)
    assert command(2801, "finance_centers") == "native_finance_centers"
    assert "DEMO-OPS: Demo operations" in last(2801)
    packet = _update(requester, _private(2801, "/finance_new_details " + arg))
    assert packet.json()["outcome"] == "finance_confirmation"
    text, button = latest_confirmation(2801)
    assert "Ticket for site visit" in text and "Demo operations" in text and center in text
    assert requests(requester) == []
    assert click(2801, button) == "finance_created"
    made = requests(requester)[0]
    assert made["description"] == "Ticket for site visit" and made["cost_center_id"] == center
    assert command(2801, "finance_mine") == "native_finance_mine" and made["id"] in last(2801)
    assert command(2802, "finance_mine") == "native_finance_mine" and made["id"] not in last(2802)
    assert command(2802, "finance_status", made["id"]) == "finance_input_rejected"
    assert "Ticket for site visit" not in last(2802)
    assert (
        command(2803, "finance_reject", made["id"] + " | Missing travel quote")
        == "finance_confirmation"
    )
    decision, button = latest_confirmation(2803)
    assert center in decision and "Ticket for site visit" in decision
    assert click(2803, button) == "finance_declined"
    assert command(2801, "finance_status", made["id"]) == "native_finance_status"
    assert all(v in last(2801) for v in ("Rejected", "Missing travel quote", "1.1", "org_admin"))
    row = requester.get("finance/requests/" + made["id"]).json()
    assert row["payout_status"] == "UNPAID" and row["steps"][0]["status"] == "REJECTED"


def test_changed_cost_center_rejected_and_authorized_budget_list(admin):
    user = add_member(admin)
    center, arg = setup_request(admin, user, 2811)
    link(admin, 2812)
    assert command(2811, "finance_new_details", arg) == "finance_confirmation"
    _, data = latest_confirmation(2811)
    assert (
        admin.patch("finance/cost-centers/" + center, {"name": "Revised demo scope"}).status_code
        == 200
    )
    assert click(2811, data) == "finance_rejected" and requests(user) == []
    assert (
        command(2811, "finance_new_details", arg.replace("DEMO-OPS", "NO-SUCH-CENTER"))
        == "finance_input_rejected"
    )
    assert "/finance_centers" in last(2811)
    budget = admin.post(
        "finance/budgets",
        {
            "name": "Protected test budget",
            "currency": "UAH",
            "limit_minor": 80000,
            "period_start": future(12).date().isoformat(),
            "period_end": future(240).date().isoformat(),
            "cost_center_id": center,
        },
    )
    assert budget.status_code == 201, budget.text
    assert command(
        2811, "finance_budgets"
    ) == "finance_input_rejected" and "Protected test budget" not in last(2811)
    assert command(2812, "finance_budgets") == "native_finance_budgets"
    assert "Protected test budget: 800.00 UAH" in last(2812)
