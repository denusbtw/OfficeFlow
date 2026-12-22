"""End-to-end cross-module, high-concurrency, offboarding, module independence,
third-party plugin, webhook/calendar outage recovery, and migration upgrade tests
covering Scenarios 1, 2, 4, 5, 6, 7, 8, 9, 11, 12, and 15 against real PostgreSQL."""

from __future__ import annotations

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core import db as dbmod
from app.core import modules, webhooks
from app.core.clock import local_today
from app.core.config import get_settings
from app.core.outbox import dispatch_once
from tests.conftest import (
    ADMIN_URL,
    add_member,
    create_department,
    drain,
    future,
    iso,
    template_id,
)

ALEMBIC_INI = str(Path(__file__).resolve().parent.parent / "alembic.ini")
MIGRATIONS_DIR = str(Path(__file__).resolve().parent.parent / "migrations")


def _sf():
    dbmod.get_engine()
    return dbmod._SessionLocal


def _mid(admin, user) -> str:
    members = admin.get("organizations/current/members", params={"limit": 200}).json()["items"]
    return next(m["membership_id"] for m in members if m["user_id"] == user.user_id)


def _dispatch_until_settled(rounds: int = 10) -> None:
    t = datetime.now(UTC)
    for i in range(rounds):
        dispatch_once(_sf(), now=t + timedelta(hours=2 * (i + 1)))


# ------------------------------------------------------------------ Scenario 1


def test_scenario_01_corporate_event_full_lifecycle(admin):
    """Scenario 1: Event -> participants -> booking -> food session -> budget ->
    finance approval -> calendar sync -> notifications -> check-in -> completion -> report."""
    dept = create_department(admin, "Operations")
    organizer = add_member(
        admin,
        roles=[{"role": "event_organizer"}],
        department_id=dept,
        name="Olga Organizer",
    )
    office_mgr = add_member(
        admin,
        roles=[{"role": "office_manager"}],
        department_id=dept,
        name="Marta Office",
    )
    fin_approver = add_member(
        admin,
        roles=[{"role": "finance_approver"}],
        department_id=dept,
        name="Andrii Finance",
    )
    emp1 = add_member(admin, department_id=dept, name="Daria Attendee")
    emp2 = add_member(admin, department_id=dept, name="Bohdan Attendee")

    # External calendar connection + boardroom in EXTERNAL sync mode
    cal_conn = admin.post(
        "calendar-connections", {"name": "CorpMockCal", "provider": "MOCK"}
    ).json()["id"]
    cal_id = "boardroom-alpha@resource.example.com"
    room = office_mgr.post(
        "resources",
        {"resource_type": "ROOM", "name": "Boardroom Alpha", "capacity": 25},
    ).json()["id"]
    assert (
        admin.put(
            f"resources/{room}/calendar",
            {"mode": "EXTERNAL", "connection_id": cal_conn, "external_calendar_id": cal_id},
        ).status_code
        == 200
    )

    # Budget & Finance category + approval policy
    cat = admin.post("finance/categories", {"name": "Event Catering"}).json()["id"]
    today = date.today()
    budget = admin.post(
        "finance/budgets",
        {
            "name": "Ops Catering Budget",
            "department_id": dept,
            "category_id": cat,
            "currency": "UAH",
            "period_start": (today - timedelta(days=1)).isoformat(),
            "period_end": (today + timedelta(days=30)).isoformat(),
            "limit_minor": 100_000,
        },
    )
    assert budget.status_code == 201, budget.text
    assert (
        admin.post(
            "finance/policies",
            {
                "name": "Catering Approval",
                "priority": 10,
                "currency": "UAH",
                "steps": [{"role": "finance_approver"}],
            },
        ).status_code
        == 201
    )

    # 1. Create corporate event starting shortly (within check-in window) -> publish
    now = datetime.now(UTC)
    ev_start = now + timedelta(minutes=10)
    ev_end = now + timedelta(hours=2)
    ev = organizer.post(
        "events",
        {
            "title": "Q4 Corporate Strategy Summit",
            "template_id": template_id(organizer, "corporate_party"),
            "department_id": dept,
            "starts_at": iso(ev_start),
            "ends_at": iso(ev_end),
            "location_text": "Boardroom Alpha",
        },
    )
    assert ev.status_code == 201, ev.text
    eid = ev.json()["id"]
    assert organizer.post(f"events/{eid}/submit").json()["status"] == "PENDING_APPROVAL"
    assert (
        admin.post(f"events/{eid}/approve", {"reason": "approved"}).json()["status"] == "APPROVED"
    )
    assert organizer.post(f"events/{eid}/publish").json()["status"] == "SCHEDULED"

    # 2. Invite participants, RSVPs, and external guest
    inv = organizer.post(f"events/{eid}/invitations", {"user_ids": [emp1.user_id, emp2.user_id]})
    assert inv.status_code == 200 and inv.json()["invited"] == 2
    assert (
        emp1.post(f"events/{eid}/rsvp", {"status": "ACCEPTED"}).json()["rsvp_status"] == "ACCEPTED"
    )
    assert (
        emp2.post(f"events/{eid}/rsvp", {"status": "ACCEPTED"}).json()["rsvp_status"] == "ACCEPTED"
    )
    guest = organizer.post(
        f"events/{eid}/guests",
        {"full_name": "Elena External", "email": "elena@partner.example.com", "company": "Partner"},
    )
    assert guest.status_code == 201
    gid = guest.json()["id"]

    # 3. Room booking linked to event -> calendar sync
    bk = organizer.post(
        "bookings",
        {
            "resource_id": room,
            "event_id": eid,
            "starts_at": iso(ev_start),
            "ends_at": iso(ev_end),
            "purpose": "Q4 Corporate Strategy Summit",
            "attendee_count": 3,
        },
    )
    assert bk.status_code == 201, bk.text
    bid = bk.json()["id"]
    assert bk.json()["status"] == "PENDING_EXTERNAL"
    drain()
    synced_bk = organizer.get(f"bookings/{bid}").json()
    assert synced_bk["status"] == "CONFIRMED"
    assert synced_bk["external_sync"] == "SYNCED"
    ext_events = admin.get(
        f"calendar-connections/{cal_conn}/mock/events", params={"calendar_id": cal_id}
    ).json()
    assert any(e["event_id"] == synced_bk["external_event_id"] for e in ext_events)

    # 4. Company-funded food session linked to event -> finance approval -> deliver
    vendor = office_mgr.post(
        "food/vendors",
        {
            "name": "Kyiv Catering",
            "kind": "CATERING",
            "currency": "UAH",
            "delivery_fee_minor": 5_000,
        },
    ).json()["id"]
    m1 = office_mgr.post(
        f"food/vendors/{vendor}/menu", {"name": "Lunch Box", "price_minor": 25_000}
    ).json()["id"]
    fs = organizer.post(
        "food/sessions",
        {
            "title": "Summit Lunch",
            "event_id": eid,
            "department_id": dept,
            "vendor_ids": [vendor],
            "vendor_policy": "SINGLE",
            "funding": "COMPANY",
            "deadline_at": iso(now + timedelta(minutes=20)),
            "delivery_at": iso(now + timedelta(minutes=50)),
            "finance_category_id": cat,
        },
    )
    assert fs.status_code == 201, fs.text
    fs_id = fs.json()["id"]
    assert (
        emp1.put(
            f"food/sessions/{fs_id}/my-order", {"lines": [{"menu_item_id": m1, "quantity": 1}]}
        ).status_code
        == 200
    )
    assert (
        emp2.put(
            f"food/sessions/{fs_id}/my-order", {"lines": [{"menu_item_id": m1, "quantity": 1}]}
        ).status_code
        == 200
    )
    assert organizer.post(f"food/sessions/{fs_id}/close").status_code == 200
    fin_req_id = organizer.post(f"food/sessions/{fs_id}/finalize").json()["finance_request_id"]
    assert fin_req_id is not None

    # Finance approval unlocks food submission
    assert (
        fin_approver.post(f"finance/requests/{fin_req_id}/approve").json()["status"] == "APPROVED"
    )
    assert organizer.get(f"food/sessions/{fs_id}").json()["status"] == "READY_FOR_SUBMISSION"
    group_id = organizer.get(f"food/sessions/{fs_id}/summary").json()["groups"][0]["id"]
    assert office_mgr.post(f"food/groups/{group_id}/submit").status_code == 204
    assert (
        office_mgr.post(f"food/groups/{group_id}/confirm", {"external_ref": "CAT-101"}).status_code
        == 204
    )
    assert office_mgr.post(f"food/groups/{group_id}/deliver").status_code == 204
    assert organizer.get(f"food/sessions/{fs_id}").json()["status"] == "COMPLETED"
    fin_done = admin.get(f"finance/requests/{fin_req_id}").json()
    assert fin_done["status"] == "COMPLETED"
    assert fin_done["actual_amount_minor"] == 55_000  # 2 * 25_000 + 5_000 delivery

    # 5. Notifications delivered across actors
    drain()
    assert len(emp1.get("notifications").json()["items"]) >= 1
    assert len(organizer.get("notifications").json()["items"]) >= 1

    # 6. Event starts -> participants & guest check in -> event completes
    assert organizer.post(f"events/{eid}/start").json()["status"] == "ACTIVE"
    assert emp1.post(f"events/{eid}/check-in").json()["status"] == "PRESENT"
    assert emp2.post(f"events/{eid}/check-in").json()["status"] == "PRESENT"
    assert organizer.post(f"events/{eid}/guests/{gid}/check-in").json()["status"] == "CHECKED_IN"
    assert organizer.post(f"events/{eid}/complete").json()["status"] == "COMPLETED"

    # 7. Attendance & Finance & Audit reports verified
    att_report = organizer.get(f"events/{eid}/attendance").json()
    assert att_report["summary"]["PRESENT"] == 2
    fin_summary = admin.get("finance/reports/summary", params={"group_by": "category"}).json()
    assert fin_summary[0]["actual_minor"] == 55_000
    variance = admin.get("finance/reports/variance").json()
    assert variance[0]["actual_minor"] == 55_000
    audit_actions = {
        a["action"] for a in admin.get("audit-events", params={"entity_id": eid}).json()["items"]
    }
    assert {
        "event.created",
        "event.approve",
        "event.publish",
        "event.start",
        "event.complete",
    } <= audit_actions


