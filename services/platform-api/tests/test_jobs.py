"""Background jobs (ADR-0009). Time is injected through run_due(now=...)."""

import uuid
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from sqlalchemy import select, update

from app.core import db as dbmod
from app.core import outbox
from app.core.models import User
from app.core.outbox import OutboxDelivery, OutboxEvent
from app.core.scheduler import Job, JobState, register_job, run_due, unregister_job
from tests.conftest import TEST_URL, add_member, drain, future, iso, template_id
from tests.test_food import _order, _session, food  # noqa: F401 - fixture


def _sf():
    dbmod.get_engine()
    return dbmod._SessionLocal


def _event(api, starts, minutes=60, key="training"):
    r = api.post(
        "events",
        {
            "title": "Training",
            "template_id": template_id(api, key),
            "starts_at": iso(starts),
            "ends_at": iso(starts + timedelta(minutes=minutes)),
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _status(api, eid):
    return api.get(f"events/{eid}").json()["status"]


def test_lifecycle_start_complete_and_opt_out(admin):
    start = future(48)
    eid = _event(admin, start)
    draft = _event(admin, start)
    assert admin.post(f"events/{eid}/publish").status_code == 200
    r = run_due(_sf(), now=start + timedelta(minutes=1), only={"events.lifecycle"})
    assert r["events.lifecycle"] == {"started": 1, "completed": 0}
    assert _status(admin, eid) == "ACTIVE" and _status(admin, draft) == "DRAFT"
    r = run_due(_sf(), now=start + timedelta(minutes=61), only={"events.lifecycle"})
    assert r["events.lifecycle"] == {"started": 0, "completed": 1}
    assert _status(admin, eid) == "COMPLETED"

    # Organization that opted out keeps manual control.
    assert admin.patch("modules/events", {"settings": {"auto_lifecycle": False}}).status_code == 200
    eid2 = _event(admin, start)
    admin.post(f"events/{eid2}/publish")
    r = run_due(_sf(), now=start + timedelta(minutes=63), only={"events.lifecycle"})
    assert r["events.lifecycle"] == {"started": 0, "completed": 0}
    assert _status(admin, eid2) == "SCHEDULED"


def test_lifecycle_skips_straight_to_completed(admin):
    start = future(48)
    eid = _event(admin, start)
    admin.post(f"events/{eid}/publish")
    r = run_due(_sf(), now=start + timedelta(hours=5), only={"events.lifecycle"})
    assert r["events.lifecycle"] == {"started": 0, "completed": 1}
    assert _status(admin, eid) == "COMPLETED"


def _titles(api):
    return [n["title"] for n in api.get("notifications").json()["items"]]


def test_reminders_once_and_only_to_attendees(admin):
    start = future(48)
    eid = _event(admin, start)
    going, maybe, no, silent = (add_member(admin, name=n) for n in ("Go", "Maybe", "No", "Sil"))
    admin.post(
        f"events/{eid}/invitations", {"user_ids": [u.user_id for u in (going, maybe, no, silent)]}
    )
    admin.post(f"events/{eid}/publish")
    for u, s in ((going, "ACCEPTED"), (maybe, "TENTATIVE"), (no, "DECLINED")):
        assert u.post(f"events/{eid}/rsvp", {"status": s}).status_code == 200

    early = run_due(_sf(), now=start - timedelta(hours=30), only={"events.reminders"})
    assert early["events.reminders"] == {"sent": 0}
    r = run_due(_sf(), now=start - timedelta(hours=23), only={"events.reminders"})
    assert r["events.reminders"] == {"sent": 1}
    r = run_due(_sf(), now=start - timedelta(hours=22), only={"events.reminders"})
    assert r["events.reminders"] == {"sent": 0}  # recorded in event_reminders
    drain()
    assert sum(t.startswith("Reminder") for t in _titles(going)) == 1
    assert sum(t.startswith("Reminder") for t in _titles(maybe)) == 1
    assert not any(t.startswith("Reminder") for t in _titles(no) + _titles(silent))


def test_reminders_disabled_by_setting(admin):
    admin.patch("modules/events", {"settings": {"reminder_hours_before": 0}})
    start = future(48)
    eid = _event(admin, start)
    admin.post(f"events/{eid}/publish")
    r = run_due(_sf(), now=start - timedelta(hours=1), only={"events.reminders"})
    assert r["events.reminders"] == {"sent": 0}


def test_food_autoclose(food):  # noqa: F811
    f = food
    om, u = f["om"], f["users"][0]
    with_orders = _session(om, f)["id"]
    _order(u, with_orders, (f["items"]["Margherita"], 1))
    empty = _session(om, f)["id"]
    later = _session(om, f, deadline_at=iso(datetime.now(UTC) + timedelta(hours=10)))["id"]
    r = run_due(_sf(), now=datetime.now(UTC) + timedelta(hours=4), only={"food.autoclose"})
    assert r["food.autoclose"] == {"locked": 1, "cancelled": 1}
    s = om.get(f"food/sessions/{with_orders}").json()
    assert s["status"] == "LOCKED"
    s = om.get(f"food/sessions/{empty}").json()
    assert s["status"] == "CANCELLED" and s["status_reason"] == "no orders at deadline"
    assert om.get(f"food/sessions/{later}").json()["status"] == "OPEN"
    assert len(om.get(f"food/sessions/{with_orders}/summary").json()["groups"]) == 1


def test_outbox_retention_keeps_pending_and_dead(admin):
    org = uuid.UUID(admin.org)
    now = datetime.now(UTC)
    old = now - timedelta(days=31)
    sf = _sf()
    with sf() as db:
        ids = {}
        for name, status, created in (
            ("done_old", "DELIVERED", old),
            ("discarded_old", "DISCARDED", old),
            ("pending", "PENDING", old),
            ("dead", "DEAD", old),
            ("done_new", "DELIVERED", now),
            ("no_consumer", None, old),
        ):
            et = "events.event_published" if status else "test.nobody_listens"
            ev = outbox.emit(
                db, organization_id=org, event_type=et, payload={"event_id": str(uuid.uuid4())}
            )
            ev.created_at = created
            if status:
                db.execute(
                    update(OutboxDelivery)
                    .where(OutboxDelivery.event_id == ev.id)
                    .values(status=status)
                )
            ids[name] = ev.id
        db.commit()
    r = run_due(sf, now=now, only={"outbox.retention"})
    assert r["outbox.retention"]["deleted_events"] == 3
    with sf() as db:
        left = set(db.scalars(select(OutboxEvent.id).where(OutboxEvent.id.in_(ids.values()))))
    assert left == {ids["pending"], ids["dead"], ids["done_new"]}


def test_job_runs_once_per_interval_and_records_failures(admin):
    calls = []

    def boom(db, ctx):
        calls.append(ctx.now)
        db.add(JobState(name="test.side_effect", run_count=0, failure_count=0))
        db.flush()
        raise RuntimeError("vendor API down")

    register_job(Job("test.boom", timedelta(minutes=10), boom))
    try:
        t0 = datetime.now(UTC)
        r = run_due(_sf(), now=t0, only={"test.boom"})
        assert r["test.boom"].startswith("error: RuntimeError")
        assert run_due(_sf(), now=t0 + timedelta(minutes=5), only={"test.boom"}) == {}
        run_due(_sf(), now=t0 + timedelta(minutes=11), only={"test.boom"})
        assert len(calls) == 2
        with _sf()() as db:
            st = db.get(JobState, "test.boom")
            assert (st.last_status, st.run_count, st.failure_count) == ("FAILED", 2, 2)
            assert "vendor API down" in st.last_error
            # the failed job's own writes were rolled back (savepoint)
            assert db.get(JobState, "test.side_effect") is None
    finally:
        unregister_job("test.boom")


def test_locked_job_is_skipped(admin):
    url = TEST_URL.replace("+psycopg", "")
    with psycopg.connect(url) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('job:events.lifecycle', 0))")
        r = run_due(_sf(), only={"events.lifecycle"})
        assert r == {"events.lifecycle": "skipped"}
        conn.rollback()
    r = run_due(_sf(), only={"events.lifecycle"})
    assert r["events.lifecycle"] == {"started": 0, "completed": 0}


def test_platform_jobs_endpoint(admin):
    assert admin.get("platform/jobs").status_code == 403
    run_due(_sf(), only={"outbox.retention"})
    with _sf()() as db:
        db.execute(
            update(User)
            .where(User.id == uuid.UUID(admin.user_id))
            .values(is_platform_operator=True)
        )
        db.commit()
    r = admin.get("platform/jobs", org=None)
    assert r.status_code == 200, r.text
    jobs = {j["name"]: j for j in r.json()}
    assert {"events.lifecycle", "events.reminders", "food.autoclose", "outbox.retention"} <= set(
        jobs
    )
    assert jobs["outbox.retention"]["last_status"] == "OK"
    assert jobs["outbox.retention"]["run_count"] == 1
    assert jobs["food.autoclose"]["run_count"] == 0


@pytest.fixture(autouse=True)
def _app_loaded(app):
    """Jobs are registered by create_app()."""
    return app
