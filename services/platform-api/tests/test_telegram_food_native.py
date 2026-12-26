"""Real PostgreSQL regression for the native Food handler, without Telegram network calls."""

import uuid

import pytest
from sqlalchemy import select

from app.channels import telegram_food_native as native
from app.core import db as dbmod
from app.core import telegram
from app.core.config import get_settings
from app.core.models import User
from tests.conftest import add_member, create_org, future, iso, signup_login
from tests.test_telegram import BOT, SECRET, TOKEN, _private, _update, link


@pytest.fixture
def demo(admin, monkeypatch):
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_MODE", "mock")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_BOT_USERNAME", BOT)
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_MINI_APP_URL", "https://app.example.com/tg")
    get_settings.cache_clear()
    employee = add_member(admin, name="Native order member")
    other = add_member(admin, name="Other member")
    link(employee, 90001)
    link(other, 90002)
    vendor = admin.post(
        "food/vendors",
        {
            "name": "Native demo vendor",
            "kind": "RESTAURANT",
            "currency": "UAH",
            "integration": "MANUAL",
        },
    )
    assert vendor.status_code == 201, vendor.text
    vendor_id = vendor.json()["id"]
    items = []
    for name, price in (("Soup", 12000), ("Salad", 8000), ("Dessert", 5000)):
        result = admin.post(f"food/vendors/{vendor_id}/menu", {"name": name, "price_minor": price})
        assert result.status_code == 201, result.text
        items.append(result.json()["id"])
    session = admin.post(
        "food/sessions",
        {
            "title": "Native demo lunch",
            "vendor_ids": [vendor_id],
            "vendor_policy": "SINGLE",
            "funding": "EMPLOYEE",
            "deadline_at": iso(future(3)),
        },
    )
    assert session.status_code == 201, session.text
    yield admin, employee, other, session.json()["id"], items
    get_settings.cache_clear()


def _code(value):
    return native._code(uuid.UUID(value))


def _command(tg_id, cmd, arg=None):
    dbmod.get_engine()
    with dbmod._SessionLocal() as db:
        account = db.scalar(
            select(telegram.TelegramAccount).where(
                telegram.TelegramAccount.telegram_user_id == tg_id
            )
        )
        owner = db.get(User, account.user_id)
        outcome = native.food_command(db, account, owner, "en", cmd, arg)
        db.commit()
        return outcome


def _callback(tg_id, data, *, chat_type="private", chat_id=None):
    dbmod.get_engine()
    with dbmod._SessionLocal() as db:
        outcome = native.food_callback(
            db,
            {
                "from": {"id": tg_id, "language_code": "en"},
                "message": {
                    "chat": {"id": tg_id if chat_id is None else chat_id, "type": chat_type}
                },
                "data": data,
            },
        )
        db.commit()
        return outcome


def _last_confirmation(tg_id):
    dbmod.get_engine()
    with dbmod._SessionLocal() as db:
        replies = db.scalars(
            select(telegram.TelegramMessage)
            .where(
                telegram.TelegramMessage.chat_id == tg_id,
                telegram.TelegramMessage.kind == "REPLY",
            )
            .order_by(telegram.TelegramMessage.created_at.desc())
        ).all()
        for reply in replies:
            for row in (reply.reply_markup or {}).get("inline_keyboard", []):
                for button in row:
                    data = button.get("callback_data", "")
                    if data.startswith("f:"):
                        return data, reply.text
    raise AssertionError("No food confirmation")


def _preview(sid, item, qty):
    assert _command(90001, "food_set", f"{_code(sid)} {_code(item)} {qty}") == (
        "food_confirmation_required"
    )
    data, text = _last_confirmation(90001)
    assert len(data.encode()) <= 64
    return data, text


def _order(user, sid):
    result = user.get(f"food/sessions/{sid}/my-order")
    assert result.status_code == 200, result.text
    return result.json()


def _put(user, sid, lines):
    result = user.put(f"food/sessions/{sid}/my-order", {"lines": lines})
    assert result.status_code == 200, result.text
    return result.json()


def _line_map(order):
    return {x["menu_item_id"]: x for x in order["lines"]}