# ------------------------------------------------------------------ Scenario 2


def test_scenario_02_employee_daily_workflow(admin):
    """Scenario 2: Login -> workstation booking -> food order -> confirm ->
    check-in -> dashboard/activity data."""
    emp = add_member(admin, name="Taras Daily")
    office_mgr = add_member(admin, roles=[{"role": "office_manager"}], name="Olena Ops")

    # Setup workstation & daily lunch session
    desk = office_mgr.post(
        "resources",
        {
            "resource_type": "WORKSTATION",
            "name": "Desk B-12",
            "floor": "2",
            "zone": "B",
            "capacity": 1,
        },
    ).json()["id"]
    vendor = office_mgr.post(
        "food/vendors", {"name": "Daily Kitchen", "kind": "RESTAURANT", "currency": "UAH"}
    ).json()["id"]
    bowl = office_mgr.post(
        f"food/vendors/{vendor}/menu", {"name": "Salmon Bowl", "price_minor": 18_500}
    ).json()["id"]
    now = datetime.now(UTC)
    fs = office_mgr.post(
        "food/sessions",
        {
            "title": "Daily Office Lunch",
            "vendor_ids": [vendor],
            "vendor_policy": "SINGLE",
            "funding": "EMPLOYEE",
            "deadline_at": iso(now + timedelta(hours=1)),
        },
    ).json()["id"]

    # 1. Employee verifies profile/access & checks workstation availability
    me = emp.get("auth/me", org=None)
    assert me.status_code == 200 and me.json()["user"]["email"] == emp.email
    access = emp.get("organizations/current/my-access").json()
    assert {"booking", "food", "events"} <= set(access["enabled_modules"])
    slot_start = now + timedelta(minutes=5)
    slot_end = now + timedelta(hours=4)
    avail = emp.get(
        "resources/availability",
        params={"from": iso(slot_start), "to": iso(slot_end)},
    ).json()
    assert any(r["resource"]["id"] == desk and r["available"] for r in avail)

    # 2. Employee books workstation
    bk = emp.post(
        "bookings",
        {
            "resource_id": desk,
            "starts_at": iso(slot_start),
            "ends_at": iso(slot_end),
            "purpose": "Focus work",
        },
    )
    assert bk.status_code == 201 and bk.json()["status"] == "CONFIRMED"
    bid = bk.json()["id"]

    # 3. Employee places food order & office manager confirms it
    order = emp.put(
        f"food/sessions/{fs}/my-order", {"lines": [{"menu_item_id": bowl, "quantity": 1}]}
    )
    assert order.status_code == 200 and order.json()["items_minor"] == 18_500
    assert office_mgr.post(f"food/sessions/{fs}/close").status_code == 200
    assert office_mgr.post(f"food/sessions/{fs}/finalize").status_code == 200
    gid = office_mgr.get(f"food/sessions/{fs}/summary").json()["groups"][0]["id"]
    assert office_mgr.post(f"food/groups/{gid}/submit").status_code == 204
    assert (
        office_mgr.post(f"food/groups/{gid}/confirm", {"external_ref": "LUNCH-9"}).status_code
        == 204
    )

    # 4. Employee checks in to workstation
    checked = emp.post(f"bookings/{bid}/check-in")
    assert checked.status_code == 200 and checked.json()["checked_in_at"] is not None

    # 5. Employee dashboard/activity data consistent across modules
    drain()
    my_bookings = emp.get("bookings", params={"mine": True}).json()["items"]
    assert any(b["id"] == bid and b["checked_in_at"] is not None for b in my_bookings)
    my_order = emp.get(f"food/sessions/{fs}/my-order").json()
    assert my_order["items_minor"] == 18_500
    assert emp.get("events").status_code == 200
    assert emp.get("notifications").status_code == 200


# ------------------------------------------------------------------ Scenario 4


