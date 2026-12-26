"""Synthetic Telegram webhook dispatch, real Food calculations, and private readback."""

from sqlalchemy import select

from app.core import db as dbmod
from app.core import telegram
from tests.conftest import future, iso
from tests.test_telegram import _private, _update
from tests.test_telegram_food_native import (
    _callback,
    _code,
    _command,
    _last_confirmation,
    _line_map,
    _order,
    _put,
)
from tests.test_telegram_food_native import demo as demo


def _reply(tgid=90001):
    with dbmod._SessionLocal() as db:
        return db.scalar(
            select(telegram.TelegramMessage.text)
            .where(
                telegram.TelegramMessage.chat_id == tgid, telegram.TelegramMessage.kind == "REPLY"
            )
            .order_by(telegram.TelegramMessage.created_at.desc())
            .limit(1)
        )


def test_real_costs_tracking_and_private_visibility(request):
    admin, user, other, _, (soup, salad, _) = request.getfixturevalue("demo")
    vendor = admin.get("food/vendors").json()[0]["id"]
    assert admin.patch(f"food/vendors/{vendor}", {"delivery_fee_minor": 5000}).status_code == 200
    s = admin.post(
        "food/sessions",
        {
            "title": "Mixed lunch",
            "vendor_ids": [vendor],
            "vendor_policy": "SINGLE",
            "funding": "MIXED",
            "company_allowance_minor": 14000,
            "deadline_at": iso(future(3)),
        },
    ).json()
    sid, code = s["id"], _code(s["id"])
    _put(user, sid, [{"menu_item_id": soup, "quantity": 1}])
    _put(other, sid, [{"menu_item_id": salad, "quantity": 1, "note": "Isolated note"}])
    assert _command(90001, "food_orders") == "native_food_orders"
    assert f"/food_order {code}" in _reply()
    # 50 UAH delivery divided 120:80 = 30:20. First employee's total 150, allowance 140.
    assert _command(90001, "food_order", code) == "native_food_order"
    text = _reply()
    assert all(
        v in text
        for v in (
            "Current estimate",
            "Your delivery share: 30.00 UAH",
            "Your total: 150.00 UAH",
            "Company covers: 140.00 UAH",
            "You cover: 10.00 UAH",
            "Allowance per person: 140.00 UAH",
            "Soup",
        )
    )
    assert "Salad" not in text and "Isolated note" not in text
    assert admin.post(f"food/sessions/{sid}/close").status_code == 200
    summary = admin.get(f"food/sessions/{sid}/summary").json()
    employee = next(v for v in summary["participants"] if v["user_id"] == user.user_id)
    assert (
        employee["delivery_fee_share_minor"],
        employee["company_pays_minor"],
        employee["employee_pays_minor"],
    ) == (3000, 14000, 1000)
    assert admin.post(f"food/sessions/{sid}/finalize").status_code == 200
    gid = summary["groups"][0]["id"]
    assert admin.post(f"food/groups/{gid}/submit").status_code == 204
    assert _command(90001, "food_order", code) == "native_food_order"
    assert "Native demo vendor: Submitted" in _reply() and "/food_clear" not in _reply()
    assert _command(90001, "food_clear", code) == "food_rejected"
    assert _command(90001, "food_orders") == "native_food_orders" and code in _reply()
    assert (
        admin.post(
            f"food/groups/{gid}/confirm", {"external_ref": "Synthetic contact ref"}
        ).status_code
        == 204
    )
    assert _command(90001, "food_order", code) == "native_food_order"
    assert "Native demo vendor: Confirmed" in _reply() and "Synthetic contact ref" not in _reply()


def test_private_clear_exact_cart_with_shared_portion_and_stale_preview(request):
    _, user, other, sid, (soup, salad, dessert) = request.getfixturevalue("demo")
    code = _code(sid)
    _put(
        user,
        sid,
        [
            {"menu_item_id": soup, "quantity": 1, "note": "Own note"},
            {"menu_item_id": salad, "quantity": 1},
        ],
    )
    _put(other, sid, [{"menu_item_id": dessert, "quantity": 2, "dietary_note": "Other private"}])
    assert (
        user.post(
            f"food/sessions/{sid}/shared-items",
            {
                "menu_item_id": dessert,
                "quantity": 1,
                "shares": [{"user_id": u.user_id, "weight": 1} for u in (user, other)],
            },
        ).status_code
        == 201
    )
    before = _order(user, sid)
    others = _order(other, sid)

    def preview():
        assert _command(90001, "food_clear", code) == "food_confirmation_required"
        data, text = _last_confirmation(90001)
        assert len(data.encode()) <= 64 and "personal lines" in text and "Shared items" in text
        return data

    original = preview()
    assert _order(user, sid) == before
    _put(user, sid, [{"menu_item_id": soup, "quantity": 3, "note": "Changed in Portal"}])
    assert _callback(90001, original) == "food_rejected"
    assert _line_map(_order(user, sid))[soup]["note"] == "Changed in Portal"
    signed = preview()
    assert _callback(90002, signed) == "food_rejected"
    assert _callback(90001, signed, chat_type="group") == "ignored"
    assert _callback(90001, signed) == "food_order_cleared"
    assert _callback(90001, signed) == "callback_replayed"
    assert _order(user, sid)["lines"] == []
    assert _order(user, sid)["shared"] == before["shared"] and _order(other, sid) == others
    assert _command(90001, "food_order", code) == "native_food_order"
    assert "Shared portion: Dessert" in _reply() and "/food_clear" not in _reply()


def test_menu_info_via_real_webhook_and_no_assumed_allergen_status(request):
    admin, user, _, sid, (soup, salad, _) = request.getfixturevalue("demo")
    assert (
        admin.patch(
            f"food/menu-items/{soup}",
            {"dietary_labels": ["Vegan"], "allergens": ["Celery", "Mustard"]},
        ).status_code
        == 200
    )
    cmd = f"/food_info {_code(sid)} {_code(soup)}"

    def command(msg):
        msg["from"]["language_code"] = "en"
        return _update(user, msg).json()["outcome"]

    assert command(_private(90001, cmd)) == "native_food_info"
    body = _reply()
    assert all(v in body for v in ("Vegan", "Celery", "Mustard"))
    assert _command(90001, "food_info", f"{_code(sid)} {_code(salad)}") == "native_food_info"
    assert "Declared allergens: Not provided by the vendor" in _reply()
    assert _command(90001, "food_menu", _code(sid)) == "native_food_menu"
    # Menu and cart are queued together; PostgreSQL transaction timestamps can be equal.
    with dbmod._SessionLocal() as db:
        pages = db.scalars(
            select(telegram.TelegramMessage.text).where(
                telegram.TelegramMessage.chat_id == 90001,
                telegram.TelegramMessage.kind == "REPLY",
            )
        ).all()
    assert any(f"/food_order {_code(sid)}" in text for text in pages)
    assert any(cmd in text for text in pages)
    assert not any(v in body for v in (str(user.user_id), "Other member"))
