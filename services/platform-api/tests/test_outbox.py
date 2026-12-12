import threading
from datetime import UTC, datetime, timedelta

import pytest

from app.core import outbox
from tests.conftest import add_member, create_org, drain, future, iso, signup_login, template_id


def _published_event(admin, invitees):
    ev = admin.post(
        "events",
        {
            "title": "Town hall",
            "template_id": template_id(admin, "training"),
            "starts_at": iso(future(48)),
        },
    ).json()
    admin.post(f"events/{ev['id']}/invitations", {"user_ids": [u.user_id for u in invitees]})
    assert admin.post(f"events/{ev['id']}/publish").status_code == 200
    return ev


def test_business_change_and_outbox_commit_together(admin):
    u = add_member(admin)
    _published_event(admin, [u])
    r = admin.get("outbox/deliveries", params={"event_type": "events.event_published"})
    (d,) = r.json()["items"]
    assert d["status"] == "PENDING" and d["consumer"] == "notifications.in_app"
    assert d["correlation_id"]
    assert drain()["delivered"] == 1
    items = u.get("notifications").json()["items"]
    assert [n["title"] for n in items] == ["Event published: Town hall"]


def test_failed_business_operation_emits_nothing(admin):
    ev = admin.post(
        "events",
        {
            "title": "Party",
            "template_id": template_id(admin, "corporate_party"),
            "starts_at": iso(future(48)),
        },
    ).json()
    assert admin.post(f"events/{ev['id']}/publish").status_code == 409
    assert admin.get("outbox/deliveries").json()["total"] == 0


def test_redelivery_and_replay_do_not_duplicate(admin):
    u = add_member(admin)
    _published_event(admin, [u])
    drain()
    d = admin.get("outbox/deliveries").json()["items"][0]
    r = admin.post(f"outbox/deliveries/{d['id']}/replay")
    assert r.status_code == 200 and r.json()["status"] == "PENDING"
    assert drain()["delivered"] == 1
    assert u.get("notifications").json()["total"] == 1


@pytest.fixture
def flaky():
    state = {"fail": True, "calls": 0}

    def handler(db, event, delivery):
        state["calls"] += 1
        if state["fail"]:
            raise RuntimeError("downstream unavailable")

    outbox.register_consumer(
        outbox.Consumer(
            "test.flaky", handler, frozenset({"events.event_published"}), max_attempts=3
        )
    )
    yield state
    outbox.unregister_consumer("test.flaky")


def test_retry_backoff_dead_letter_and_replay(admin, flaky):
    _published_event(admin, [])
    assert drain() == {"delivered": 1, "retried": 1, "dead": 0}  # in-app ok, flaky retried
    d = admin.get("outbox/deliveries", params={"status": "PENDING"}).json()["items"][0]
    assert d["consumer"] == "test.flaky" and d["attempts"] == 1
    assert "downstream unavailable" in d["last_error"]
    due = datetime.fromisoformat(d["next_attempt_at"])
    assert timedelta(seconds=7) < due - datetime.now(UTC) < timedelta(seconds=13)
    # Not due yet: nothing happens.
    assert drain() == {"delivered": 0, "retried": 0, "dead": 0}
    from app.core import db as dbmod

    later = datetime.now(UTC) + timedelta(hours=3)
    outbox.dispatch_once(dbmod._SessionLocal, now=later)
    outbox.dispatch_once(dbmod._SessionLocal, now=later + timedelta(hours=3))
    dead = admin.get("outbox/deliveries", params={"status": "DEAD"}).json()["items"]
    assert len(dead) == 1 and dead[0]["attempts"] == 3 and flaky["calls"] == 3
    flaky["fail"] = False
    admin.post(f"outbox/deliveries/{dead[0]['id']}/replay")
    assert drain()["delivered"] == 1
    assert admin.get("outbox/deliveries", params={"status": "DELIVERED"}).json()["total"] == 2


def test_parallel_dispatchers_do_not_double_process(admin):
    users = [add_member(admin, name=f"U{i}") for i in range(3)]
    for i in range(12):
        ev = admin.post(
            "events",
            {
                "title": f"E{i}",
                "template_id": template_id(admin, "training"),
                "starts_at": iso(future(48 + i)),
            },
        ).json()
        admin.post(f"events/{ev['id']}/invitations", {"user_ids": [u.user_id for u in users]})
        admin.post(f"events/{ev['id']}/publish")
    results = []
    threads = [threading.Thread(target=lambda: results.append(drain())) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(r["delivered"] for r in results) == 12
    for u in users:
        assert u.get("notifications").json()["total"] == 12


def test_outbox_is_admin_only_and_tenant_scoped(admin, app):
    u = add_member(admin)
    _published_event(admin, [u])
    assert u.get("outbox/deliveries").status_code == 403
    d = admin.get("outbox/deliveries").json()["items"][0]
    other = signup_login(app)
    create_org(other)
    assert other.get("outbox/deliveries").json()["total"] == 0
    assert other.post(f"outbox/deliveries/{d['id']}/replay").status_code == 404


def test_notifications_read_state_and_isolation(admin, app):
    u = add_member(admin)
    _published_event(admin, [u])
    drain()
    n = u.get("notifications", params={"unread_only": True}).json()["items"][0]
    assert u.post(f"notifications/{n['id']}/read").json()["read_at"]
    assert u.get("notifications", params={"unread_only": True}).json()["total"] == 0
    assert admin.post(f"notifications/{n['id']}/read").status_code == 404  # not theirs
    assert u.post("notifications/read-all").status_code == 204


def test_cancellation_notifies_participants(admin):
    u = add_member(admin)
    ev = _published_event(admin, [u])
    u.post(f"events/{ev['id']}/rsvp", {"status": "ACCEPTED"})
    admin.post(f"events/{ev['id']}/cancel", {"reason": "venue closed"})
    drain()
    titles = [n["title"] for n in u.get("notifications").json()["items"]]
    assert "Event cancelled: Town hall" in titles