def test_scenario_04_partial_failure_and_compensation(admin):
    """Scenario 4: Event created -> booking confirmed -> food session fails/drops ->
    controlled state -> retry/compensation with backup vendor -> consistent final state."""
    office_mgr = add_member(admin, roles=[{"role": "office_manager"}], name="Oksana Ops")
    emp = add_member(admin, name="Ivan Employee")

    # 1. Event published + Room booking confirmed
    ev = admin.post(
        "events",
        {
            "title": "Design Critique",
            "template_id": template_id(admin, "training"),
            "capabilities": ["rsvp", "booking", "food"],
            "starts_at": iso(future(48)),
            "ends_at": iso(future(50)),
        },
    ).json()
    eid = ev["id"]
    assert admin.post(f"events/{eid}/publish").json()["status"] == "SCHEDULED"

    room = office_mgr.post(
        "resources", {"resource_type": "ROOM", "name": "Studio Room", "capacity": 12}
    ).json()["id"]
    bk = admin.post(
        "bookings",
        {
            "resource_id": room,
            "event_id": eid,
            "starts_at": iso(future(48)),
            "ends_at": iso(future(50)),
            "purpose": "Design Critique",
        },
    )
    assert bk.status_code == 201 and bk.json()["status"] == "CONFIRMED"
    bid = bk.json()["id"]

    # 2. Primary food session fails at vendor fulfillment
    v_primary = office_mgr.post(
        "food/vendors", {"name": "Flaky Pizza", "kind": "RESTAURANT", "currency": "UAH"}
    ).json()["id"]
    pizza = office_mgr.post(
        f"food/vendors/{v_primary}/menu", {"name": "Margherita", "price_minor": 22_000}
    ).json()["id"]
    fs1 = admin.post(
        "food/sessions",
        {
            "title": "Critique Pizza",
            "event_id": eid,
            "vendor_ids": [v_primary],
            "vendor_policy": "SINGLE",
            "funding": "EMPLOYEE",
            "deadline_at": iso(future(46)),
        },
    ).json()["id"]
    emp.put(f"food/sessions/{fs1}/my-order", {"lines": [{"menu_item_id": pizza, "quantity": 1}]})
    admin.post(f"food/sessions/{fs1}/close")
    admin.post(f"food/sessions/{fs1}/finalize")
    g1 = admin.get(f"food/sessions/{fs1}/summary").json()["groups"][0]["id"]
    office_mgr.post(f"food/groups/{g1}/submit")
    fail_resp = office_mgr.post(f"food/groups/{g1}/fail", {"note": "oven malfunction"})
    assert fail_resp.status_code == 204

    # Controlled partial-failure state: food session CANCELLED; event & booking intact!
    assert admin.get(f"food/sessions/{fs1}").json()["status"] == "CANCELLED"
    assert admin.get(f"events/{eid}").json()["status"] == "SCHEDULED"
    assert admin.get(f"bookings/{bid}").json()["status"] == "CONFIRMED"

    # 3. Compensation: create replacement food session with backup vendor and complete it
    v_backup = office_mgr.post(
        "food/vendors", {"name": "Reliable Bistro", "kind": "RESTAURANT", "currency": "UAH"}
    ).json()["id"]
    wrap = office_mgr.post(
        f"food/vendors/{v_backup}/menu", {"name": "Chicken Wrap", "price_minor": 19_000}
    ).json()["id"]
    fs2 = admin.post(
        "food/sessions",
        {
            "title": "Critique Backup Lunch",
            "event_id": eid,
            "vendor_ids": [v_backup],
            "vendor_policy": "SINGLE",
            "funding": "EMPLOYEE",
            "deadline_at": iso(future(47)),
        },
    ).json()["id"]
    emp.put(f"food/sessions/{fs2}/my-order", {"lines": [{"menu_item_id": wrap, "quantity": 1}]})
    admin.post(f"food/sessions/{fs2}/close")
    admin.post(f"food/sessions/{fs2}/finalize")
    g2 = admin.get(f"food/sessions/{fs2}/summary").json()["groups"][0]["id"]
    office_mgr.post(f"food/groups/{g2}/submit")
    office_mgr.post(f"food/groups/{g2}/confirm", {"external_ref": "BK-202"})
    office_mgr.post(f"food/groups/{g2}/deliver")

    # Consistent final state
    assert admin.get(f"food/sessions/{fs1}").json()["status"] == "CANCELLED"
    assert admin.get(f"food/sessions/{fs2}").json()["status"] == "COMPLETED"
    assert admin.get(f"bookings/{bid}").json()["status"] == "CONFIRMED"
    assert admin.post(f"events/{eid}/start").json()["status"] == "ACTIVE"
    assert admin.post(f"events/{eid}/complete").json()["status"] == "COMPLETED"


# ------------------------------------------------------------------ Scenario 5


def test_scenario_05_high_concurrency_booking_exclusive_and_shared(admin):
    """Scenario 5:
    - 40 concurrent threads competing for 1 exclusive room slot -> EXACTLY 1 succeeds (201),
      39 return 409 booking_conflict, DB has 1 active booking.
    - 15 concurrent threads competing for a shared-capacity resource (capacity=5) ->
      EXACTLY 5 succeed (201), 10 return 409 booking_conflict, DB has 5 active bookings."""
    # Part A: 40 concurrent requests on exclusive room
    exclusive_room = admin.post(
        "resources", {"resource_type": "ROOM", "name": "Exclusive Boardroom", "capacity": 10}
    ).json()["id"]
    slot_a = {
        "resource_id": exclusive_room,
        "starts_at": iso(future(24)),
        "ends_at": iso(future(25)),
        "purpose": "High-concurrency race",
    }
    n_exclusive = 40
    barrier_a = threading.Barrier(n_exclusive)

    def _race_exclusive(_idx: int) -> tuple[int, str | None]:
        client = admin.clone()
        barrier_a.wait()
        resp = client.post("bookings", slot_a)
        err_code = None if resp.status_code == 201 else resp.json()["error"]["code"]
        return resp.status_code, err_code

    with ThreadPoolExecutor(max_workers=n_exclusive) as pool:
        results_a = list(pool.map(_race_exclusive, range(n_exclusive)))

    winners_a = [r for r in results_a if r[0] == 201]
    conflicts_a = [r for r in results_a if r == (409, "booking_conflict")]
    assert len(winners_a) == 1, f"Expected 1 winner, got {len(winners_a)}: {results_a}"
    assert len(conflicts_a) == n_exclusive - 1

    with _sf()() as db:
        active_a = db.execute(
            text(
                "SELECT count(*) FROM booking.bookings "
                "WHERE resource_id = :rid AND status IN ('CONFIRMED', 'PENDING_EXTERNAL')"
            ),
            {"rid": exclusive_room},
        ).scalar()
    assert active_a == 1

    # Part B: 15 concurrent requests on shared-capacity resource (capacity=5)
    shared_zone = admin.post(
        "resources",
        {
            "resource_type": "WORKSTATION",
            "name": "Hot Desk Pool 5",
            "capacity": 5,
            "is_shared_capacity": True,
        },
    ).json()["id"]
    users_b = [add_member(admin, name=f"PoolUser{i}") for i in range(15)]
    barrier_b = threading.Barrier(len(users_b))

    def _race_shared(u) -> tuple[int, str | None]:
        client = u.clone()
        barrier_b.wait()
        resp = client.post(
            "bookings",
            {
                "resource_id": shared_zone,
                "starts_at": iso(future(28)),
                "ends_at": iso(future(29)),
                "purpose": "Shared desk",
            },
        )
        err_code = None if resp.status_code == 201 else resp.json()["error"]["code"]
        return resp.status_code, err_code

    with ThreadPoolExecutor(max_workers=len(users_b)) as pool:
        results_b = list(pool.map(_race_shared, users_b))

    winners_b = [r for r in results_b if r[0] == 201]
    conflicts_b = [r for r in results_b if r == (409, "booking_conflict")]
    assert len(winners_b) == 5, f"Expected 5 winners, got {len(winners_b)}: {results_b}"
    assert len(conflicts_b) == 10

    with _sf()() as db:
        active_b = db.execute(
            text(
                "SELECT count(*) FROM booking.bookings "
                "WHERE resource_id = :rid AND status IN ('CONFIRMED', 'PENDING_EXTERNAL')"
            ),
            {"rid": shared_zone},
        ).scalar()
    assert active_b == 5


