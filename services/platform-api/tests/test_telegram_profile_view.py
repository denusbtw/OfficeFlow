"""Verified private context, with one isolated synthetic account per role."""

import pytest
from sqlalchemy import select

from app.core import telegram
from tests.conftest import add_member, create_department, create_org, signup_login
from tests.test_telegram import _private, _sf, _update, link, tg  # noqa: F401

pytestmark = pytest.mark.usefixtures("tg")


def _show(api, tg_id, cmd="/profile"):
    response = _update(api, _private(tg_id, cmd))
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "native_profile", response.text
    with _sf()() as db:
        row = db.scalar(
            select(telegram.TelegramMessage)
            .where(telegram.TelegramMessage.chat_id == tg_id)
            .order_by(telegram.TelegramMessage.created_at.desc())
        )
        assert str(row.user_id) == api.user_id
        assert row.kind == "REPLY"
        return row.text, row.reply_markup


def test_six_disjoint_role_profiles_are_private_fresh_and_scoped(admin):
    dept = create_department(admin, "Demo Operations")
    roles = {
        "org_admin": "Organization administrator",
        "department_manager": "Department manager (Demo Operations)",
        "event_organizer": "Event organizer",
        "office_manager": "Office manager",
        "finance_approver": "Finance approver",
        "employee": "Employee",
    }
    for i, (key, expected) in enumerate(roles.items()):
        if key == "org_admin":
            user = admin
        else:
            assignment = {"role": key}
            if key == "department_manager":
                assignment["department_id"] = dept
            user = add_member(admin, roles=[assignment], department_id=dept, name=f"Demo role {i}")
        tg_id = 81030 + i
        link(user, tg_id)
        text, keyboard = _show(user, tg_id)
        role_line = next(row for row in text.splitlines() if row.startswith("Role:"))
        assert expected in role_line
        assert all(
            other not in role_line
            for other_key, other in roles.items()
            if other_key != key and other_key not in ("employee",)
        )
        assert "Organization:" in text and "Account:" in text and keyboard["inline_keyboard"]
        assert user.email not in text
        if key == "finance_approver":
            members = admin.get("organizations/current/members").json()["items"]
            mid = next(m["membership_id"] for m in members if m["user_id"] == user.user_id)
            result = admin.put(
                f"organizations/current/members/{mid}/roles",
                {"assignments": [{"role": "employee"}]},
            )
            assert result.status_code == 200, result.text
            fresh, _ = _show(user, tg_id, "/whoami")
            assert "Finance approver" not in fresh and "Role: Employee" in fresh


def test_no_organization_is_invented_or_merged(admin):
    person = signup_login(admin.app, name="Separate profile")
    link(person, 81040)
    initial, _ = _show(person, 81040)
    assert "No active organization" in initial and "Role:" not in initial
    org2 = signup_login(admin.app)
    create_org(org2, "second-test-org")
    for owner, role in ((admin, "employee"), (org2, "office_manager")):
        invite = owner.post(
            "organizations/current/invitations",
            {
                "email": person.email,
                "roles": [{"role": role}],
            },
        )
        assert invite.status_code == 201, invite.text
        assert (
            person.post(
                "invitations/accept", {"token": invite.json()["token"]}, org=None
            ).status_code
            == 200
        )
    text, _ = _show(person, 81040, "/profiles")
    assert "No organization selected in Telegram" in text and "Second-Test-Org" in text
    assert "Role:" not in text


def test_profile_is_never_answered_in_group_or_for_unverified_user(admin):
    response = _update(admin, _private(81041, "/profile"))
    assert response.json()["outcome"] == "help_unlinked"
    link(admin, 81042)
    message = _private(81042, "/profile")
    message["chat"] = {"type": "supergroup", "id": -81042}
    assert _update(admin, message).json()["outcome"] == "ignored"
    with _sf()() as db:
        assert (
            db.scalar(
                select(telegram.TelegramMessage.id).where(
                    telegram.TelegramMessage.chat_id == -81042
                )
            )
            is None
        )
    assert (
        _update(admin, _private(81042, "/profile another-account")).json()["outcome"] == "ignored"
    )