def test_food_native_confirm_exact_price_preserves_cart_shared_and_replay(demo):
    _, user, other, sid, (soup, salad, dessert) = demo
    _put(
        user,
        sid,
        [
            {
                "menu_item_id": soup,
                "quantity": 1,
                "note": "Keep own note",
                "dietary_note": "No pepper",
            }
        ],
    )
    shared = user.post(
        f"food/sessions/{sid}/shared-items",
        {
            "menu_item_id": dessert,
            "quantity": 1,
            "shares": [
                {"user_id": user.user_id, "weight": 1},
                {"user_id": other.user_id, "weight": 1},
            ],
        },
    )
    assert shared.status_code == 201, shared.text
    before = _order(user, sid)
    assert _command(90001, "food_chat") == "native_food"
    assert _command(90001, "food_menu", _code(sid)) == "native_food_menu"
    data, reply = _preview(sid, salad, 2)
    assert "Salad" in reply and "80.00 UAH" in reply and "160.00 UAH" in reply
    assert "0 → 2" in reply and "nothing is sent to a vendor" in reply
    assert _order(user, sid) == before
    assert _callback(90001, data) == "food_order_updated"
    after = _order(user, sid)
    assert _line_map(after)[soup] == _line_map(before)[soup]
    assert _line_map(after)[salad]["quantity"] == 2
    assert _line_map(after)[salad]["unit_price_minor"] == 8000
    assert after["shared"] == before["shared"]
    assert _order(other, sid)["lines"] == []
    assert _callback(90001, data) == "callback_replayed"
    assert _order(user, sid) == after
    # Removing one personal line does not cancel the session or shared group.
    remove, reply = _preview(sid, salad, 0)
    assert "2 → 0" in reply
    assert _callback(90001, remove) == "food_order_updated"
    final = _order(user, sid)
    assert _line_map(final) == _line_map(before)
    assert final["shared"] == before["shared"]


def test_food_native_rejects_cart_and_price_changes(demo):
    admin, user, _, sid, (soup, salad, _) = demo
    data, _ = _preview(sid, salad, 2)
    current = _put(user, sid, [{"menu_item_id": soup, "quantity": 1, "note": "web change"}])
    assert _callback(90001, data) == "food_rejected"
    assert _order(user, sid) == current
    data, _ = _preview(sid, salad, 2)
    assert admin.patch(f"food/menu-items/{salad}", {"price_minor": 9000}).status_code == 200
    assert _callback(90001, data) == "food_rejected"
    assert _order(user, sid) == current
    fresh, text = _preview(sid, salad, 2)
    assert "90.00 UAH" in text
    assert _callback(90001, fresh) == "food_order_updated"
    # Existing items retain their previously confirmed price snapshot.
    assert admin.patch(f"food/menu-items/{salad}", {"price_minor": 10000}).status_code == 200
    edit, text = _preview(sid, salad, 3)
    assert "90.00 UAH" in text
    assert _callback(90001, edit) == "food_order_updated"
    assert _line_map(_order(user, sid))[salad]["unit_price_minor"] == 9000


def test_food_native_private_owner_bound_and_ineligible_states(demo):
    admin, user, other, sid, (_, salad, _) = demo
    before = _order(user, sid)
    data, _ = _preview(sid, salad, 1)
    assert _callback(90001, data, chat_type="group") == "ignored"
    assert _callback(90001, data, chat_id=90002) == "ignored"
    assert _callback(90002, data) == "food_rejected"
    assert _order(other, sid)["lines"] == []
    parts = data.split(":")
    expired = ":".join([*parts[:4], "0", parts[-1]])
    assert _callback(90001, expired) == "callback_expired"
    tampered = ":".join([*parts[:3], "2", *parts[4:]])
    assert _callback(90001, tampered) == "food_rejected"
    assert _order(user, sid) == before
    assert admin.post(f"food/sessions/{sid}/cancel").status_code == 200
    assert _callback(90001, data) == "food_rejected"
    assert _order(user, sid)["lines"] == before["lines"]


def test_food_native_other_tenant_and_ambiguous_membership(demo):
    admin, user, _, sid, (_, salad, _) = demo
    data, _ = _preview(sid, salad, 1)
    foreign = signup_login(admin.app, name="Different organization")
    create_org(foreign)
    link(foreign, 90003)
    assert _command(90003, "food_set", f"{_code(sid)} {_code(salad)} 1") == "food_rejected"
    assert _callback(90003, data) == "food_rejected"
    create_org(user)
    assert _callback(90001, data) == "ignored"
    user.org = admin.org
    assert _order(user, sid)["lines"] == []


def test_food_native_webhook_dispatch(demo):
    _, user, _, sid, (soup, _, _) = demo
    assert _update(user, _private(90001, "/start of_group_food")).json()["outcome"] == "native_food"
    command = f"/food_set {_code(sid)} {_code(soup)} 2"
    assert _update(user, _private(90001, command)).json()["outcome"] == "food_confirmation_required"
    data, _ = _last_confirmation(90001)
    callback = {
        "id": "synthetic-native-food-route",
        "from": {"id": 90001},
        "message": {"chat": {"id": 90001, "type": "private"}},
        "data": data,
    }
    assert _update(user, callback_query=callback).json()["outcome"] == "food_order_updated"
    assert _line_map(_order(user, sid))[soup]["quantity"] == 2