# ------------------------------------------------------------------ Scenario 6


def test_scenario_06_financial_consistency_idempotency_and_concurrency(admin):
    """Scenario 6: Budget reservation/approval -> actual expense recording ->
    duplicate delivery/idempotency retry -> zero double-counting -> immutable
    adjustment/refund -> exact net balance + budget enforcement under concurrency."""
    admin.patch(
        "modules/finance",
        {"settings": {"enforce_budgets": True, "overspend_tolerance_percent": 50}},
    )
    emp = add_member(admin, name="Fin Requester")
    cat = admin.post("finance/categories", {"name": "Software"}).json()["id"]
    today = local_today("Europe/Kyiv")
    period_start = (today - timedelta(days=1)).isoformat()
    period_end = (today + timedelta(days=30)).isoformat()

    bud = admin.post(
        "finance/budgets",
        {
            "name": "Software Budget",
            "category_id": cat,
            "currency": "UAH",
            "period_start": period_start,
            "period_end": period_end,
            "limit_minor": 10_000,
        },
    )
    assert bud.status_code == 201, bud.text

    # 1. Request, approve, idempotent actual expense recording (zero double-counting)
    req = emp.post(
        "finance/requests",
        {
            "title": "CI Licenses",
            "category_id": cat,
            "estimated_amount_minor": 8_000,
            "expected_on": today.isoformat(),
        },
    ).json()["id"]
    assert emp.post(f"finance/requests/{req}/submit").status_code == 200
    assert admin.post(f"finance/requests/{req}/approve").json()["approved_amount_minor"] == 8_000

    exp_payload = {
        "amount_minor": 7_500,
        "currency": "UAH",
        "incurred_on": today.isoformat(),
        "receipt_ref": "s3://receipts/ci-01.pdf",
    }
    e1 = emp.post(
        f"finance/requests/{req}/expenses",
        exp_payload,
        headers={"Idempotency-Key": "exp-ci-01"},
    )
    e2 = emp.post(
        f"finance/requests/{req}/expenses",
        exp_payload,
        headers={"Idempotency-Key": "exp-ci-01"},
    )
    assert e1.status_code == e2.status_code == 201
    assert e1.json()["id"] == e2.json()["id"]
    assert e2.headers["Idempotent-Replayed"] == "true"
    assert len(admin.get(f"finance/requests/{req}/expenses").json()) == 1
    assert admin.get(f"finance/requests/{req}").json()["actual_amount_minor"] == 7_500

    # 2. Complete & immutable REFUND adjustment -> exact net balance (6_000)
    assert emp.post(f"finance/requests/{req}/complete").json()["status"] == "COMPLETED"
    adj = admin.post(
        f"finance/requests/{req}/adjustments",
        {"kind": "REFUND", "amount_minor": 1_500, "currency": "UAH", "reason": "Seat credit"},
    )
    assert adj.status_code == 201 and adj.json()["amount_minor"] == -1_500
    # Original ExpenseRecord remains untouched (7_500); net actual is 6_000
    assert admin.get(f"finance/requests/{req}/expenses").json()[0]["amount_minor"] == 7_500
    assert admin.get(f"finance/requests/{req}").json()["actual_amount_minor"] == 6_000

    # 3. Concurrent budget enforcement: 10 threads recording expenses against a tight budget
    cat_race = admin.post("finance/categories", {"name": "ConcurrentSpend"}).json()["id"]
    admin.post(
        "finance/budgets",
        {
            "name": "Tight Concurrent Budget",
            "category_id": cat_race,
            "currency": "UAH",
            "period_start": period_start,
            "period_end": period_end,
            "limit_minor": 10_000,
        },
    )
    # 10 requests approved at 900 each -> 9_000 committed, 1_000 room left.
    # Each thread records 1_150 (+250 over estimate): only 4 can fit (9_000 + 4*250 = 10_000).
    rids = []
    for i in range(10):
        rid = emp.post(
            "finance/requests",
            {
                "title": f"RaceReq-{i}",
                "category_id": cat_race,
                "estimated_amount_minor": 900,
                "expected_on": today.isoformat(),
            },
        ).json()["id"]
        assert emp.post(f"finance/requests/{rid}/submit").status_code == 200
        assert admin.post(f"finance/requests/{rid}/approve").status_code == 200
        rids.append(rid)

    barrier = threading.Barrier(len(rids))

    def _record_concurrent(rid: str) -> tuple[int, str | None]:
        c = admin.clone()
        barrier.wait()
        resp = c.post(
            f"finance/requests/{rid}/expenses",
            {"amount_minor": 1_150, "currency": "UAH", "incurred_on": today.isoformat()},
        )
        err = None if resp.status_code == 201 else resp.json()["error"]["code"]
        return resp.status_code, err

    with ThreadPoolExecutor(max_workers=len(rids)) as pool:
        race_results = list(pool.map(_record_concurrent, rids))

    succeeded = [r for r in race_results if r[0] == 201]
    rejected = [r for r in race_results if r == (409, "budget_exceeded")]
    assert len(succeeded) == 4, f"Expected 4 successes, got {race_results}"
    assert len(rejected) == 6
    # Verify total budget consumption never exceeds limit_minor (10_000)
    bud_reports = admin.get("finance/reports/budgets").json()
    tight = next(b for b in bud_reports if b["name"] == "Tight Concurrent Budget")
    assert tight["used_minor"] <= 10_000


# ------------------------------------------------------------------ Scenario 7


