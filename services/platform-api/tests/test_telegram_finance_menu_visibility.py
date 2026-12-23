"""The private menu reflects real finance authorities, including temporary delegation."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core import telegram
from tests.conftest import add_member, iso
from tests.test_telegram import _private, _sf, _update, link, tg  # noqa: F401


def _has_approvals(api, tid):
    assert _update(api, _private(tid, "/menu")).json()["outcome"] == "help"
    with _sf()() as db:
        row = db.scalar(
            select(telegram.TelegramMessage)
            .where(telegram.TelegramMessage.chat_id == tid)
            .order_by(telegram.TelegramMessage.created_at.desc())
        )
        keys = [b for line in row.reply_markup["inline_keyboard"] for b in line]
        return [b["text"] for b in keys if b.get("callback_data", "").startswith("p:approvals:")]


def test_finance_approval_menu_tracks_delegation_revocation_and_module(admin, tg):  # noqa: F811
    fin = add_member(admin, roles=[{"role": "finance_approver"}])
    user = add_member(admin, roles=[{"role": "employee"}])
    t_fin, t_user = 897005, 897006
    link(fin, t_fin)
    link(user, t_user)
    assert _has_approvals(fin, t_fin) in (["Financial approvals"], ["Фінансові погодження"])
    assert not _has_approvals(user, t_user)
    now = datetime.now(UTC)
    d = fin.post(
        "finance/delegations",
        {
            "delegate_user_id": user.user_id,
            "starts_at": iso(now - timedelta(minutes=1)),
            "ends_at": iso(now + timedelta(hours=1)),
        },
    )
    assert d.status_code == 201, d.text
    assert _has_approvals(user, t_user)
    assert fin.post(f"finance/delegations/{d.json()['id']}/revoke").is_success
    assert not _has_approvals(user, t_user)
    assert admin.patch("modules/finance", {"enabled": False}).is_success
    assert not _has_approvals(fin, t_fin)
