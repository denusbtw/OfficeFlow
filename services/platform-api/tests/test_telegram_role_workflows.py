"""Six real OfficeFlow roles, linked to six synthetic Telegram update identities.

Exercise the public webhook, native dispatch, SQL queues, worker serialization and
portal API. The only delivery channel is httpx.MockTransport with an invented bot
token: these assertions are not evidence of delivery to any real Telegram account.
"""

import itertools
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.core import telegram
from app.core.config import get_settings
from app.core.db import session_factory
from tests.conftest import add_member, create_department, future
from tests.test_telegram import _private, _update, link, tg  # noqa: F401

ROLES = (
    "org_admin",
    "department_manager",
    "event_organizer",
    "office_manager",
    "finance_approver",
    "employee",
)
REQUIRED = {"profile", "events", "bookings", "food", "finance", "activity", "ai"}


def okay(r):
    assert r.status_code in (200, 201, 204), r.text
    return r.json() if r.content else None


def buttons(messages):
    return [
        (b["callback_data"], msg)
        for msg in messages
        for group in (msg.get("reply_markup") or {}).get("inline_keyboard", [])
        for b in group
        if "callback_data" in b
    ]


def menu(messages):
    # Read exactly what was delivered by the production sender to the channel fixture.
    return {
        s.split(":")[1]: (s, m)
        for s, m in buttons(messages)
        if s.startswith("p:") and not s.startswith(("p:back:", "p:main:"))
    }


class BotFixture:
    def __init__(self, admin):
        self.admin = admin
        self.sent = []
        self.acks = []
        self.seq = itertools.count(10000)

    def transport(self, r):
        assert r.url.host == "api.telegram.org" and r.method == "POST"
        method = r.url.path.split("/")[-1]
        payload = json.loads(r.content)
        if method == "sendMessage":
            self.sent.append(payload)
        elif method == "answerCallbackQuery":
            self.acks.append(payload["callback_query_id"])
        else:
            pytest.fail("Unexpected Bot API method: " + method)
        return httpx.Response(200, json={"ok": True, "result": True})

    def receive(self, tg_id):
        offset = len(self.sent)
        stats = telegram.send_due(session_factory(), limit=40)
        assert not stats["dead"] and not stats["retried"]
        messages = self.sent[offset:]
        assert messages and all(msg["chat_id"] == tg_id for msg in messages), (
            "No private response or a wrong recipient"
        )
        return messages

    def message(self, tg_id, text):
        msg = _private(tg_id, text)
        msg["from"]["language_code"] = "uk"
        out = okay(_update(self.admin, msg))["outcome"]
        return out, self.receive(tg_id)

    def click(self, tg_id, button):
        data, original = button
        assert 1 <= len(data.encode()) <= 64
        query_id = f"single-role-qa-{next(self.seq)}"
        before = len(self.acks)
        out = okay(
            _update(
                self.admin,
                callback_query={
                    "id": query_id,
                    "from": {"id": tg_id, "language_code": "uk"},
                    "message": {
                        "message_id": next(self.seq),
                        "chat": {"id": tg_id, "type": "private"},
                        "text": original["text"],
                    },
                    "data": data,
                },
            )
        )["outcome"]
        assert self.acks[before:] == [query_id], "Callback was not acknowledged"
        return out, self.receive(tg_id)