def test_scenario_07_employee_offboarding_preserves_history(admin):
    """Scenario 7: Deactivate employee -> session revoked (401) -> future bookings cancelled ->
    unpaid open food lines removed -> delegations revoked -> deadlocked approval notification &
    reassignment -> historical audit & finance records preserved."""
    leaving = add_member(admin, roles=[{"role": "finance_approver"}], name="Leaving Approver")
    requester = add_member(admin, name="Active Requester")
    deputy = add_member(admin, name="Deputy User")

    # 1. Historical completed finance request by leaving employee (must be preserved!)
    cat = admin.post("finance/categories", {"name": "Equipment"}).json()["id"]
    today = local_today("Europe/Kyiv")
    hist_req = leaving.post(
        "finance/requests",
        {
            "title": "Historical Monitor",
            "category_id": cat,
            "estimated_amount_minor": 12_000,
            "expected_on": today.isoformat(),
        },
    ).json()["id"]
    leaving.post(f"finance/requests/{hist_req}/submit")
    admin.post(f"finance/requests/{hist_req}/approve")
    leaving.post(
        f"finance/requests/{hist_req}/expenses",
        {"amount_minor": 12_000, "currency": "UAH", "incurred_on": today.isoformat()},
    )
    leaving.post(f"finance/requests/{hist_req}/complete")

    # 2. Future booking
    room = admin.post("resources", {"resource_type": "ROOM", "name": "Room Offboard"}).json()["id"]
    bk = leaving.post(
        "bookings",
        {"resource_id": room, "starts_at": iso(future(15)), "ends_at": iso(future(16))},
    ).json()["id"]

    # 3. Unpaid open food session line
    v = admin.post(
        "food/vendors", {"name": "Cafe", "kind": "RESTAURANT", "currency": "UAH"}
    ).json()["id"]
    m_id = admin.post(f"food/vendors/{v}/menu", {"name": "Coffee", "price_minor": 8_000}).json()[
        "id"
    ]
    fs = admin.post(
        "food/sessions",
        {
            "title": "Morning Coffee",
            "vendor_ids": [v],
            "vendor_policy": "SINGLE",
            "funding": "EMPLOYEE",
            "deadline_at": iso(future(18)),
        },
    ).json()["id"]
    leaving.put(f"food/sessions/{fs}/my-order", {"lines": [{"menu_item_id": m_id, "quantity": 1}]})

    # 4. Active delegation + pending approval step where leaving is sole eligible approver
    admin.post(
        "finance/policies",
        {
            "name": "SoleFinApprover",
            "priority": 1,
            "currency": "UAH",
            "steps": [{"role": "finance_approver"}],
        },
    )
    now = datetime.now(UTC)
    deleg = leaving.post(
        "finance/delegations",
        {
            "delegate_user_id": deputy.user_id,
            "starts_at": iso(now - timedelta(minutes=1)),
            "ends_at": iso(now + timedelta(days=5)),
        },
    ).json()["id"]
    pending_req = requester.post(
        "finance/requests",
        {
            "title": "Pending Travel",
            "category_id": cat,
            "estimated_amount_minor": 30_000,
            "expected_on": (today + timedelta(days=3)).isoformat(),
        },
    ).json()["id"]
    requester.post(f"finance/requests/{pending_req}/submit")

    # Execute offboarding
    resp = admin.patch(
        f"organizations/current/members/{_mid(admin, leaving)}", {"status": "DEACTIVATED"}
    )
    assert resp.status_code == 200

    # Verify all offboarding invariants
    assert leaving.get("auth/me", org=None).status_code == 401
    assert admin.get(f"bookings/{bk}").json()["status"] == "CANCELLED"
    assert admin.get(f"food/sessions/{fs}/summary").json()["participants_total"] == 0
    with _sf()() as db:
        rev_at = db.execute(
            text("SELECT revoked_at FROM finance.delegations WHERE id = :id"), {"id": deleg}
        ).scalar()
    assert rev_at is not None

    # Deadlocked approval admin notification & reassignment
    drain()
    admin_notifs = [n["title"] for n in admin.get("notifications").json()["items"]]
    assert any("Approval deadlocked" in t for t in admin_notifs)
    assert (
        admin.post(
            f"finance/requests/{pending_req}/reassign",
            {"role": "org_admin", "scope": "ORGANIZATION", "reason": "approver offboarded"},
        ).status_code
        == 200
    )
    assert admin.post(f"finance/requests/{pending_req}/approve").json()["status"] == "APPROVED"

    # Historical finance & audit records preserved intact!
    hist_after = admin.get(f"finance/requests/{hist_req}").json()
    assert hist_after["status"] == "COMPLETED"
    assert hist_after["actual_amount_minor"] == 12_000
    audit_items = admin.get("audit-events", params={"entity_id": hist_req}).json()["items"]
    assert len(audit_items) >= 3


# ------------------------------------------------------------------ Scenario 8


def test_scenario_08_module_removal_and_independence(admin):
    """Scenario 8: Disable food -> events & booking continue seamlessly, food returns
    403 module_disabled, enabled_modules reflects removal, historical data preserved on
    re-enable. Also independently disable finance and booking."""
    # Seed baseline records in all 4 modules
    room = admin.post("resources", {"resource_type": "ROOM", "name": "IndepRoom"}).json()["id"]
    v = admin.post(
        "food/vendors", {"name": "IndepDeli", "kind": "RESTAURANT", "currency": "UAH"}
    ).json()["id"]
    cat = admin.post("finance/categories", {"name": "IndepCat"}).json()["id"]
    ev_base = admin.post(
        "events",
        {
            "title": "Baseline Event",
            "template_id": template_id(admin, "training"),
            "starts_at": iso(future(48)),
        },
    ).json()["id"]

    # 1. Disable FOOD
    assert admin.patch("modules/food", {"enabled": False}).status_code == 200
    r_food = admin.get("food/vendors")
    assert r_food.status_code == 403 and r_food.json()["error"]["code"] == "module_disabled"
    access = admin.get("organizations/current/my-access").json()
    assert "food" not in access["enabled_modules"]
    assert {"events", "booking", "finance"} <= set(access["enabled_modules"])
    # Events and Booking still work seamlessly
    ev2 = admin.post(
        "events",
        {
            "title": "Event Without Food",
            "template_id": template_id(admin, "training"),
            "starts_at": iso(future(52)),
        },
    )
    assert ev2.status_code == 201
    bk1 = admin.post(
        "bookings",
        {"resource_id": room, "starts_at": iso(future(52)), "ends_at": iso(future(53))},
    )
    assert bk1.status_code == 201
    # Re-enable FOOD -> historical vendor preserved
    assert admin.patch("modules/food", {"enabled": True}).status_code == 200
    assert any(x["id"] == v for x in admin.get("food/vendors").json())

    # 2. Disable FINANCE independently
    assert admin.patch("modules/finance", {"enabled": False}).status_code == 200
    r_fin = admin.get("finance/categories")
    assert r_fin.status_code == 403 and r_fin.json()["error"]["code"] == "module_disabled"
    assert "finance" not in admin.get("organizations/current/my-access").json()["enabled_modules"]
    assert admin.get(f"events/{ev_base}").status_code == 200
    assert admin.get("resources").status_code == 200
    assert admin.patch("modules/finance", {"enabled": True}).status_code == 200
    assert any(x["id"] == cat for x in admin.get("finance/categories").json())

    # 3. Disable BOOKING independently
    assert admin.patch("modules/booking", {"enabled": False}).status_code == 200
    r_bk = admin.get("resources")
    assert r_bk.status_code == 403 and r_bk.json()["error"]["code"] == "module_disabled"
    assert "booking" not in admin.get("organizations/current/my-access").json()["enabled_modules"]
    assert admin.get(f"events/{ev_base}").status_code == 200
    assert admin.get("food/vendors").status_code == 200
    assert admin.patch("modules/booking", {"enabled": True}).status_code == 200
    assert any(x["id"] == room for x in admin.get("resources").json())


