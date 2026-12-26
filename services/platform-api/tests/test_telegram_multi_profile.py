"""Actual Web/Telegram routing with isolated PostgreSQL and synthetic identities."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core import telegram
from app.core import telegram_profile_grants as profiles
from app.core.config import get_settings
from tests.conftest import PASSWORD, Api, add_member, create_department, create_org, signup_login
from tests.test_telegram import _private, _published, _sf, _update, init_data, link, tg  # noqa: F401

TG = 481031
pytestmark = pytest.mark.usefixtures("tg")


@pytest.fixture
def stage(app, monkeypatch):
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_MULTI_PROFILE_ENABLED", "true")
    get_settings.cache_clear()
    yield app
    get_settings.cache_clear()


def _current():
    with _sf()() as db:
        result = profiles.actor(db, TG)
        db.commit()
        return result


def _sign_in_again(api):
    another = Api(api.app, api.email)
    r = another.post("auth/login", {"email": api.email, "password": PASSWORD}, org=None)
    assert r.status_code == 200
    another.csrf = r.json()["csrf_token"]
    return another


def _options(api):
    r = _update(api, _private(TG, "/profiles"))
    assert r.status_code == 200 and r.json()["outcome"] == "profile_choices", r.text
    with _sf()() as db:
        msg = db.scalar(
            select(telegram.TelegramMessage)
            .where(telegram.TelegramMessage.chat_id == TG)
            .order_by(telegram.TelegramMessage.created_at.desc())
        )
        return {
            b["text"]: b["callback_data"]
            for row in msg.reply_markup["inline_keyboard"]
            for b in row
        }


def _issue(web):
    r = web.post("me/telegram/link-code", org=None)
    assert r.status_code == 201, r.text
    return r.json()["deep_link"].split("start=")[1]


def _claim(api, code):
    r = _update(api, _private(TG, "/start " + code))
    assert r.status_code == 200 and r.json()["outcome"] == "claimed", r.text


def _confirmed(api):
    r = api.post("me/telegram/confirm", org=None)
    assert r.status_code == 200, r.text
    return r.json()["linked"]


def _button(api, profile_name):
    return next(v for k, v in _options(api).items() if k.startswith(profile_name + " · "))


def _rsvp_data(api, eid):
    import base64

    key = base64.urlsafe_b64encode(uuid.UUID(eid).bytes).decode().rstrip("=")
    r = _update(api, _private(TG, f"/start ofg_y_{key}"))
    assert r.json()["outcome"] == "group_rsvp_preview", r.text
    with _sf()() as db:
        msg = db.scalar(
            select(telegram.TelegramMessage)
            .where(telegram.TelegramMessage.chat_id == TG)
            .order_by(telegram.TelegramMessage.created_at.desc())
        )
        return msg.reply_markup["inline_keyboard"][0][0]["callback_data"]


def _tap(api, data):
    callback = {
        "id": str(uuid.uuid4()),
        "from": {"id": TG, "is_bot": False},
        "message": {"message_id": 1, "chat": {"id": TG, "type": "private"}},
        "data": data,
    }
    return _update(api, callback_query=callback).json()["outcome"]


def test_real_profiles_two_password_sessions_two_tenants_and_locked_delivery(stage):
    a = signup_login(stage, name="First profile")
    create_org(a, "first-atlas-demo")
    b_admin = signup_login(stage)
    create_org(b_admin, "second-demo")
    b = add_member(b_admin, roles=[{"role": "employee"}], name="Second profile")
    link(a, TG)
    first = _current()
    cmd = a.post("telegram/destinations/link-code").json()["command"]
    gmsg = _private(TG, cmd)
    gmsg["chat"] = {"id": -48103, "type": "supergroup", "title": "Demo"}
    assert _update(a, gmsg).json()["outcome"] == "connected"
    before = a.get("telegram/destinations").json()
    mini = Api(stage, "local@example.invalid")
    minted = mini.post("auth/telegram/mini-app", {"init_data": init_data(TG)}, org=None)
    assert minted.status_code == 200, minted.text
    mini.csrf = minted.json()["csrf_token"]
    code = _issue(b)
    assert b.post("me/telegram/confirm", org=None).status_code in (403, 409)
    _claim(a, code)
    assert _sign_in_again(b).post("me/telegram/confirm", org=None).status_code == 403
    assert _confirmed(b)["active_profile"] is False and _current() == first
    event = _published(a, [], title="Native account event")
    old = _rsvp_data(a, event["id"])
    with _sf()() as db:
        telegram.queue(
            db,
            chat_id=TG,
            kind="DIRECT",
            user_id=first.user_id,
            organization_id=uuid.UUID(a.org),
            text="Private profile A only",
        )
        db.commit()
    data = _button(a, "Second profile")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda x: _tap(x, data), [Api(stage, a.email), Api(stage, a.email)])
        )
    assert sorted(results) == ["profile_choice_expired", "profile_switched"], results
    new = _current()
    assert (
        new.account_id == first.account_id
        and new.epoch == first.epoch + 1
        and str(new.user_id) == b.user_id
        and str(new.org_id) == b.org
    )
    assert mini.get("auth/me", org=None).status_code == 401
    assert b.get("auth/me", org=None).status_code == 200
    assert _tap(a, old) == "ignored"
    assert _tap(a, _button(a, "First profile")) == "profile_switched"
    assert _current().epoch == new.epoch + 1 and _tap(a, old) == "ignored"
    assert _tap(a, _rsvp_data(a, event["id"])) == "rsvp_updated"
    assert a.get(f"events/{event['id']}/participants").json()["summary"]["ACCEPTED"] == 1
    telegram.send_due(_sf(), limit=120)
    with _sf()() as db:
        row = db.scalar(
            select(telegram.TelegramMessage).where(
                telegram.TelegramMessage.text == "Private profile A only"
            )
        )
        assert row.status == "SUPPRESSED" and row.attempts == 0
    assert a.get("telegram/destinations").json() == before


def test_unlink_active_leaves_dormant_other_proven_profile(stage):
    a = signup_login(stage, name="First")
    create_org(a, "primary-test")
    b = add_member(a, name="Second")
    link(a, TG)
    _claim(a, _issue(b))
    _confirmed(b)
    st = _current()
    assert a.delete("me/telegram", org=None).status_code == 204
    assert a.get("me/telegram", org=None).json()["linked"] is None
    assert b.get("me/telegram", org=None).json()["linked"]["active_profile"] is False
    with _sf()() as db:
        assert db.get(telegram.TelegramAccount, st.account_id) is None
    assert _tap(a, _button(a, "Second")) == "profile_switched"
    now = _current()
    assert (
        now.account_id == st.account_id and str(now.user_id) == b.user_id and now.epoch > st.epoch
    )
    assert b.get("me/telegram", org=None).json()["linked"]["active_profile"] is True


def test_real_switch_among_six_independently_authenticated_roles(stage):
    admin = signup_login(stage, name="Demo admin")
    create_org(admin, "six-role-demo")
    link(admin, TG)
    dept = create_department(admin, "Operations")
    accounts = [(admin, "Demo admin", "Organization administrator")]
    for key, label in [
        ("employee", "Employee"),
        ("event_organizer", "Event organizer"),
        ("office_manager", "Office manager"),
        ("finance_approver", "Finance approver"),
        ("department_manager", "Department manager"),
    ]:
        role = {"role": key}
        if key == "department_manager":
            role["department_id"] = dept
        name = "Demo " + key
        user = add_member(admin, roles=[role], department_id=dept, name=name)
        _claim(admin, _issue(user))
        _confirmed(user)
        accounts.append((user, name, label))
    for user, name, label in accounts:
        assert _tap(admin, _button(admin, name)) == "profile_switched"
        assert str(_current().user_id) == user.user_id
        assert _update(admin, _private(TG, "/profile")).json()["outcome"] == "native_profile"
        with _sf()() as db:
            text = db.scalar(
                select(telegram.TelegramMessage.text)
                .where(telegram.TelegramMessage.chat_id == TG)
                .order_by(telegram.TelegramMessage.created_at.desc())
            )
            role_line = next(x for x in text.splitlines() if x.startswith("Role:"))
            assert label in role_line
            for _, _, other in accounts:
                if other not in (label, "Employee"):
                    assert other not in role_line


def test_ai_job_and_confirmed_card_invalid_after_roundtrip(stage, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from app.channels import telegram_rsvp_grant as g
    from app.core import telegram_ai_channel as channel
    from app.core import telegram_ai_jobs as jobs
    from app.core.db import session_factory
    from app.modules.events.models import Event
    from tests.test_telegram_ai_jobs import enqueue

    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_ENABLED", "true")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_BASE_URL", "http://ai-agent:8100")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_SECRET", "s" * 48)
    get_settings.cache_clear()
    a = signup_login(stage, name="User A")
    create_org(a, "ai-scoped")
    link(a, TG)
    b = add_member(a, name="User B")
    _claim(a, _issue(b))
    _confirmed(b)
    ev = _published(a, [], title="Synthetic private AI RSVP")
    assert enqueue(982103, tg_id=TG) == "private_ai_queued"
    with session_factory().begin() as db:
        current = profiles.actor(db, TG)
        event = db.get(Event, uuid.UUID(ev["id"]))
        action = g.BoundAction(
            uuid.uuid4(),
            current.account_id,
            event.organization_id,
            current.user_id,
            event.id,
            event.version,
            g._participant_revision(None),
            "ACCEPTED",
            datetime.now(UTC) + timedelta(minutes=4),
        )
        card = g.create(db, tg_id=TG, action=action, locale="uk")
        assert card is not None and g.presented(db, card, chat_id=TG, message_id=657)
    assert _tap(a, _button(a, "User B")) == "profile_switched"
    assert _tap(a, _button(a, "User A")) == "profile_switched"

    def no_ai(*args, **kwargs):
        pytest.fail("superseded private work must not reach inference or a provider")

    monkeypatch.setattr(channel, "prepare_private", no_ai)
    assert jobs.process_one(session_factory()) == "suppressed"
    payload = {
        "from": {"id": TG, "is_bot": False},
        "message": {"message_id": 657, "chat": {"id": TG, "type": "private"}},
        "data": card.markup["inline_keyboard"][0][0]["callback_data"],
    }
    with session_factory().begin() as db:
        assert g.decide(db, callback=payload, confirm_at_ai=no_ai) == "ignored"
    assert a.get(f"events/{ev['id']}/participants").json()["summary"].get("ACCEPTED", 0) == 0


def test_erase_active_or_inactive_profile_only(stage):
    from app.core.erasure import erase

    admin = signup_login(stage)
    create_org(admin, "erasures")
    a = add_member(admin, name="Individual A")
    b = add_member(admin, name="Individual B")
    c = add_member(admin, name="Individual C")
    link(a, TG)
    for user in (b, c):
        _claim(a, _issue(user))
        _confirmed(user)
    original = _current()
    members = admin.get("organizations/current/members").json()["items"]
    for user in (c, a):
        m = next(x for x in members if x["user_id"] == user.user_id)
        assert (
            admin.patch(
                f"organizations/current/members/{m['membership_id']}", {"status": "DEACTIVATED"}
            ).status_code
            == 200
        )
        with _sf().begin() as db:
            assert erase(db, user.email) == uuid.UUID(user.user_id)
    assert b.get("me/telegram", org=None).json()["linked"]["active_profile"] is False
    assert len(_options(b)) == 1
    assert _tap(b, _button(b, "Individual B")) == "profile_switched"
    after = _current()
    assert after.account_id == original.account_id and str(after.user_id) == b.user_id


def test_toggle_off_does_not_revive_sensitive_callbacks_or_group_profile_commands(
    stage, monkeypatch
):
    a = signup_login(stage, name="A owner")
    create_org(a, "flags")
    link(a, TG)
    b = add_member(a, name="B owner")
    _claim(a, _issue(b))
    _confirmed(b)
    ev = _published(a, [], title="Private pending choice")
    sensitive = _rsvp_data(a, ev["id"])
    assert _tap(a, _button(a, "B owner")) == "profile_switched"
    assert _tap(a, _button(a, "A owner")) == "profile_switched"
    menu = _button(a, "B owner")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_MULTI_PROFILE_ENABLED", "false")
    get_settings.cache_clear()
    assert _tap(a, menu) == "ignored" and _tap(a, sensitive) == "ignored"
    msg = _private(TG, "/profiles")
    msg["chat"] = {"id": -88991, "type": "supergroup"}
    assert _update(a, msg).json()["outcome"] == "ignored"


def test_real_0022_upgrade_preserves_existing_account_group_and_legacy_session(stage, monkeypatch):
    from alembic import command
    from alembic.config import Config

    from app.core.db import reset_engine
    from tests.conftest import TEST_URL

    a = signup_login(stage, name="Legacy admin")
    create_org(a, "legacy-demo")
    link(a, TG)
    original = _current()
    cmd = a.post("telegram/destinations/link-code").json()["command"]
    group = _private(TG, cmd)
    group["chat"] = {"id": -45781, "type": "supergroup", "title": "Demo"}
    assert _update(a, group).json()["outcome"] == "connected"
    previous = a.get("telegram/destinations").json()
    cfg = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).parents[1] / "migrations"))
    cfg.attributes["database_url"] = TEST_URL
    reset_engine()
    command.downgrade(cfg, "0022")
    try:
        with _sf()() as db:
            preserved = db.get(telegram.TelegramAccount, original.account_id)
            assert preserved.user_id == original.user_id and preserved.telegram_user_id == TG
    finally:
        reset_engine()
        command.upgrade(cfg, "head")
        reset_engine()
    assert _current() == original
    assert a.get("telegram/destinations").json() == previous
    assert a.get("auth/me", org=None).status_code == 200  # ordinary legacy session is preserved
    button = _button(a, "Legacy admin")
    assert (
        _tap(a, button) == "profile_legacy_sessions"
    )  # deliberate legacy reauth, not an assumption
    assert a.post("auth/logout", org=None).status_code == 204
    assert _tap(a, button) == "profile_switched"


def test_food_clear_confirmed_only_for_current_generation(stage):
    from tests.test_telegram_food_native import _code, _last_confirmation, _order, _put
    from tests.test_telegram_group_announcements import _food, _vendor

    a = signup_login(stage, name="Actual food owner")
    create_org(a, "food-generation")
    link(a, TG)
    b = add_member(a, name="Other profile")
    _claim(a, _issue(b))
    _confirmed(b)
    vendor, item = _vendor(a)
    sid = _food(a, vendor, "Team lunch")
    _put(a, sid, [{"menu_item_id": item, "quantity": 2}])
    result = _update(a, _private(TG, f"/food_clear {_code(sid)}"))
    assert result.json()["outcome"] == "food_confirmation_required", result.text
    older, _ = _last_confirmation(TG)
    assert _tap(a, _button(a, "Other profile")) == "profile_switched"
    assert _tap(a, _button(a, "Actual food owner")) == "profile_switched"
    assert _tap(a, older) in ("ignored", "food_rejected")
    assert _order(a, sid)["lines"][0]["quantity"] == 2
    assert (
        _update(a, _private(TG, f"/food_clear {_code(sid)}")).json()["outcome"]
        == "food_confirmation_required"
    )
    fresh, _ = _last_confirmation(TG)
    assert fresh != older and _tap(a, fresh) == "food_order_cleared"
    assert not _order(a, sid)["lines"]


def test_one_profile_two_orgs_keeps_roles_separate(stage):
    a = signup_login(stage, name="Member")
    create_org(a, "first-scope")
    b = signup_login(stage, name="Second admin")
    create_org(b, "other-scope")
    invite = b.post(
        "organizations/current/invitations", {"email": a.email, "roles": [{"role": "employee"}]}
    )
    assert (
        invite.status_code == 201
        and a.post("invitations/accept", {"token": invite.json()["token"]}, org=None).status_code
        == 200
    )
    link(a, TG)
    choices = _options(a)
    assert len(choices) == 2
    assert _tap(a, choices["Member · Other-Scope"]) == "profile_switched"
    assert str(_current().org_id) == b.org
    assert _update(a, _private(TG, "/profile")).json()["outcome"] == "native_profile"
    with _sf()() as db:
        text = db.scalar(
            select(telegram.TelegramMessage.text)
            .where(telegram.TelegramMessage.chat_id == TG)
            .order_by(telegram.TelegramMessage.created_at.desc())
        )
        assert "Role: Employee" in text and "Organization administrator" not in text
    assert _tap(a, _options(a)["Member · First-Scope"]) == "profile_switched"
    assert str(_current().org_id) == a.org


def selected_member(stage):
    """One person in two organizations who chose the second one in Telegram."""
    first = signup_login(stage, name="Member")
    create_org(first, "home-org")
    second = signup_login(stage, name="Host")
    create_org(second, "host-org")
    invitation = second.post("organizations/current/invitations", {"email": first.email}).json()
    first.post("invitations/accept", {"token": invitation["token"]}, org=None)
    link(first, TG)
    assert _tap(first, _options(first)["Member · Host-Org"]) == "profile_switched"
    return first, second


def test_a_selected_profile_can_sign_in_and_use_account_endpoints(stage):
    person, host = selected_member(stage)
    mini = Api(stage, person.email)
    # Telegram dates initData in whole seconds; it must be newer than the switch.
    data = init_data(TG, age=-2)
    signed_in = mini.post("auth/telegram/mini-app", {"init_data": data}, org=None)
    assert signed_in.status_code == 200, signed_in.text
    mini.csrf = signed_in.json()["csrf_token"]
    memberships = mini.get("auth/me", org=None).json()["memberships"]
    assert [m["organization_id"] for m in memberships] == [host.org]
    assert mini.get("events", org=host.org).status_code == 200
    assert mini.get("events", org=person.org).status_code == 404
    status = {"status": "SUSPENDED", "reason": "not selected"}
    refused = mini.post("organizations/current/status", status, org=person.org)
    assert refused.status_code == 404, refused.text
    changed = mini.post(
        "auth/me/password",
        {"current_password": PASSWORD, "new_password": PASSWORD + " again"},
        org=None,
    )
    assert changed.status_code == 204, changed.text