@pytest.mark.usefixtures("tg")
def test_six_isolated_roles_navigate_and_complete_two_step_private_approval(admin, monkeypatch):
    dept = create_department(admin, "Demo Operations")
    users = {}
    for n, role in enumerate(ROLES):
        assignment = {"role": role}
        if role == "department_manager":
            assignment["department_id"] = dept
        user = (
            admin
            if role == "org_admin"
            else add_member(admin, roles=[assignment], department_id=dept, name=f"Demo {role}")
        )
        m = next(
            m
            for m in okay(user.get("auth/me", org=None))["memberships"]
            if m["organization_id"] == admin.org
        )
        assert m["roles"] == [
            {"role": role, "department_id": dept if role == "department_manager" else None}
        ]
        okay(user.patch("auth/me/preferences", {"locale": "uk"}, org=None))
        tg_id = 921000 + n
        link(user, tg_id, f"role_qa_{n}")
        users[role] = (user, tg_id)
    assert len({u.user_id for u, _ in users.values()}) == len({i for _, i in users.values()}) == 6
    # Linking replies are not part of menu test. No network in mock mode.
    telegram.send_due(session_factory(), limit=40)
    bot = BotFixture(admin)
    monkeypatch.setattr(telegram, "TRANSPORT", httpx.MockTransport(bot.transport))
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_MODE", "live")
    get_settings.cache_clear()
    menus = {}
    for role, (user, tid) in users.items():
        outcome, replies = bot.message(tid, "/menu")
        assert outcome == "help"
        items = menus[role] = menu(replies)
        assert REQUIRED <= set(items)
        # The native section is financial: event-organizer authority is not finance authority.
        assert ("approvals" in items) == (
            role in {"org_admin", "department_manager", "finance_approver"}
        )
        for section, button in items.items():
            out, rendered = bot.click(tid, button)
            assert out == "callback_navigation", (role, section, out)
            nonnav = [m for m in rendered if m["text"].strip() not in ("Навігація", "Navigation")]
            assert nonnav and any(m["text"].strip() for m in nonnav), (
                role,
                section,
                "silent content",
            )
            back = [(d, m) for d, m in buttons(rendered) if d.startswith("p:back:")]
            main = [(d, m) for d, m in buttons(rendered) if d.startswith("p:main:")]
            assert back and main, (role, section, "missing return route")
            if section == "profile":
                assert any("Роль:" in x["text"] for x in nonnav) and all(
                    user.email not in x["text"] for x in nonnav
                )
        # Actually use the provided keyboard, not a hand-crafted action token.
        _, restored = bot.click(tid, back[0])
        assert menu(restored).keys() == items.keys()
    employee, et = users["employee"]
    cat = okay(admin.post("finance/categories", {"name": "Transit QA"}))
    okay(
        admin.post(
            "finance/policies",
            {
                "name": "Two separate people",
                "priority": 99,
                "currency": "UAH",
                "min_amount_minor": 0,
                "steps": [
                    {"role": "department_manager", "scope": "REQUEST_DEPARTMENT"},
                    {"role": "finance_approver"},
                ],
            },
        )
    )
    day = future(48).date().isoformat()
    title = "TEST role matrix travel"
    start = f"/finance_new 125.50 UAH | Transit QA | {day} | {title}"
    outcome, offered = bot.message(et, start)
    assert outcome == "finance_confirmation"
    confirm = next(b for b in buttons(offered) if b[0].startswith("tf:n:"))
    assert okay(employee.get("finance/requests", params={"mine": "true"}))["total"] == 0
    out, _ = bot.click(et, confirm)
    assert out == "finance_created"
    req = okay(employee.get("finance/requests", params={"mine": "true"}))["items"][0]
    rid = req["id"]
    assert req["status"] == "PENDING_APPROVAL" and req["category_id"] == cat["id"]
    for stage, eligible in enumerate(("department_manager", "finance_approver")):
        authorized = []
        for role, (_, tid) in users.items():
            if "approvals" not in menus[role]:
                assert role != eligible
                continue
            out, shown = bot.click(tid, menus[role]["approvals"])
            assert out == "callback_navigation" and shown
            actions = [b for b in buttons(shown) if b[0].startswith("tf:a:")]
            if role == eligible:
                assert len(actions) == 1 and rid in actions[0][1]["text"]
                authorized.append((tid, actions[0]))
            else:
                assert not actions, (role, stage, "wrong approval offered")
                assert all(rid not in m["text"] and title not in m["text"] for m in shown), (
                    role,
                    stage,
                    "private request leaked",
                )
        assert len(authorized) == 1
        state = okay(employee.get(f"finance/requests/{rid}"))["status"]
        assert state == ("PENDING_APPROVAL" if stage == 0 else "PARTIALLY_APPROVED")
        out, updated = bot.click(*authorized[0])
        assert out == "finance_approved" and any(title in m["text"] for m in updated)
    final = okay(employee.get(f"finance/requests/{rid}"))
    assert final["status"] == "APPROVED" and final["payout_status"] == "UNPAID"
    assert [s["status"] for s in final["steps"]] == ["APPROVED", "APPROVED"]
    assert final["approved_amount_minor"] == 12550

    # Outside the six baseline identities/roles, ordinary temporary delegation is dynamic.
    finance, _ = users["finance_approver"]
    now = datetime.now(UTC)
    delegation = okay(
        finance.post(
            "finance/delegations",
            {
                "delegate_user_id": employee.user_id,
                "starts_at": (now - timedelta(minutes=1)).isoformat(),
                "ends_at": (now + timedelta(hours=1)).isoformat(),
            },
        )
    )
    _, fresh = bot.message(et, "/menu")
    delegated = menu(fresh)["approvals"]
    out, shown = bot.click(et, delegated)
    assert out == "callback_navigation" and not any(
        d.startswith("tf:a:") for d, _ in buttons(shown)
    )
    okay(finance.post(f"finance/delegations/{delegation['id']}/revoke"))
    out, stale = bot.click(et, delegated)
    assert out == "callback_unavailable" and "approvals" not in menu(stale)
    assert all(rid not in m["text"] for m in stale)