# ------------------------------------------------------------------ Scenario 9


def test_scenario_09_custom_third_party_module_inventory(admin, monkeypatch):
    """Scenario 9: Dynamically registered third-party Inventory module via ModuleSpec without
    editing Core -> permissions, API CRUD, checkout/return, AI tool metadata, offboarding hook,
    disable/re-enable/archive/uninstall lifecycle."""
    monkeypatch.setenv("OFFICEFLOW_EXTRA_MODULES", "examples.inventory_module.plugin")
    get_settings.cache_clear()

    try:
        from app.main import create_app

        plugin_app = create_app()
        modules.migrate_modules(dbmod.get_engine())  # what startup does
        emp = add_member(admin, name="Inventory Borrower")
        om = add_member(admin, roles=[{"role": "office_manager"}], name="Inventory Manager")

        def _client(api):
            c = TestClient(plugin_app)
            c.cookies = api.client.cookies
            return c, {"X-Organization-Id": api.org, "X-CSRF-Token": api.csrf}

        ac, ah = _client(admin)
        ec, eh = _client(emp)
        oc, oh = _client(om)

        # Permissions & AI tool catalog registered dynamically
        emp_access = ec.get("/api/v1/organizations/current/my-access", headers=eh).json()
        assert "inventory" in emp_access["enabled_modules"]
        assert "inventory.checkout" in emp_access["organization_permissions"]
        assert "inventory.manage" not in emp_access["organization_permissions"]
        ai_tools = ec.get("/api/v1/organizations/current/ai-tools", headers=eh).json()
        assert any(t["name"] == "list_inventory_items" for t in ai_tools)

        # CRUD + checkout + manual return + second checkout
        assert (
            ec.post(
                "/api/v1/inventory/items",
                json={"asset_tag": "MON-01", "name": "Dell 4K"},
                headers=eh,
            ).status_code
            == 403
        )
        item = oc.post(
            "/api/v1/inventory/items",
            json={"asset_tag": "MON-01", "name": "Dell 4K"},
            headers=oh,
        )
        assert item.status_code == 201
        iid = item.json()["id"]
        assert (
            ec.post(f"/api/v1/inventory/items/{iid}/checkout", headers=eh).json()["status"]
            == "CHECKED_OUT"
        )
        assert (
            ec.post(f"/api/v1/inventory/items/{iid}/return", headers=eh).json()["status"]
            == "AVAILABLE"
        )
        assert (
            ec.post(f"/api/v1/inventory/items/{iid}/checkout", headers=eh).json()["status"]
            == "CHECKED_OUT"
        )

        # Lifecycle transitions: DISABLED -> ENABLED -> ARCHIVED -> UNINSTALLED -> ENABLED
        assert (
            ac.patch("/api/v1/modules/inventory", json={"enabled": False}, headers=ah).json()[
                "lifecycle_state"
            ]
            == "DISABLED"
        )
        assert ec.get("/api/v1/inventory/items", headers=eh).status_code == 403
        assert (
            ac.patch("/api/v1/modules/inventory", json={"enabled": True}, headers=ah).json()[
                "lifecycle_state"
            ]
            == "ENABLED"
        )
        assert len(ec.get("/api/v1/inventory/items", headers=eh).json()) == 1
        assert (
            ac.post(
                "/api/v1/modules/inventory/lifecycle",
                json={"lifecycle_state": "ARCHIVED"},
                headers=ah,
            ).json()["lifecycle_state"]
            == "ARCHIVED"
        )
        assert (
            ac.patch(
                "/api/v1/modules/inventory",
                json={"lifecycle_state": "UNINSTALLED"},
                headers=ah,
            ).status_code
            == 422
        )
        assert (
            ac.patch(
                "/api/v1/modules/inventory",
                json={"lifecycle_state": "UNINSTALLED", "confirm": True},
                headers=ah,
            ).json()["lifecycle_state"]
            == "UNINSTALLED"
        )
        assert (
            ac.post(
                "/api/v1/modules/inventory/lifecycle",
                json={"lifecycle_state": "ENABLED"},
                headers=ah,
            ).status_code
            == 200
        )

        # Offboarding hook auto-returns checked-out asset
        emp_mid = _mid(admin, emp)
        assert (
            ac.patch(
                f"/api/v1/organizations/current/members/{emp_mid}",
                json={"status": "DEACTIVATED"},
                headers=ah,
            ).status_code
            == 200
        )
        items_after = oc.get("/api/v1/inventory/items", headers=oh).json()
        assert items_after[0]["status"] == "AVAILABLE"
        assert items_after[0]["checked_out_by_user_id"] is None
    finally:
        modules.unregister("inventory")
        get_settings.cache_clear()
        with dbmod.get_engine().begin() as conn:
            conn.exec_driver_sql("DROP TABLE IF EXISTS inventory_items CASCADE")


# ------------------------------------------------------------------ Scenario 11


def test_scenario_11_webhook_and_outbox_failure_and_recovery(admin, monkeypatch):
    """Scenario 11: Webhook target unreachable -> business operation succeeds & persists ->
    delivery retries & transitions to DEAD -> payload visible -> replay recovers when target
    comes back."""
    state = {"status": 503, "requests": []}
    monkeypatch.setattr(webhooks, "_resolve", lambda host: ["93.184.216.34"])

    def _handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(request)
        return httpx.Response(state["status"])

    monkeypatch.setattr(webhooks, "_transport", httpx.MockTransport(_handler))

    sub = admin.post(
        "webhooks",
        {
            "url": "https://hooks.example.com/officeflow-e2e",
            "event_types": ["events.event_published"],
        },
    )
    assert sub.status_code == 201
    sid = sub.json()["id"]

    # Business operation succeeds & persists even while webhook target is down
    ev = admin.post(
        "events",
        {
            "title": "Resilient Launch",
            "template_id": template_id(admin, "training"),
            "starts_at": iso(future(48)),
        },
    ).json()
    pub = admin.post(f"events/{ev['id']}/publish")
    assert pub.status_code == 200 and pub.json()["status"] == "SCHEDULED"

    # Outbox payload visible before & after dispatch
    outbox_items = admin.get(
        "outbox/deliveries", params={"event_type": "events.event_published"}
    ).json()["items"]
    assert len(outbox_items) >= 1
    assert outbox_items[0]["payload"]["event_id"] == ev["id"]

    drain()

    # Webhook retries MAX_ATTEMPTS times and moves to DEAD
    t = datetime.now(UTC)
    for attempt in range(webhooks.MAX_ATTEMPTS):
        stats = webhooks.send_due(_sf(), now=t + timedelta(days=attempt))
        assert sum(stats.values()) == 1
    assert stats["dead"] == 1

    deliveries = admin.get(f"webhooks/{sid}/deliveries", params={"status": "DEAD"}).json()["items"]
    assert len(deliveries) == 1
    dead_delivery = deliveries[0]
    assert dead_delivery["status"] == "DEAD"
    assert dead_delivery["last_status_code"] == 503
    assert dead_delivery["attempts"] == webhooks.MAX_ATTEMPTS

    # Target recovers -> redeliver recovers to DELIVERED with same webhook-id
    state["status"] = 200
    redel = admin.post(f"webhooks/{sid}/deliveries/{dead_delivery['id']}/redeliver")
    assert redel.status_code == 200 and redel.json()["status"] == "PENDING"
    rec_stats = webhooks.send_due(_sf())
    assert rec_stats["delivered"] == 1
    final_d = admin.get(f"webhooks/{sid}/deliveries", params={"status": "DELIVERED"}).json()[
        "items"
    ][0]
    assert final_d["id"] == dead_delivery["id"]
    assert len({r.headers["webhook-id"] for r in state["requests"]}) == 1

    # Bulk outbox replay-dead also recovers DEAD outbox deliveries cleanly
    with _sf()() as db:
        db.execute(
            text("UPDATE integration.outbox_deliveries SET status='DEAD' WHERE id=:id"),
            {"id": outbox_items[0]["id"]},
        )
        db.commit()
    bulk = admin.post("outbox/deliveries/replay-dead")
    assert bulk.status_code == 200 and bulk.json()["replayed"] == 1
    drain()
    replayed_list = admin.get(
        "outbox/deliveries", params={"event_type": "events.event_published"}
    ).json()["items"]
    assert any(
        x["id"] == outbox_items[0]["id"] and x["status"] == "DELIVERED" for x in replayed_list
    )


