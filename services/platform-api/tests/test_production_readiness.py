"""Comprehensive tests for all reengineering v1 production-readiness fixes and features:
Core security & ops, full employee offboarding cascade, Events, Booking, Food, Finance."""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import text, update

from app import worker
from app.core import api_auth, mailer, telegram
from app.core import db as dbmod
from app.core.clock import local_today
from app.core.config import get_settings
from app.core.models import Invitation
from app.core.scheduler import run_due
from tests.conftest import (
    add_member,
    create_department,
    drain,
    future,
    iso,
    template_id,
)
from tests.test_telegram import link
from tests.test_telegram import tg as tg


def _sf():
    dbmod.get_engine()
    return dbmod._SessionLocal


def _mid(admin, user) -> str:
    members = admin.get("organizations/current/members", params={"limit": 200}).json()["items"]
    return next(m["membership_id"] for m in members if m["user_id"] == user.user_id)


# ------------------------------------------------------------------ Core Security & Ops


def test_last_admin_guard_rejects_department_scoped_org_admin(admin):
    dept = create_department(admin, "Eng")
    emp = add_member(admin, department_id=dept)
    mid = _mid(admin, emp)
    r = admin.put(
        f"organizations/current/members/{mid}/roles",
        {"assignments": [{"role": "org_admin", "department_id": dept}]},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "role_not_department_scoped"
    r = admin.put(
        f"organizations/current/members/{mid}/roles",
        {"assignments": [{"role": "employee", "department_id": dept}]},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "role_not_department_scoped"


def test_invitation_auto_expiry_list_and_revoke(admin):
    r1 = admin.post("organizations/current/invitations", {"email": "reinvite@example.com"})
    assert r1.status_code == 201
    inv_id = r1.json()["id"]
    # Duplicate pending still 409 while unexpired
    assert (
        admin.post(
            "organizations/current/invitations", {"email": "reinvite@example.com"}
        ).status_code
        == 409
    )
    # Expire it in DB -> re-inviting succeeds automatically instead of permanent lockout
    with _sf()() as db:
        db.execute(
            update(Invitation)
            .where(Invitation.id == uuid.UUID(inv_id))
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
        db.commit()
    r2 = admin.post("organizations/current/invitations", {"email": "reinvite@example.com"})
    assert r2.status_code == 201
    inv2_id = r2.json()["id"]

    # List & revoke
    listed = admin.get("organizations/current/invitations").json()
    by_id = {x["id"]: x for x in listed}
    assert by_id[inv_id]["status"] == "EXPIRED"
    assert by_id[inv2_id]["status"] == "PENDING"
    rev = admin.post(f"organizations/current/invitations/{inv2_id}/revoke")
    assert rev.status_code == 200 and rev.json()["status"] == "REVOKED"
    # Can invite again after revoke
    assert (
        admin.post(
            "organizations/current/invitations", {"email": "reinvite@example.com"}
        ).status_code
        == 201
    )


def test_member_directory_redaction_for_plain_employee_and_token(admin):
    from tests.test_api_tokens import Bot

    emp = add_member(admin, name="Plain Emp")
    departed = add_member(admin, name="Departed Emp")
    admin.patch(f"organizations/current/members/{_mid(admin, departed)}", {"status": "DEACTIVATED"})

    # Admin sees deactivated + roles
    admin_list = admin.get("organizations/current/members").json()["items"]
    assert any(m["user_id"] == departed.user_id for m in admin_list)
    assert any(m["roles"] for m in admin_list)

    # Plain employee does NOT see deactivated members and roles are redacted
    emp_list = emp.get("organizations/current/members").json()["items"]
    assert all(m["user_id"] != departed.user_id for m in emp_list)
    assert all(m["roles"] == [] for m in emp_list)

    # API token without directory scope gets 403; token with events.view_organization succeeds
    tok_no = admin.post("api-tokens", {"name": "b1", "scopes": ["bookings.create"]}).json()["token"]
    tok_ok = admin.post(
        "api-tokens", {"name": "b2", "scopes": ["events.view_organization"]}
    ).json()["token"]
    assert Bot(admin.app, tok_no).get("organizations/current/members").status_code == 403
    assert Bot(admin.app, tok_ok).get("organizations/current/members").status_code == 200


def test_auth_ip_rate_limiter_and_revoke_sessions(admin, monkeypatch):
    api_auth.reset_auth_rate_limits()
    monkeypatch.setattr(get_settings(), "auth_rate_limit_per_minute", 2)
    try:
        r1 = admin.post(
            "auth/login", {"email": "nope@example.com", "password": "wrongpassword"}, org=None
        )
        r2 = admin.post(
            "auth/login", {"email": "nope@example.com", "password": "wrongpassword"}, org=None
        )
        r3 = admin.post(
            "auth/login", {"email": "nope@example.com", "password": "wrongpassword"}, org=None
        )
        assert r1.status_code == 401 and r2.status_code == 401
        assert r3.status_code == 429 and int(r3.headers["Retry-After"]) >= 1
    finally:
        monkeypatch.setattr(get_settings(), "auth_rate_limit_per_minute", 0)
        api_auth.reset_auth_rate_limits()

    # Admin revokes member sessions
    emp = add_member(admin)
    assert emp.get("organizations/current").status_code == 200
    rev = admin.post(f"organizations/current/members/{_mid(admin, emp)}/revoke-sessions")
    assert rev.status_code == 200 and rev.json()["revoked"] >= 1
    assert emp.get("organizations/current").status_code == 401


def test_department_crud_cycle_check_and_org_suspend_reactivate(admin):
    d1 = create_department(admin, "Root")
    d2 = admin.post("departments", {"name": "Child", "parent_id": d1}).json()["id"]
    # Cycle check: d1 -> parent d2 must fail 422
    r = admin.patch(f"departments/{d1}", {"parent_id": d2})
    assert r.status_code == 422 and r.json()["error"]["code"] == "department_cycle"
    # Rename works
    assert (
        admin.patch(f"departments/{d2}", {"name": "Child Renamed"}).json()["name"]
        == "Child Renamed"
    )
    # Cannot delete parent with child
    assert admin.request("DELETE", f"departments/{d1}").status_code == 409
    # Delete leaf succeeds
    assert admin.request("DELETE", f"departments/{d2}").status_code == 204
    assert admin.request("DELETE", f"departments/{d1}").status_code == 204

    # Suspend & reactivate organization
    assert (
        admin.post(
            "organizations/current/status", {"status": "SUSPENDED", "reason": "billing"}
        ).json()["status"]
        == "SUSPENDED"
    )
    assert admin.get("organizations/current").status_code == 403
    assert (
        admin.post("organizations/current/status", {"status": "ACTIVE"}).json()["status"]
        == "ACTIVE"
    )
    assert admin.get("organizations/current").status_code == 200


def test_partial_module_settings_merge_and_outbox_dlq_ops(admin):
    assert (
        admin.patch("modules/events", {"settings": {"require_approval_for_all": True}}).status_code
        == 200
    )
    r = admin.patch("modules/events", {"settings": {"max_capacity": 50}})
    assert r.status_code == 200
    # Previous setting preserved!
    assert r.json()["settings"]["require_approval_for_all"] is True
    assert r.json()["settings"]["max_capacity"] == 50

    # Turn require_approval_for_all back off while keeping max_capacity
    r2 = admin.patch("modules/events", {"settings": {"require_approval_for_all": False}})
    assert r2.status_code == 200
    assert r2.json()["settings"]["require_approval_for_all"] is False
    assert r2.json()["settings"]["max_capacity"] == 50

    # Outbox payload included, replay PENDING -> 409, replay-dead & discard
    ev = admin.post(
        "events",
        {
            "title": "DLQ test",
            "template_id": template_id(admin, "training"),
            "starts_at": iso(future(48)),
        },
    ).json()
    assert admin.post(f"events/{ev['id']}/publish").status_code == 200
    item = admin.get("outbox/deliveries").json()["items"][0]
    assert item["payload"]["event_id"] == ev["id"]
    assert admin.post(f"outbox/deliveries/{item['id']}/replay").status_code == 409

    # Mark DEAD in DB to test discard and bulk replay-dead
    with _sf()() as db:
        db.execute(
            text("UPDATE integration.outbox_deliveries SET status='DEAD' WHERE id=:id"),
            {"id": item["id"]},
        )
        db.commit()
    r = admin.post("outbox/deliveries/replay-dead")
    assert r.status_code == 200 and r.json()["replayed"] == 1
    with _sf()() as db:
        db.execute(
            text("UPDATE integration.outbox_deliveries SET status='DEAD' WHERE id=:id"),
            {"id": item["id"]},
        )
        db.commit()
    d = admin.post(f"outbox/deliveries/{item['id']}/discard")
    assert d.status_code == 200 and d.json()["status"] == "DISCARDED"


def test_webhook_ssrf_scheme_check_idempotency_and_worker_resilience(admin, monkeypatch):
    from app.core import webhooks

    monkeypatch.setattr(get_settings(), "webhook_internal_targets", "n8n:5678")
    # Non-http(s) scheme rejected BEFORE internal_webhook_targets bypass!
    r = admin.post(
        "webhooks",
        {"url": "file://n8n:5678/etc/passwd", "event_types": ["events.event_published"]},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "webhook_url_scheme"
    # Valid http internal target allowed
    sub = admin.post(
        "webhooks",
        {"url": "http://n8n:5678/hook", "event_types": ["events.event_published"]},
    )
    assert sub.status_code == 201
    sid = sub.json()["id"]

    # Idempotent rotate-secret & rotate API token
    rot1 = admin.post(f"webhooks/{sid}/rotate-secret", headers={"Idempotency-Key": "rot-wh-1"})
    rot2 = admin.post(f"webhooks/{sid}/rotate-secret", headers={"Idempotency-Key": "rot-wh-1"})
    assert rot1.status_code == rot2.status_code == 200
    assert rot1.json()["secret"] == rot2.json()["secret"]
    assert rot2.headers["Idempotent-Replayed"] == "true"

    tok = admin.post("api-tokens", {"name": "rot", "scopes": ["events.create"]}).json()
    tr1 = admin.post(f"api-tokens/{tok['id']}/rotate", headers={"Idempotency-Key": "rot-tok-1"})
    tr2 = admin.post(f"api-tokens/{tok['id']}/rotate", headers={"Idempotency-Key": "rot-tok-1"})
    assert tr1.json()["token"] == tr2.json()["token"]
    assert tr2.headers["Idempotent-Replayed"] == "true"

    # Worker loop survives transient failures in any stage
    monkeypatch.setattr(
        worker, "dispatch_once", lambda s: (_ for _ in ()).throw(RuntimeError("db blip"))
    )
    monkeypatch.setattr(webhooks, "send_due", lambda s: {"delivered": 0, "retried": 0, "dead": 0})
    monkeypatch.setattr(worker, "send_due", lambda s: {"delivered": 0, "retried": 0, "dead": 0})
    monkeypatch.setattr(telegram, "send_due", lambda s: {"sent": 0, "retried": 0, "dead": 0})
    monkeypatch.setattr(mailer, "send_due", lambda s: {"sent": 0, "retried": 0, "dead": 0})
    assert worker.run_iteration(_sf(), scheduler_enabled=False) is False


def test_secrets_reencrypt_rotates_calendar_connections_and_pending_emails(admin, monkeypatch):
    import base64
    import os

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    k1 = base64.b64encode(os.urandom(32)).decode()
    k2 = base64.b64encode(os.urandom(32)).decode()
    monkeypatch.setenv("OFFICEFLOW_SECRETS_KEYS", f"old1:{k1}")
    monkeypatch.setenv("OFFICEFLOW_EMAIL_MODE", "console")
    get_settings.cache_clear()

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    conn = admin.post(
        "calendar-connections",
        {
            "name": "GCal",
            "provider": "GOOGLE",
            "credentials": {
                "type": "service_account",
                "client_email": "sa@proj.iam.gserviceaccount.com",
                "private_key": pem,
            },
        },
    )
    assert conn.status_code == 201
    admin.post("organizations/current/invitations", {"email": "rot@example.com"})

    # Rotate active key to new2
    monkeypatch.setenv("OFFICEFLOW_SECRETS_KEYS", f"new2:{k2},old1:{k1}")
    get_settings.cache_clear()
    res = run_due(_sf(), now=datetime.now(UTC) + timedelta(hours=1), only={"secrets.reencrypt"})
    out = res["secrets.reencrypt"]
    assert out["active_kid"] == "new2"
    assert out["email_messages"] == 1
    assert out["booking._reencrypt_calendar_connections"] == 1

    with _sf()() as db:
        cal_cred = db.execute(text("SELECT credentials FROM booking.calendar_connections")).scalar()
        email_body = db.execute(text("SELECT body FROM integration.email_messages")).scalar()
        assert cal_cred.startswith("enc:v1:new2:")
        assert email_body.startswith("enc:v1:new2:")
    get_settings.cache_clear()


# ------------------------------------------------------------------ Employee Offboarding Cascade


def test_full_employee_offboarding_cascade_and_approval_reassignment(admin, monkeypatch, tg):
    monkeypatch.setenv("OFFICEFLOW_EMAIL_MODE", "console")
    monkeypatch.setenv("OFFICEFLOW_TELEGRAM_MULTI_PROFILE_ENABLED", "true")
    get_settings.cache_clear()
    try:
        emp = add_member(admin, roles=[{"role": "finance_approver"}], name="Leaving Approver")
        requester = add_member(admin, name="Requester")
        deputy = add_member(admin, name="Deputy")

        # 1. Future booking by leaving employee
        room = admin.post("resources", {"resource_type": "ROOM", "name": "Room Off"}).json()["id"]
        bk = emp.post(
            "bookings",
            {"resource_id": room, "starts_at": iso(future(10)), "ends_at": iso(future(11))},
        ).json()["id"]

        # 2. Open food session order by leaving employee
        v = admin.post(
            "food/vendors", {"name": "Deli", "kind": "RESTAURANT", "currency": "UAH"}
        ).json()["id"]
        item = admin.post(f"food/vendors/{v}/menu", {"name": "Soup", "price_minor": 100_00}).json()[
            "id"
        ]
        fs = admin.post(
            "food/sessions",
            {
                "title": "Open Lunch",
                "vendor_ids": [v],
                "vendor_policy": "SINGLE",
                "funding": "EMPLOYEE",
                "deadline_at": iso(future(12)),
            },
        ).json()["id"]
        emp.put(f"food/sessions/{fs}/my-order", {"lines": [{"menu_item_id": item, "quantity": 1}]})

        # 3. Finance delegation + policy requiring ONLY finance_approver (so leaving deadlocks it!)
        cat = admin.post("finance/categories", {"name": "Travel"}).json()["id"]
        admin.post(
            "finance/policies",
            {
                "name": "FinOnly",
                "priority": 10,
                "currency": "UAH",
                "steps": [{"role": "finance_approver"}],
            },
        )
        now = datetime.now(UTC)
        deleg = emp.post(
            "finance/delegations",
            {
                "delegate_user_id": deputy.user_id,
                "starts_at": iso(now - timedelta(minutes=1)),
                "ends_at": iso(now + timedelta(days=5)),
            },
        ).json()["id"]
        req = requester.post(
            "finance/requests",
            {
                "title": "Flight",
                "category_id": cat,
                "estimated_amount_minor": 500_00,
                "expected_on": (date.today() + timedelta(days=5)).isoformat(),
            },
        ).json()["id"]
        requester.post(f"finance/requests/{req}/submit")

        # 4. Pending email & Telegram DM queued for leaving employee
        # The multi-profile transport accepts private DMs only for a legitimately linked actor.
        link(emp, 123456)
        with _sf()() as db:
            mailer.queue(
                db,
                to=emp.email,
                subject="Pending",
                body="hello",
                kind="NOTIFICATION",
                organization_id=uuid.UUID(admin.org),
                user_id=uuid.UUID(emp.user_id),
            )
            telegram.queue(
                db,
                chat_id=123456,
                text="Pending DM",
                kind="DIRECT",
                organization_id=uuid.UUID(admin.org),
                user_id=uuid.UUID(emp.user_id),
            )
            db.commit()
            assert (
                db.execute(
                    text(
                        "SELECT status FROM integration.telegram_messages "
                        "WHERE user_id=:u AND kind='DIRECT' AND text='Pending DM'"
                    ),
                    {"u": emp.user_id},
                ).scalar()
                == "PENDING"
            )

        # Execute offboarding
        r = admin.patch(
            f"organizations/current/members/{_mid(admin, emp)}", {"status": "DEACTIVATED"}
        )
        assert r.status_code == 200

        # Session revoked (emp has no other orgs) -> 401
        assert emp.get("auth/me", org=None).status_code == 401
        # Booking cancelled
        assert admin.get(f"bookings/{bk}").json()["status"] == "CANCELLED"
        # Open food order removed
        assert admin.get(f"food/sessions/{fs}/summary").json()["participants_total"] == 0
        # Delegation revoked
        with _sf()() as db:
            rev_at = db.execute(
                text("SELECT revoked_at FROM finance.delegations WHERE id=:id"), {"id": deleg}
            ).scalar()
            assert rev_at is not None
            em_st = db.execute(
                text("SELECT status FROM integration.email_messages WHERE user_id=:u"),
                {"u": emp.user_id},
            ).scalar()
            tg_st = db.execute(
                text(
                    "SELECT status FROM integration.telegram_messages "
                    "WHERE user_id=:u AND kind='DIRECT' AND text='Pending DM'"
                ),
                {"u": emp.user_id},
            ).scalar()
            assert em_st == "SUPPRESSED" and tg_st == "SUPPRESSED"

        # Admin notified of deadlocked approval & reassigns to org_admin to unblock
        drain()
        titles = [n["title"] for n in admin.get("notifications").json()["items"]]
        assert any("Approval deadlocked" in t for t in titles)
        reassigned = admin.post(
            f"finance/requests/{req}/reassign",
            {"role": "org_admin", "scope": "ORGANIZATION", "reason": "approver left"},
        )
        assert reassigned.status_code == 200
        assert admin.post(f"finance/requests/{req}/approve").json()["status"] == "APPROVED"
    finally:
        get_settings.cache_clear()


# ------------------------------------------------------------------ Events Fixes & Features


def test_events_waitlist_promotion_guests_reschedule_and_rejected_cancel(admin):
    # E2: cancel REJECTED event
    emp = add_member(admin, name="Organ")
    ev_rej = emp.post(
        "events",
        {
            "title": "Big Gala",
            "template_id": template_id(admin, "corporate_party"),
            "starts_at": iso(future(48)),
        },
    ).json()["id"]
    emp.post(f"events/{ev_rej}/submit")
    admin.post(f"events/{ev_rej}/reject", {"reason": "no budget"})
    assert emp.post(f"events/{ev_rej}/cancel").json()["status"] == "CANCELLED"

    # E3: agenda session shifts on reschedule, rejects shrink outside bounds
    ev = admin.post(
        "events",
        {
            "title": "Workshop",
            "template_id": template_id(admin, "training"),
            "starts_at": iso(future(48)),
            "ends_at": iso(future(50)),
            "capacity": 1,
        },
    ).json()
    eid = ev["id"]
    s1 = admin.post(
        f"events/{eid}/sessions",
        {"title": "Intro", "starts_at": iso(future(48, 30)), "ends_at": iso(future(49, 30))},
    )
    assert s1.status_code == 201
    etag = admin.get(f"events/{eid}").headers["ETag"]
    # Shift forward by 2 hours -> session shifts cleanly
    upd = admin.patch(
        f"events/{eid}",
        {"starts_at": iso(future(50)), "ends_at": iso(future(52))},
        headers={"If-Match": etag},
    )
    assert upd.status_code == 200
    shifted = admin.get(f"events/{eid}/sessions").json()[0]
    assert shifted["starts_at"].startswith(future(50, 30).strftime("%Y-%m-%dT%H"))
    # E11: event_updated emitted in outbox
    outbox_evs = admin.get(
        "outbox/deliveries", params={"event_type": "events.event_updated"}
    ).json()
    assert outbox_evs["total"] >= 1

    # Waiting list & auto-promotion + remove participant
    u1, u2 = add_member(admin, name="First"), add_member(admin, name="Waiter")
    admin.post(f"events/{eid}/publish")
    assert u1.post(f"events/{eid}/rsvp", {"status": "ACCEPTED"}).json()["rsvp_status"] == "ACCEPTED"
    # u2 joins waitlist via endpoint
    w = u2.post(f"events/{eid}/waitlist")
    assert w.status_code == 200 and w.json()["rsvp_status"] == "WAITLISTED"
    # Remove u1 -> u2 auto-promoted!
    assert admin.request("DELETE", f"events/{eid}/participants/{u1.user_id}").status_code == 204
    parts = {
        p["user_id"]: p["rsvp_status"]
        for p in admin.get(f"events/{eid}/participants").json()["items"]
    }
    assert parts[u1.user_id] == "CANCELLED"
    assert parts[u2.user_id] == "ACCEPTED"
    drain()
    assert any("Spot available" in n["title"] for n in u2.get("notifications").json()["items"])

    # External guests
    g = admin.post(
        f"events/{eid}/guests",
        {"full_name": "Jane Speaker", "email": "jane@ext.com", "company": "Acme"},
    )
    assert g.status_code == 201
    gid = g.json()["id"]
    assert len(admin.get(f"events/{eid}/guests").json()) == 1
    ci = admin.post(f"events/{eid}/guests/{gid}/check-in")
    assert ci.status_code == 200 and ci.json()["status"] == "CHECKED_IN"


# ------------------------------------------------------------------ Booking Fixes & Features


def test_booking_universal_types_floor_plans_shared_capacity_concurrency_and_features(
    admin, monkeypatch
):
    # Floor plan + universal resource types + shared capacity pool
    fp = admin.post(
        "floor-plans",
        {
            "name": "HQ Floor 3",
            "floor": "3",
            "width": 1200,
            "height": 800,
            "layout": {"zones": ["A"]},
        },
    )
    assert fp.status_code == 201
    fp_id = fp.json()["id"]
    assert len(admin.get("floor-plans").json()) == 1

    desk_pool = admin.post(
        "resources",
        {
            "resource_type": "WORKSTATION",
            "name": "Hot Desk Zone A",
            "floor": "3",
            "zone": "A",
            "floor_plan_id": fp_id,
            "map_x": 100,
            "map_y": 200,
            "capacity": 3,
            "is_shared_capacity": True,
        },
    )
    assert desk_pool.status_code == 201
    pool_id = desk_pool.json()["id"]

    # Concurrent shared-capacity race: 6 threads, capacity=3 -> exactly 3 succeed, 3 conflict!
    users = [add_member(admin, name=f"DeskUser{i}") for i in range(6)]
    barrier = threading.Barrier(len(users))
    codes = []

    def book_seat(u):
        c = u.clone()
        barrier.wait()
        r = c.post(
            "bookings",
            {"resource_id": pool_id, "starts_at": iso(future(14)), "ends_at": iso(future(15))},
        )
        codes.append(r.status_code)

    threads = [threading.Thread(target=book_seat, args=(u,)) for u in users]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(codes) == [201, 201, 201, 409, 409, 409]

    # Exclusive room: recurring, waitlist, ETag If-Match, past block rejected, private masking (B9)
    room = admin.post(
        "resources", {"resource_type": "PARKING", "name": "Spot P1", "capacity": 1}
    ).json()["id"]
    # B2: past block rejected
    assert (
        admin.post(
            "bookings/blocks",
            {
                "resource_id": room,
                "starts_at": iso(future(-72)),
                "ends_at": iso(future(-71)),
                "purpose": "past",
            },
        ).status_code
        == 422
    )
    # Idempotent block
    blk_body = {
        "resource_id": room,
        "starts_at": iso(future(20)),
        "ends_at": iso(future(21)),
        "purpose": "cleaning",
    }
    b1 = admin.post("bookings/blocks", blk_body, headers={"Idempotency-Key": "blk-1"})
    b2 = admin.post("bookings/blocks", blk_body, headers={"Idempotency-Key": "blk-1"})
    assert b1.status_code == b2.status_code == 201 and b1.json()["id"] == b2.json()["id"]

    # Recurring bookings
    rec = admin.post(
        "bookings/recurring",
        {
            "resource_id": room,
            "starts_at": iso(future(30)),
            "ends_at": iso(future(31)),
            "purpose": "Weekly sync",
            "freq": "WEEKLY",
            "interval": 1,
            "count": 3,
        },
    )
    assert rec.status_code == 201 and len(rec.json()) == 3

    # Waitlist auto-promotion on cancel
    u_a, u_b = users[0], users[1]
    bk = u_a.post(
        "bookings",
        {
            "resource_id": room,
            "starts_at": iso(future(10)),
            "ends_at": iso(future(11)),
            "purpose": "A",
        },
    )
    assert bk.status_code == 201
    etag = bk.headers["ETag"]
    bid = bk.json()["id"]
    wl = u_b.post(
        f"resources/{room}/waitlist",
        {"starts_at": iso(future(10)), "ends_at": iso(future(11)), "purpose": "B waits"},
    )
    assert wl.status_code == 201
    # Wrong If-Match -> 412
    assert u_a.post(f"bookings/{bid}/cancel", headers={"If-Match": '"999"'}).status_code == 412
    assert u_a.post(f"bookings/{bid}/cancel", headers={"If-Match": etag}).status_code == 200
    # Waitlisted user B is now automatically booked!
    b_bookings = u_b.get("bookings", params={"resource_id": room, "mine": True}).json()["items"]
    assert any(x["purpose"] == "B waits" and x["status"] == "CONFIRMED" for x in b_bookings)

    # Check-in & No-Show release job
    admin.patch(
        "modules/booking", {"settings": {"require_checkin": True, "checkin_grace_minutes": 10}}
    )
    now = datetime.now(UTC)
    ns_bk = u_a.post(
        "bookings",
        {
            "resource_id": room,
            "starts_at": iso(now + timedelta(minutes=2)),
            "ends_at": iso(now + timedelta(hours=1)),
            "purpose": "NoShow",
        },
    ).json()["id"]
    res = run_due(_sf(), now=now + timedelta(minutes=20), only={"booking.noshow"})
    assert res["booking.noshow"]["released"] == 1
    assert admin.get(f"bookings/{ns_bk}").json()["status"] == "NO_SHOW"
    drain()
    notices = u_a.get("notifications")
    assert notices.status_code == 200
    assert any(
        n["kind"] == "booking.no_show_released" and n["data"].get("booking_id") == ns_bk
        for n in notices.json()["items"]
    )

    # B9: private INVITE_ONLY event purpose masked for non-invited employee
    priv_ev = admin.post(
        "events",
        {
            "title": "Layoff Planning",
            "template_id": template_id(admin, "onboarding_session"),  # INVITE_ONLY
            "capabilities": ["booking"],
            "starts_at": iso(future(60)),
        },
    ).json()["id"]
    pb = admin.post(
        "bookings",
        {
            "resource_id": room,
            "starts_at": iso(future(60)),
            "ends_at": iso(future(61)),
            "purpose": "Secret HR review",
            "event_id": priv_ev,
        },
    ).json()["id"]
    seen_by_emp = u_a.get(f"bookings/{pb}").json()
    assert seen_by_emp["purpose"] == "Private event" and seen_by_emp["event_id"] is None

    # B10: /mock/* gated in production
    cid = admin.post("calendar-connections", {"name": "M", "provider": "MOCK"}).json()["id"]
    monkeypatch.setattr(get_settings(), "environment", "production")
    assert (
        admin.get(
            f"calendar-connections/{cid}/mock/events", params={"calendar_id": "x"}
        ).status_code
        == 404
    )
    monkeypatch.setattr(get_settings(), "environment", "development")


# ------------------------------------------------------------------ Food Fixes & Features


def test_food_delivery_fee_snapshot_price_preservation_allergens_subsidy_and_finance_sync(admin):
    om = add_member(admin, roles=[{"role": "office_manager"}], name="OM")
    u1 = add_member(admin, name="Eater1")
    u2 = add_member(admin, name="Eater2")

    # Vendor with delivery fee 50_00 + menu item with allergens
    v = om.post(
        "food/vendors",
        {"name": "Bistro", "kind": "RESTAURANT", "currency": "UAH", "delivery_fee_minor": 50_00},
    ).json()["id"]
    m1 = om.post(
        f"food/vendors/{v}/menu",
        {"name": "Pasta", "price_minor": 200_00, "allergens": ["gluten", "dairy"]},
    ).json()
    assert m1["allergens"] == ["gluten", "dairy"]
    # F9: MenuItemUpdate edits name & allergens
    upd = om.patch(f"food/menu-items/{m1['id']}", {"name": "Penne Pasta", "allergens": ["gluten"]})
    assert upd.status_code == 200 and upd.json()["name"] == "Penne Pasta"
    m2 = om.post(f"food/vendors/{v}/menu", {"name": "Salad", "price_minor": 100_00}).json()

    # F7: delivery_at < deadline_at rejected
    assert (
        om.post(
            "food/sessions",
            {
                "title": "Bad",
                "vendor_ids": [v],
                "vendor_policy": "SINGLE",
                "funding": "COMPANY",
                "deadline_at": iso(future(10)),
                "delivery_at": iso(future(9)),
            },
        ).status_code
        == 422
    )

    cat = admin.post("finance/categories", {"name": "Catering"}).json()["id"]
    sid = om.post(
        "food/sessions",
        {
            "title": "Team Meal",
            "vendor_ids": [v],
            "vendor_policy": "SINGLE",
            "funding": "COMPANY",
            "deadline_at": iso(future(10)),
            "delivery_at": iso(future(12)),
            "finance_category_id": cat,
        },
    ).json()["id"]

    # F2: u1 orders Pasta at 200_00; price raises to 350_00; u1 adds Salad -> Pasta keeps 200_00!
    u1.put(f"food/sessions/{sid}/my-order", {"lines": [{"menu_item_id": m1["id"], "quantity": 1}]})
    om.patch(f"food/menu-items/{m1['id']}", {"price_minor": 350_00})
    order = u1.put(
        f"food/sessions/{sid}/my-order",
        {
            "lines": [
                {"menu_item_id": m1["id"], "quantity": 1},
                {"menu_item_id": m2["id"], "quantity": 1},
            ]
        },
    ).json()
    assert order["items_minor"] == 300_00  # 200_00 preserved + 100_00 new!

    # Idempotent shared item
    sh_body = {
        "menu_item_id": m2["id"],
        "shares": [{"user_id": u1.user_id}, {"user_id": u2.user_id}],
    }
    s1 = u1.post(f"food/sessions/{sid}/shared-items", sh_body, headers={"Idempotency-Key": "sh-1"})
    s2 = u1.post(f"food/sessions/{sid}/shared-items", sh_body, headers={"Idempotency-Key": "sh-1"})
    assert s1.status_code == s2.status_code == 201 and s2.headers["Idempotent-Replayed"] == "true"

    # Lock session -> F1: mutate vendor delivery fee to 999_00 -> snapshot stays 50_00!
    om.post(f"food/sessions/{sid}/close")
    om.patch(f"food/vendors/{v}", {"delivery_fee_minor": 999_00})
    summ = om.get(f"food/sessions/{sid}/summary").json()
    assert summ["groups"][0]["delivery_fee_minor"] == 50_00
    assert summ["total_minor"] == 450_00  # 300 + 100 + 50

    # Finalize -> Approve -> Cancel Finance Request (FN3/F6) -> Session reverts to LOCKED!
    fin_req_id = om.post(f"food/sessions/{sid}/finalize").json()["finance_request_id"]
    admin.post(f"finance/requests/{fin_req_id}/approve")
    assert om.get(f"food/sessions/{sid}").json()["status"] == "READY_FOR_SUBMISSION"
    admin.post(f"finance/requests/{fin_req_id}/cancel", {"comment": "changed mind"})
    assert om.get(f"food/sessions/{sid}").json()["status"] == "LOCKED"

    # Re-finalize, approve, submit, confirm, partial-deliver, refund -> auto-recorded & adjusted!
    fin_req_id2 = om.post(f"food/sessions/{sid}/finalize").json()["finance_request_id"]
    admin.post(f"finance/requests/{fin_req_id2}/approve")
    gid = om.get(f"food/sessions/{sid}/summary").json()["groups"][0]["id"]
    om.post(f"food/groups/{gid}/submit")
    om.post(f"food/groups/{gid}/confirm", {"external_ref": "ORD-42"})
    assert (
        om.post(
            f"food/groups/{gid}/substitute",
            {
                "original_menu_item_id": m2["id"],
                "substitute_name": "Caesar Salad",
                "price_delta_minor": 0,
            },
        ).status_code
        == 204
    )
    assert (
        om.post(
            f"food/groups/{gid}/partial-deliver",
            {"delivered_amount_minor": 400_00, "note": "missing drink"},
        ).status_code
        == 204
    )
    assert om.get(f"food/sessions/{sid}").json()["status"] == "COMPLETED"
    # F3: ExpenseRecord auto-recorded and request completed!
    fin_req = admin.get(f"finance/requests/{fin_req_id2}").json()
    assert fin_req["status"] == "COMPLETED" and fin_req["actual_amount_minor"] == 400_00
    # Refund adjusts linked finance request!
    assert (
        om.post(
            f"food/groups/{gid}/refund", {"refund_minor": 50_00, "note": "cold pasta"}
        ).status_code
        == 204
    )
    assert admin.get(f"finance/requests/{fin_req_id2}").json()["actual_amount_minor"] == 350_00

    # F4: All groups failing cancels session
    sid_fail = om.post(
        "food/sessions",
        {
            "title": "Fail Test",
            "vendor_ids": [v],
            "vendor_policy": "SINGLE",
            "funding": "EMPLOYEE",
            "deadline_at": iso(future(10)),
        },
    ).json()["id"]
    u1.put(
        f"food/sessions/{sid_fail}/my-order", {"lines": [{"menu_item_id": m2["id"], "quantity": 1}]}
    )
    om.post(f"food/sessions/{sid_fail}/close")
    om.post(f"food/sessions/{sid_fail}/finalize")
    fgid = om.get(f"food/sessions/{sid_fail}/summary").json()["groups"][0]["id"]
    om.post(f"food/groups/{fgid}/submit")
    om.post(f"food/groups/{fgid}/fail", {"note": "restaurant closed"})
    assert om.get(f"food/sessions/{sid_fail}").json()["status"] == "CANCELLED"

    # Monthly employee subsidy limit
    admin.patch("modules/food", {"settings": {"monthly_subsidy_limit_minor": 100_00}})
    sid_cap = om.post(
        "food/sessions",
        {
            "title": "Capped",
            "vendor_ids": [v],
            "vendor_policy": "SINGLE",
            "funding": "COMPANY",
            "deadline_at": iso(future(10)),
        },
    ).json()["id"]
    r = u1.put(
        f"food/sessions/{sid_cap}/my-order", {"lines": [{"menu_item_id": m1["id"], "quantity": 1}]}
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "subsidy_limit_exceeded"


# ------------------------------------------------------------------ Finance Fixes & Features


def test_finance_budgets_adjustments_variance_csv_and_tax_adapters(admin):
    from app.modules.finance.notifications import format_minor

    # FN12: ISO currency minor-unit formatting
    assert format_minor(12345, "USD") == "123.45 USD"
    assert format_minor(500, "JPY") == "500 JPY"
    assert format_minor(12345, "KWD") == "12.345 KWD"

    dept = create_department(admin, "Eng")
    mgr = add_member(
        admin,
        roles=[{"role": "department_manager", "department_id": dept}],
        department_id=dept,
    )
    emp = add_member(admin, department_id=dept)
    cat = admin.post("finance/categories", {"name": "Cloud"}).json()["id"]
    today = date.today()
    day = (today + timedelta(days=5)).isoformat()

    # Budget CRUD + FN1: record_expense enforces Budget.limit_minor even with overspend tolerance!
    admin.patch("modules/finance", {"settings": {"overspend_tolerance_percent": 20}})
    bud = admin.post(
        "finance/budgets",
        {
            "name": "Eng Cloud",
            "department_id": dept,
            "category_id": cat,
            "currency": "UAH",
            "period_start": today.isoformat(),
            "period_end": (today + timedelta(days=30)).isoformat(),
            "limit_minor": 1_000_00,
        },
    ).json()
    assert len(admin.get("finance/budgets").json()) == 1
    assert (
        admin.patch(f"finance/budgets/{bud['id']}", {"name": "Eng Cloud Q4"}).json()["name"]
        == "Eng Cloud Q4"
    )
    # FN10: dept manager with department-scoped FINANCE_VIEW_REPORTS sees budgets & approvals
    assert mgr.get("finance/reports/budgets").status_code == 200
    assert mgr.get("finance/reports/approvals").status_code == 200

    # Request 1000_00, approve reduced to 950_00 (FN11), record 1050_00 -> exceeds budget -> 409!
    req = emp.post(
        "finance/requests",
        {
            "title": "=SUM(1,2) AWS",
            "category_id": cat,
            "estimated_amount_minor": 1_000_00,
            "expected_on": day,
        },
    ).json()
    rid = req["id"]
    emp.post(f"finance/requests/{rid}/submit")
    app_r = admin.post(f"finance/requests/{rid}/approve", {"approved_amount_minor": 950_00}).json()
    assert app_r["approved_amount_minor"] == 950_00

    # 1050_00 is within 20% tolerance (1140_00) but exceeds 1000_00 budget -> 409 budget_exceeded!
    over = emp.post(
        f"finance/requests/{rid}/expenses",
        {"amount_minor": 1_050_00, "currency": "UAH", "incurred_on": day},
    )
    assert over.status_code == 409 and over.json()["error"]["code"] == "budget_exceeded"

    # Record 900_00 with receipt metadata
    rec = emp.post(
        f"finance/requests/{rid}/expenses",
        {
            "amount_minor": 900_00,
            "currency": "UAH",
            "incurred_on": day,
            "receipt_ref": "s3://receipts/aws-1.pdf",
            "receipt_hash": "sha256:abc123",
        },
    )
    assert rec.status_code == 201 and rec.json()["receipt_ref"] == "s3://receipts/aws-1.pdf"
    emp.post(f"finance/requests/{rid}/complete")

    # Corrective adjustment & refund keep original ExpenseRecord immutable
    adj = admin.post(
        f"finance/requests/{rid}/adjustments",
        {"kind": "REFUND", "amount_minor": 100_00, "currency": "UAH", "reason": "credit memo"},
    )
    assert adj.status_code == 201 and adj.json()["amount_minor"] == -100_00
    assert admin.get(f"finance/requests/{rid}").json()["actual_amount_minor"] == 800_00
    assert admin.get(f"finance/requests/{rid}/expenses").json()[0]["amount_minor"] == 900_00

    # Variance report & formula-safe CSV export
    var = admin.get("finance/reports/variance").json()
    assert var[0]["approved_minor"] == 950_00 and var[0]["actual_minor"] == 800_00
    assert var[0]["variance_minor"] == -150_00
    csv_text = admin.get("finance/reports/export.csv").text
    assert "'=SUM(1,2) AWS" in csv_text and "REFUND" in csv_text

    # FN2: Cancelled/rejected excluded from estimated_minor & approved_minor in summary
    req2 = emp.post(
        "finance/requests",
        {
            "title": "Rejected",
            "category_id": cat,
            "estimated_amount_minor": 500_00,
            "expected_on": day,
        },
    ).json()["id"]
    emp.post(f"finance/requests/{req2}/submit")
    admin.post(f"finance/requests/{req2}/reject", {"comment": "no"})
    summ = admin.get("finance/reports/summary", params={"group_by": "category"}).json()
    assert summ[0]["estimated_minor"] == 1_000_00  # 500_00 rejected excluded!

    # Delete budget works
    assert admin.request("DELETE", f"finance/budgets/{bud['id']}").status_code == 204

    # Versioned effective-dated tax adapters: Decimal + ROUND_HALF_UP + unverified guard
    r_v1 = admin.post(
        "finance/tax-rules",
        {
            "country_code": "UA",
            "regime": "FOP_G3",
            "name": "UA FOP 5% draft",
            "effective_from": "2025-01-01",
            "effective_to": "2026-01-01",
            "rate_percent": "5.0000",
            "fixed_fee_minor": 100,
            "currency": "UAH",
            "is_verified_legal": False,
        },
    )
    assert r_v1.status_code == 201 and r_v1.json()["version"] == 1
    r_v2 = admin.post(
        "finance/tax-rules",
        {
            "country_code": "UA",
            "regime": "FOP_G3",
            "name": "UA FOP 5.5% verified 2026",
            "effective_from": "2026-01-01",
            "rate_percent": "5.5555",
            "fixed_fee_minor": 0,
            "currency": "UAH",
            "is_verified_legal": True,
            "legal_source": "Tax Code of Ukraine Art. 293",
        },
    )
    assert r_v2.status_code == 201 and r_v2.json()["version"] == 2

    # Unverified rule: estimation works with warning, official_filing=True is 403!
    est = admin.post(
        "finance/tax/calculate",
        {
            "country_code": "UA",
            "regime": "FOP_G3",
            "amount_minor": 10_000,
            "currency": "UAH",
            "on_date": "2025-06-15",
            "official_filing": False,
        },
    )
    assert est.status_code == 200
    assert est.json()["version"] == 1
    assert est.json()["tax_minor"] == 600  # 5% of 10000 = 500 + 100 fixed
    assert est.json()["is_verified_legal"] is False
    assert est.json()["unverified_warning"] is not None

    blocked = admin.post(
        "finance/tax/calculate",
        {
            "country_code": "UA",
            "regime": "FOP_G3",
            "amount_minor": 10_000,
            "currency": "UAH",
            "on_date": "2025-06-15",
            "official_filing": True,
        },
    )
    assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "unverified_tax_rule"

    # Verified rule in 2026: exact Decimal ROUND_HALF_UP (1000 * 5.5555 / 100 = 55.555 -> 56)
    v2_calc = admin.post(
        "finance/tax/calculate",
        {
            "country_code": "UA",
            "regime": "FOP_G3",
            "amount_minor": 1_000,
            "currency": "UAH",
            "on_date": "2026-06-15",
            "official_filing": True,
        },
    )
    assert v2_calc.status_code == 200
    assert v2_calc.json()["version"] == 2
    assert v2_calc.json()["tax_minor"] == 56
    assert v2_calc.json()["is_verified_legal"] is True
    assert v2_calc.json()["unverified_warning"] is None


def test_finance_fn4_fn5_fn6_fn9(admin):
    cat = admin.post("finance/categories", {"name": "Office"}).json()["id"]
    day = (date.today() + timedelta(days=5)).isoformat()

    # FN4: description=None rejected with 422
    req = admin.post(
        "finance/requests",
        {"title": "Pens", "category_id": cat, "estimated_amount_minor": 100_00, "expected_on": day},
    ).json()
    etag = admin.get(f"finance/requests/{req['id']}").headers["ETag"]
    r = admin.patch(
        f"finance/requests/{req['id']}", {"description": None}, headers={"If-Match": etag}
    )
    assert r.status_code == 422

    # FN5: allow_self_approval=True allows sole org_admin to submit & approve
    admin.patch("modules/finance", {"settings": {"allow_self_approval": True}})
    assert admin.post(f"finance/requests/{req['id']}/submit").status_code == 200
    assert admin.post(f"finance/requests/{req['id']}/approve").json()["status"] == "APPROVED"

    # FN6: multi-step policy rejects submit if step 2 has no eligible approver
    admin.patch("modules/finance", {"settings": {"allow_self_approval": False}})
    admin.post(
        "finance/policies",
        {
            "name": "TwoStepMissingFin",
            "priority": 50,
            "currency": "UAH",
            "steps": [{"role": "org_admin"}, {"role": "finance_approver"}],
        },
    )
    emp = add_member(admin)
    req2 = emp.post(
        "finance/requests",
        {
            "title": "Laptop",
            "category_id": cat,
            "estimated_amount_minor": 500_00,
            "expected_on": day,
        },
    ).json()["id"]
    r = emp.post(f"finance/requests/{req2}/submit")
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_eligible_approver"
    assert r.json()["error"]["details"]["position"] == 2

    # FN9: delegation to SERVICE account (API token) rejected
    tok = admin.post("api-tokens", {"name": "svc", "scopes": ["events.create"]}).json()
    now = datetime.now(UTC)
    r = admin.post(
        "finance/delegations",
        {
            "delegate_user_id": tok["service_user_id"],
            "starts_at": iso(now),
            "ends_at": iso(now + timedelta(days=1)),
        },
    )
    assert r.status_code == 422


def test_events_series_submit_null_guard_and_booking_quota_delegation(admin):
    # E4 + E5 + E6: approval-required series submit, null guard, invite_series validation
    emp = add_member(admin, name="SeriesOrg")
    s = emp.post(
        "event-series",
        {
            "title": "Monthly Gala",
            "template_id": template_id(admin, "corporate_party"),
            "start_local": (future(72).replace(tzinfo=None)).isoformat(),
            "recurrence": {"freq": "WEEKLY", "interval": 1, "count": 2},
        },
    )
    assert s.status_code == 201, s.text
    sid = s.json()["id"]
    etag = s.headers["ETag"]
    # E4: null description rejected
    assert (
        emp.patch(
            f"event-series/{sid}", {"description": None}, headers={"If-Match": etag}
        ).status_code
        == 422
    )
    # E5: submit_series transitions occurrences to PENDING_APPROVAL
    sub = emp.post(f"event-series/{sid}/submit")
    assert sub.status_code == 200
    assert all(o["status"] == "PENDING_APPROVAL" for o in sub.json()["occurrences"])
    # E6: invite_series validates unknown user even if needed
    assert (
        emp.post(f"event-series/{sid}/invitations", {"user_ids": [str(uuid.uuid4())]}).status_code
        == 422
    )

    # Booking delegated booking + quota enforcement
    room = admin.post("resources", {"resource_type": "ROOM", "name": "QuotaRoom"}).json()["id"]
    admin.patch("modules/booking", {"settings": {"max_active_bookings_per_user": 1}})
    b1 = admin.post(
        "bookings",
        {
            "resource_id": room,
            "starts_at": iso(future(10)),
            "ends_at": iso(future(11)),
            "booked_for_user_id": emp.user_id,
        },
    )
    assert b1.status_code == 201 and b1.json()["booked_for_user_id"] == emp.user_id
    # Second active booking for emp hits quota=1
    b2 = emp.post(
        "bookings",
        {"resource_id": room, "starts_at": iso(future(12)), "ends_at": iso(future(13))},
    )
    assert b2.status_code == 409 and b2.json()["error"]["code"] == "booking_quota_exceeded"


def test_budget_concurrency_race_and_secret_reencrypt_all_modules(admin, monkeypatch):
    from app.core import crypto

    # 1. Concurrent record_expense race under enforce_budgets=True
    admin.patch(
        "modules/finance",
        {"settings": {"enforce_budgets": True, "overspend_tolerance_percent": 15}},
    )
    cat = admin.post("finance/categories", {"name": "RaceCat"}).json()["id"]
    today = local_today("Europe/Kyiv")
    month_start = today.replace(day=1).isoformat()
    next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    month_end = (next_month - timedelta(days=1)).isoformat()
    b = admin.post(
        "finance/budgets",
        {
            "name": "RaceBudget",
            "category_id": cat,
            "currency": "UAH",
            "period_start": month_start,
            "period_end": month_end,
            "limit_minor": 10_500,
        },
    )
    assert b.status_code == 201, b.text
    requester = add_member(admin)
    r1 = requester.post(
        "finance/requests",
        {
            "title": "Race1",
            "category_id": cat,
            "estimated_amount_minor": 5_000,
            "expected_on": today.isoformat(),
        },
    ).json()["id"]
    r2 = requester.post(
        "finance/requests",
        {
            "title": "Race2",
            "category_id": cat,
            "estimated_amount_minor": 5_000,
            "expected_on": today.isoformat(),
        },
    ).json()["id"]
    for rid in (r1, r2):
        assert requester.post(f"finance/requests/{rid}/submit").status_code == 200
        assert admin.post(f"finance/requests/{rid}/approve").status_code == 200

    # Both approved at 5_000 (10_000 committed vs 10_500 budget, 10% overspend tol = 5_500).
    # Each concurrently records 5_400 (+400 over estimate):
    # First: 10_000 + 400 = 10_400 <= 10_500 (201)
    # Second: 10_400 + 400 = 10_800 > 10_500 (409 budget_exceeded)
    barrier = threading.Barrier(2)

    def _rec(rid: str) -> tuple[int, str | None]:
        barrier.wait()
        resp = admin.post(
            f"finance/requests/{rid}/expenses",
            {"amount_minor": 5_400, "currency": "UAH", "incurred_on": today.isoformat()},
        )
        code = None if resp.status_code == 201 else resp.json()["error"]["code"]
        return resp.status_code, code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(_rec, [r1, r2]))
    assert results == [(201, None), (409, "budget_exceeded")]

    # 2. secrets.reencrypt rotates email_messages AND booking.calendar_connections
    monkeypatch.setattr(get_settings(), "email_mode", "log")
    admin.post(
        "organizations/current/invitations",
        {"email": "reenc-test@example.com", "roles": [{"role": "employee"}]},
    )
    from app.modules.booking import providers

    conn = admin.post("calendar-connections", {"name": "MockCal", "provider": "MOCK"})
    assert conn.status_code == 201, conn.text
    cid = uuid.UUID(conn.json()["id"])
    with _sf()() as db:
        db.execute(
            text("UPDATE booking.calendar_connections SET credentials=:enc WHERE id=:id"),
            {
                "enc": crypto.encrypt('{"token":"sec-abc"}', providers.credentials_aad(cid)),
                "id": cid,
            },
        )
        db.commit()
    old_ring = get_settings().secrets_keys
    new_ring = f"k9:{crypto.generate_key()},{old_ring}"
    monkeypatch.setattr(get_settings(), "secrets_keys", new_ring)
    res = run_due(_sf(), only={"secrets.reencrypt"})["secrets.reencrypt"]
    assert res["active_kid"] == "k9"
    assert res.get("email_messages", 0) >= 1
    assert any(k.startswith("booking.") and v >= 1 for k, v in res.items())
