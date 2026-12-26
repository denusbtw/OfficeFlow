"""Normal verified webhook, existing AI worker, real model/service, existing Booking API.
Only Telegram network is simulated. No operator data or external Telegram access.
"""

import json
import os
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from app.channels import telegram_booking_cancel as op
from app.core import telegram_ai_jobs as jobs
from app.core.config import get_settings
from app.core.db import session_factory
from tests.conftest import Api, add_member, create_org, future, iso, signup_login
from tests.test_telegram import SECRET, _private, link, tg  # noqa: F401

pytestmark = pytest.mark.usefixtures("tg")


def make_booking(owner, admin, name, offset=0):
    r = admin.post("resources", {"resource_type": "ROOM", "name": name, "capacity": 4})
    assert r.status_code == 201
    start = future(48 + offset)
    b = owner.post(
        "bookings",
        {
            "resource_id": r.json()["id"],
            "starts_at": iso(start),
            "ends_at": iso(start + timedelta(minutes=45)),
            "purpose": "Synthetic private booking",
        },
    )
    assert b.status_code == 201, b.text
    return b.json()["id"]


@pytest.mark.skipif(
    os.environ.get("OFFICEFLOW_BOOKING_AI_TEST") != "isolated-loopback",
    reason="requires disposable PG and local model/AI peer",
)
@pytest.mark.parametrize("case", ["confirm", "dismiss", "expired", "epoch"])
def test_private_cancellation_real_workflow(admin, monkeypatch, case):
    from tests import test_telegram_multi_profile as multi

    if case == "epoch":
        monkeypatch.setenv("OFFICEFLOW_TELEGRAM_MULTI_PROFILE_ENABLED", "true")
        get_settings.cache_clear()
    user = add_member(admin, name="Original booking employee")
    tid = multi.TG if case == "epoch" else 473801 + ["confirm", "dismiss", "expired"].index(case)
    link(user, tid)
    bid = make_booking(user, admin, "Synthetic Cedar Lab")
    keep = make_booking(user, admin, "Synthetic Birch Room", 2)
    other = make_booking(admin, admin, "Synthetic Admin Room", 1)
    if case == "epoch":
        other_admin = signup_login(admin.app)
        create_org(other_admin, "independent-booking-org")
        other_owner = add_member(other_admin, name="Other booking employee")
        other_booking = make_booking(other_owner, other_admin, "Synthetic Second Tenant Room", 3)
        multi._claim(user, multi._issue(other_owner))
        assert multi._confirmed(other_owner)["active_profile"] is False
        assert str(multi._current().user_id) == user.user_id
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_AI_ENABLED", "true")
    monkeypatch.setattr(get_settings(), "telegram_mode", "live")
    sent = []
    acks = []

    def bot(req):
        body = json.loads(req.content)
        if req.url.path.endswith("/sendMessage"):
            assert body["chat_id"] == tid and "Synthetic Admin Room" not in body["text"]
            sent.append(body)
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {"message_id": 897, "chat": {"type": "private", "id": tid}},
                },
            )
        if req.url.path.endswith("/answerCallbackQuery"):
            acks.append(body)
            return httpx.Response(200, json={"ok": True, "result": True})
        pytest.fail("unexpected Telegram method")

    mock = httpx.MockTransport(bot)
    real = httpx.Client._transport_for_url

    def route(client, url):
        if url.host == "api.telegram.org":
            return mock
        if url.host not in {"127.0.0.1", "testserver", "localhost", "::1"}:
            pytest.fail("unexpected external request")
        return real(client, url)

    monkeypatch.setattr(httpx.Client, "_transport_for_url", route)

    def post(update):
        return user.client.post(
            "/api/v1/telegram/webhook",
            json=update,
            headers={"X-Telegram-Bot-Api-Secret-Token": SECRET},
        ).json()["outcome"]

    assert (
        post(
            {
                "update_id": 73001,
                "message": _private(
                    tid,
                    "/ai_cancel_booking Cancel only my reservation of Synthetic Cedar Lab, please.",
                ),
            }
        )
        == "private_ai_queued"
    )
    assert jobs.process_one(session_factory(), booking_cancel_consumer=op.deliver) == "sent"
    assert len(sent) == 1 and "Synthetic Cedar Lab" in sent[0]["text"]
    choice = sent[0]["reply_markup"]["inline_keyboard"][0][int(case == "dismiss")]["callback_data"]

    def click(uid, delta=0, mode="private"):
        return post(
            {
                "update_id": uid,
                "callback_query": {
                    "id": "test-booking",
                    "from": {"id": tid + delta, "is_bot": False},
                    "message": {"message_id": 897, "chat": {"id": tid + delta, "type": mode}},
                    "data": choice,
                },
            }
        )

    assert click(73002, mode="supergroup") == "ignored"
    assert click(73003, delta=15) == "ignored"
    if case == "expired":
        from datetime import UTC, datetime

        with session_factory().begin() as db:
            g = db.scalar(select(op.CancelGrant))
            g.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    if case == "epoch":
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        from app.core import telegram_profile_grants as profiles

        switched, at_lock, release = Event(), Event(), Event()
        first = multi._current()
        switch_token = multi._button(user, "Other booking employee")
        real_switch, real_lock = profiles.switch, profiles.lock

        def hold_before_switch_commit(*args, **kwargs):
            actor = real_switch(*args, **kwargs)
            # The real mutation has happened but the transaction still owns the TG lock.
            switched.set()
            assert release.wait(15), "test did not release a real switch"
            return actor

        def observe_lock(db, sender):
            if switched.is_set() and not release.is_set() and sender == tid:
                at_lock.set()
            return real_lock(db, sender)

        with monkeypatch.context() as patched, ThreadPoolExecutor(max_workers=2) as pool:
            patched.setattr(profiles, "switch", hold_before_switch_commit)
            patched.setattr(profiles, "lock", observe_lock)
            switching = pool.submit(multi._tap, Api(admin.app, user.email), switch_token)
            try:
                assert switched.wait(15), "profile did not acquire and update its scope"
                trying_old = pool.submit(click, 73006)
                assert at_lock.wait(15), "confirmation did not contend for the same scope"
            finally:
                release.set()
            assert switching.result(timeout=15) == "profile_switched"
            assert trying_old.result(timeout=15) == "ignored"
        assert str(multi._current().user_id) == other_owner.user_id
        assert (
            multi._tap(user, multi._button(user, "Original booking employee")) == "profile_switched"
        )
        restored = multi._current()
        assert restored.user_id == first.user_id and restored.epoch == first.epoch + 2
        second_status = other_owner.get("bookings?mine=true").json()["items"]
        assert next(x["status"] for x in second_status if x["id"] == other_booking) == "CONFIRMED"
    expected = {
        "confirm": "ai_booking_cancelled",
        "dismiss": "ai_booking_kept",
        "expired": "stale",
        "epoch": "ignored",
    }[case]
    assert click(73004) == expected and click(73004) == "duplicate" and click(73005) == "ignored"

    def statuses(api):
        return {b["id"]: b["status"] for b in api.get("bookings?mine=true").json()["items"]}

    assert statuses(user)[bid] == ("CANCELLED" if case == "confirm" else "CONFIRMED")
    assert statuses(user)[keep] == "CONFIRMED" and statuses(admin)[other] == "CONFIRMED"
    if case in ("confirm", "dismiss"):
        assert op.reconcile_one()


@pytest.mark.parametrize(
    "override",
    [
        {"user_id": "another-employee"},
        {"booked_for_user_id": "another-employee"},
        {"event_id": "corporate-event"},
        {"recurrence_group_id": "weekly"},
        {"kind": "EXTERNAL"},
        {"kind": "BLOCK"},
        {"external_sync": "SYNCED"},
        {"status": "CANCELLED"},
        {"is_shared_capacity": True},
    ],
)
def test_privileged_actor_cannot_expand_narrow_cancel_scope(override, monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    now = datetime.now(UTC)
    actor = SimpleNamespace(org_id="atlas", user_id="employee")
    fields = dict(
        organization_id="atlas",
        user_id="employee",
        booked_for_user_id=None,
        kind="RESERVATION",
        status="CONFIRMED",
        event_id=None,
        recurrence_group_id=None,
        is_shared_capacity=False,
        checked_in_at=None,
        external_sync=None,
        external_event_id=None,
        starts_at=now + timedelta(days=1),
    )
    monkeypatch.setattr(
        op.service,
        "get_resource",
        lambda *_a, **_k: pytest.fail("Excluded booking reached resource lookup"),
    )
    assert op._label(None, actor, SimpleNamespace(**(fields | override)), now) is None