# ------------------------------------------------------------------ Scenario 12


def test_scenario_12_external_calendar_outage_and_reconciliation(admin):
    """Scenario 12: Mock calendar outage -> booking created as PENDING_EXTERNAL (never falsely
    CONFIRMED) -> exhausts retries into SYNC_ERROR -> provider recovers -> retry-sync reconciles
    to CONFIRMED & SYNCED."""
    cal_conn = admin.post(
        "calendar-connections", {"name": "OutageMock", "provider": "MOCK"}
    ).json()["id"]
    cal_id = "room-outage@resource.example.com"
    room = admin.post("resources", {"resource_type": "ROOM", "name": "Outage Room"}).json()["id"]
    assert (
        admin.put(
            f"resources/{room}/calendar",
            {"mode": "EXTERNAL", "connection_id": cal_conn, "external_calendar_id": cal_id},
        ).status_code
        == 200
    )

    # Enable provider outage
    assert (
        admin.post(
            f"calendar-connections/{cal_conn}/mock/outage",
            {"calendar_id": cal_id, "until": iso(datetime.now(UTC) + timedelta(days=30))},
        ).status_code
        == 204
    )

    bk = admin.post(
        "bookings",
        {
            "resource_id": room,
            "starts_at": iso(future(12)),
            "ends_at": iso(future(13)),
            "purpose": "Outage test meeting",
        },
    )
    assert bk.status_code == 201
    bid = bk.json()["id"]
    # Never falsely CONFIRMED
    assert bk.json()["status"] == "PENDING_EXTERNAL"
    assert bk.json()["external_sync"] == "PENDING"

    drain()
    assert admin.get(f"bookings/{bid}").json()["status"] == "PENDING_EXTERNAL"
    _dispatch_until_settled()
    failed = admin.get(f"bookings/{bid}").json()
    assert failed["status"] == "SYNC_ERROR"
    assert failed["external_sync"] == "FAILED"
    # Slot remains protected during outage
    assert (
        admin.post(
            "bookings",
            {"resource_id": room, "starts_at": iso(future(12)), "ends_at": iso(future(13))},
        ).status_code
        == 409
    )

    # Provider recovers -> retry-sync reconciles to CONFIRMED & SYNCED
    assert (
        admin.post(
            f"calendar-connections/{cal_conn}/mock/outage",
            {"calendar_id": cal_id, "until": None},
        ).status_code
        == 204
    )
    retry = admin.post(f"bookings/{bid}/retry-sync")
    assert retry.status_code == 200 and retry.json()["status"] == "PENDING_EXTERNAL"
    drain()
    reconciled = admin.get(f"bookings/{bid}").json()
    assert reconciled["status"] == "CONFIRMED"
    assert reconciled["external_sync"] == "SYNCED"
    ext_events = admin.get(
        f"calendar-connections/{cal_conn}/mock/events", params={"calendar_id": cal_id}
    ).json()
    assert any(e["event_id"] == reconciled["external_event_id"] for e in ext_events)


# ------------------------------------------------------------------ Scenario 15


def test_scenario_15_upgrade_compatibility_0012_to_0013():
    """Scenario 15: Upgrade 0012 -> 0013 on a populated database preserves 100% of existing
    rows across org, user, event, booking, food, finance; adds all new 0013 tables/columns;
    and cleanly downgrades 0013 -> 0012 without data loss."""
    upg_db = f"officeflow_upg_{uuid.uuid4().hex[:8]}"
    base_url = ADMIN_URL.rsplit("/", 1)[0]
    upg_psycopg_url = f"{base_url}/{upg_db}"
    upg_sa_url = upg_psycopg_url.replace("postgresql://", "postgresql+psycopg://", 1)

    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{upg_db}"')

    prev_db_url = os.environ.get("OFFICEFLOW_DATABASE_URL")
    try:
        cfg = Config(ALEMBIC_INI)
        cfg.set_main_option("script_location", MIGRATIONS_DIR)
        cfg.attributes["database_url"] = upg_sa_url
        os.environ["OFFICEFLOW_DATABASE_URL"] = upg_sa_url

        # 1. Migrate to 0012
        command.upgrade(cfg, "0012")

        # 2. Populate realistic pre-0013 rows across all core schemas
        ids = {
            k: str(uuid.uuid4())
            for k in (
                "org",
                "user",
                "dept",
                "mem",
                "event",
                "res",
                "bk",
                "vendor",
                "fs",
                "cat",
                "exp",
            )
        }
        with psycopg.connect(upg_psycopg_url, autocommit=False) as conn:
            conn.execute(
                "INSERT INTO core.organizations (id, name, slug, timezone, locale, currency, "
                "status) "
                "VALUES (%s, 'Legacy Corp', 'legacy-corp', 'Europe/Kyiv', 'en', 'UAH', 'ACTIVE')",
                (ids["org"],),
            )
            conn.execute(
                "INSERT INTO identity.users (id, email, full_name, status, is_platform_operator, "
                "failed_login_count, email_notifications) "
                "VALUES (%s, 'legacy@corp.example.com', 'Legacy Admin', 'ACTIVE', false, 0, true)",
                (ids["user"],),
            )
            conn.execute(
                "INSERT INTO core.departments (id, organization_id, name) VALUES (%s, %s, 'Ops')",
                (ids["dept"], ids["org"]),
            )
            conn.execute(
                "INSERT INTO core.memberships (id, organization_id, user_id, department_id, "
                "status, kind) "
                "VALUES (%s, %s, %s, %s, 'ACTIVE', 'MEMBER')",
                (ids["mem"], ids["org"], ids["user"], ids["dept"]),
            )
            conn.execute(
                "INSERT INTO core.module_configurations (organization_id, module_id, enabled, "
                "settings) "
                "VALUES (%s, 'food', false, '{}'::jsonb), (%s, 'booking', true, '{}'::jsonb)",
                (ids["org"], ids["org"]),
            )
            conn.execute(
                "INSERT INTO events.events (id, organization_id, organizer_user_id, "
                "organizer_membership_id, "
                "department_id, category, capabilities, requires_approval, title, description, "
                "visibility, "
                "location_mode, location_text, starts_at, ends_at, timezone, status, "
                "is_exception, version) "
                "VALUES (%s, %s, %s, %s, %s, 'MEETING', '[\"rsvp\"]'::jsonb, false, 'Legacy "
                "Event', "
                "'Pre-upgrade event', 'ORGANIZATION', 'ONSITE', 'Room 1', "
                "'2026-12-28T10:00:00+00:00', '2026-12-28T11:00:00+00:00', 'Europe/Kyiv', "
                "'SCHEDULED', false, 1)",
                (ids["event"], ids["org"], ids["user"], ids["mem"], ids["dept"]),
            )
            conn.execute(
                "INSERT INTO booking.resources (id, organization_id, resource_type, name, "
                "description, "
                "location, capacity, max_booking_minutes, status, calendar_mode) "
                "VALUES (%s, %s, 'ROOM', 'Legacy Room', 'Old room', 'F1', 10, 480, 'ACTIVE', "
                "'INTERNAL')",
                (ids["res"], ids["org"]),
            )
            conn.execute(
                "INSERT INTO booking.bookings (id, organization_id, resource_id, user_id, "
                "event_id, kind, "
                "purpose, attendee_count, starts_at, ends_at, timezone, status, version) "
                "VALUES (%s, %s, %s, %s, %s, 'RESERVATION', 'Legacy Hold', 5, "
                "'2026-12-28T10:00:00+00:00', '2026-12-28T11:00:00+00:00', 'Europe/Kyiv', "
                "'CONFIRMED', 1)",
                (ids["bk"], ids["org"], ids["res"], ids["user"], ids["event"]),
            )
            conn.execute(
                "INSERT INTO food.vendors (id, organization_id, name, kind, currency, "
                "min_order_minor, delivery_fee_minor, integration, status) "
                "VALUES (%s, %s, 'Legacy Deli', 'RESTAURANT', 'UAH', 0, 3000, 'MANUAL', 'ACTIVE')",
                (ids["vendor"], ids["org"]),
            )
            conn.execute(
                "INSERT INTO food.sessions (id, organization_id, organizer_user_id, event_id, "
                "title, "
                "audience, vendor_policy, funding, currency, deadline_at, status) "
                "VALUES (%s, %s, %s, %s, 'Legacy Lunch', 'ORGANIZATION', 'SINGLE', 'EMPLOYEE', "
                "'UAH', "
                "'2026-12-28T09:00:00+00:00', 'OPEN')",
                (ids["fs"], ids["org"], ids["user"], ids["event"]),
            )
            conn.execute(
                "INSERT INTO finance.categories (id, organization_id, name, archived) "
                "VALUES (%s, %s, 'Legacy Cat', false)",
                (ids["cat"], ids["org"]),
            )
            conn.execute(
                "INSERT INTO finance.expense_requests (id, organization_id, requester_user_id, "
                "department_id, "
                "category_id, event_id, kind, title, description, currency, "
                "estimated_amount_minor, "
                "expected_on, status, approval_round, version) "
                "VALUES (%s, %s, %s, %s, %s, %s, 'PURCHASE', 'Legacy Spend', 'Pre-upgrade', 'UAH', "
                "42000, '2026-12-28', 'DRAFT', 0, 1)",
                (ids["exp"], ids["org"], ids["user"], ids["dept"], ids["cat"], ids["event"]),
            )
            conn.commit()

        # 3. Upgrade 0012 -> 0013
        command.upgrade(cfg, "0013")

        with psycopg.connect(upg_psycopg_url) as conn:
            ver = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            assert ver == "0013"
            # Verify 100% existing data preserved and backfilled
            assert (
                conn.execute(
                    "SELECT slug FROM core.organizations WHERE id = %s", (ids["org"],)
                ).fetchone()[0]
                == "legacy-corp"
            )
            assert (
                conn.execute(
                    "SELECT email FROM identity.users WHERE id = %s", (ids["user"],)
                ).fetchone()[0]
                == "legacy@corp.example.com"
            )
            assert (
                conn.execute(
                    "SELECT title FROM events.events WHERE id = %s", (ids["event"],)
                ).fetchone()[0]
                == "Legacy Event"
            )
            assert (
                conn.execute(
                    "SELECT purpose FROM booking.bookings WHERE id = %s", (ids["bk"],)
                ).fetchone()[0]
                == "Legacy Hold"
            )
            assert (
                conn.execute(
                    "SELECT name FROM food.vendors WHERE id = %s", (ids["vendor"],)
                ).fetchone()[0]
                == "Legacy Deli"
            )
            assert (
                conn.execute(
                    "SELECT estimated_amount_minor FROM finance.expense_requests WHERE id = %s",
                    (ids["exp"],),
                ).fetchone()[0]
                == 42000
            )
            # Verify lifecycle_state backfill from enabled boolean
            mod_states = dict(
                conn.execute(
                    "SELECT module_id, lifecycle_state FROM core.module_configurations WHERE "
                    "organization_id = %s",
                    (ids["org"],),
                ).fetchall()
            )
            assert mod_states == {"food": "DISABLED", "booking": "ENABLED"}
            # Verify new 0013 tables & columns exist
            for tbl in (
                "events.event_guests",
                "booking.floor_plans",
                "booking.waitlist",
                "finance.expense_adjustments",
                "finance.tax_rules",
            ):
                assert conn.execute(f"SELECT count(*) FROM {tbl}").fetchone()[0] == 0
            assert (
                conn.execute(
                    "SELECT is_shared_capacity FROM booking.resources WHERE id = %s", (ids["res"],)
                ).fetchone()[0]
                is False
            )

        # 4. Downgrade 0013 -> 0012 succeeds cleanly & preserves pre-0013 data
        command.downgrade(cfg, "0012")
        with psycopg.connect(upg_psycopg_url) as conn:
            ver = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            assert ver == "0012"
            assert (
                conn.execute(
                    "SELECT title FROM events.events WHERE id = %s", (ids["event"],)
                ).fetchone()[0]
                == "Legacy Event"
            )
            assert (
                conn.execute(
                    "SELECT estimated_amount_minor FROM finance.expense_requests WHERE id = %s",
                    (ids["exp"],),
                ).fetchone()[0]
                == 42000
            )

        # 5. Re-upgrade 0012 -> 0013 cleanly succeeds
        command.upgrade(cfg, "0013")
        with psycopg.connect(upg_psycopg_url) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0013"
    finally:
        if prev_db_url is not None:
            os.environ["OFFICEFLOW_DATABASE_URL"] = prev_db_url
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{upg_db}" WITH (FORCE)')
