import threading
from datetime import UTC, date, datetime, timedelta

import pytest

from tests.conftest import (
    add_member,
    create_department,
    create_org,
    drain,
    future,
    iso,
    signup_login,
    template_id,
)

DAY = (date.today() + timedelta(days=10)).isoformat()


@pytest.fixture
def org(admin):
    eng = create_department(admin, "Engineering")
    sales = create_department(admin, "Sales")
    cat = admin.post("finance/categories", {"name": "Team events"}).json()["id"]
    return {"admin": admin, "eng": eng, "sales": sales, "cat": cat}


def _req(api, cat, amount, **extra):
    r = api.post(
        "finance/requests",
        {
            "title": extra.pop("title", "Pizza"),
            "category_id": cat,
            "estimated_amount_minor": amount,
            "expected_on": DAY,
            **extra,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def _submit(api, rid):
    r = api.post(f"finance/requests/{rid}/submit")
    assert r.status_code == 200, r.text
    return r.json()


def test_money_validation(org):
    a = org["admin"]
    base = {"title": "x", "category_id": org["cat"], "expected_on": DAY}
    assert a.post("finance/requests", {**base, "estimated_amount_minor": 0}).status_code == 422
    assert a.post("finance/requests", {**base, "estimated_amount_minor": 10.5}).status_code == 422
    assert a.post("finance/requests", {**base, "estimated_amount_minor": 10**14}).status_code == 422
    assert (
        a.post(
            "finance/requests", {**base, "estimated_amount_minor": 100, "currency": "usd"}
        ).status_code
        == 422
    )
    r = a.post("finance/requests", {**base, "estimated_amount_minor": 100})
    assert r.json()["currency"] == "UAH"


def test_fallback_single_admin_step_and_notifications(org):
    a = org["admin"]
    emp = add_member(a, department_id=org["eng"])
    req = _req(emp, org["cat"], 150_00)
    sub = _submit(emp, req["id"])
    assert sub["status"] == "PENDING_APPROVAL" and sub["policy_id"] is None
    assert [(s["role"], s["status"]) for s in sub["steps"]] == [("org_admin", "PENDING")]
    r = emp.post(f"finance/requests/{req['id']}/approve")
    assert r.status_code == 403
    queue = a.get("finance/requests", params={"awaiting_my_approval": True}).json()
    assert [x["id"] for x in queue["items"]] == [req["id"]]
    drain()
    assert a.get("notifications").json()["items"][0]["title"] == "Approval needed: Pizza"
    r = a.post(f"finance/requests/{req['id']}/approve", {"comment": "ok"})
    assert r.json()["status"] == "APPROVED" and r.json()["approved_amount_minor"] == 150_00
    drain()
    assert emp.get("notifications").json()["items"][0]["title"] == "Request approved: Pizza"


def test_multi_stage_policy_with_department_scope(org):
    a = org["admin"]
    eng_mgr = add_member(
        a,
        roles=[{"role": "department_manager", "department_id": org["eng"]}],
        department_id=org["eng"],
    )
    sales_mgr = add_member(
        a,
        roles=[{"role": "department_manager", "department_id": org["sales"]}],
        department_id=org["sales"],
    )
    fin = add_member(a, roles=[{"role": "finance_approver"}])
    r = a.post(
        "finance/policies",
        {
            "name": "Large",
            "priority": 10,
            "currency": "UAH",
            "min_amount_minor": 10_000_00,
            "steps": [
                {"role": "department_manager", "scope": "REQUEST_DEPARTMENT"},
                {"role": "finance_approver"},
            ],
        },
    )
    assert r.status_code == 201, r.text
    emp = add_member(a, department_id=org["eng"])
    req = _req(emp, org["cat"], 20_000_00)
    sub = _submit(emp, req["id"])
    assert sub["policy_id"] == r.json()["id"]
    assert sales_mgr.post(f"finance/requests/{req['id']}/approve").status_code == 404
    assert fin.post(f"finance/requests/{req['id']}/approve").status_code == 403  # not its step
    r1 = eng_mgr.post(f"finance/requests/{req['id']}/approve")
    assert r1.json()["status"] == "PARTIALLY_APPROVED"
    r2 = eng_mgr.post(f"finance/requests/{req['id']}/approve")
    assert r2.status_code == 403
    drain()
    assert fin.get("notifications").json()["total"] == 1  # notified when its step opened
    r3 = fin.post(f"finance/requests/{req['id']}/approve")
    assert r3.json()["status"] == "APPROVED"
    assert [s["status"] for s in r3.json()["steps"]] == ["APPROVED", "APPROVED"]


def test_step_nobody_could_ever_approve_is_refused(org):
    """A department manager holds the role for one department, never for the organization."""
    policy = {
        "name": "Managers",
        "priority": 11,
        "currency": "UAH",
        "steps": [{"role": "department_manager", "scope": "ORGANIZATION"}],
    }
    r = org["admin"].post("finance/policies", policy)
    assert r.status_code == 422 and r.json()["error"]["code"] == "role_needs_department"
    emp = add_member(org["admin"], department_id=org["eng"])
    add_member(org["admin"], roles=[{"role": "finance_approver"}])
    req = _req(emp, org["cat"], 1_000_00)
    _submit(emp, req["id"])
    r = org["admin"].post(
        f"finance/requests/{req['id']}/reassign",
        {"role": "department_manager", "scope": "ORGANIZATION", "reason": "on leave"},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "role_needs_department"


def test_small_amount_uses_fallback_not_large_policy(org):
    a = org["admin"]
    add_member(a, roles=[{"role": "finance_approver"}])
    a.post(
        "finance/policies",
        {
            "name": "Large",
            "priority": 10,
            "currency": "UAH",
            "min_amount_minor": 10_000_00,
            "steps": [{"role": "finance_approver"}],
        },
    )
    emp = add_member(a)
    sub = _submit(emp, _req(emp, org["cat"], 9_999_99)["id"])
    assert sub["policy_id"] is None


def test_policy_validation(org):
    a = org["admin"]
    r = a.post(
        "finance/policies",
        {"name": "x", "priority": 1, "currency": "UAH", "steps": [{"role": "employee"}]},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "role_cannot_approve"
    r = a.post(
        "finance/policies",
        {
            "name": "x",
            "priority": 1,
            "currency": "UAH",
            "min_amount_minor": 100,
            "max_amount_minor": 100,
            "steps": [{"role": "org_admin"}],
        },
    )
    assert r.status_code == 422
    emp = add_member(a)
    r = emp.post(
        "finance/policies",
        {"name": "x", "priority": 1, "currency": "UAH", "steps": [{"role": "org_admin"}]},
    )
    assert r.status_code == 403


def test_distinct_approvers(org):
    a = org["admin"]
    f1 = add_member(a, roles=[{"role": "finance_approver"}])
    f2 = add_member(a, roles=[{"role": "finance_approver"}])
    a.post(
        "finance/policies",
        {
            "name": "Two-man",
            "priority": 1,
            "currency": "UAH",
            "steps": [{"role": "finance_approver"}, {"role": "finance_approver"}],
        },
    )
    emp = add_member(a)
    rid = _req(emp, org["cat"], 500_00)["id"]
    _submit(emp, rid)
    f1.post(f"finance/requests/{rid}/approve")
    r = f1.post(f"finance/requests/{rid}/approve")
    assert r.status_code == 403 and r.json()["error"]["code"] == "approver_already_decided"
    assert f2.post(f"finance/requests/{rid}/approve").json()["status"] == "APPROVED"


def test_self_approval_forbidden_and_no_eligible_approver(org):
    a = org["admin"]
    rid = _req(a, org["cat"], 100_00)["id"]
    r = a.post(f"finance/requests/{rid}/submit")
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_eligible_approver"
    second = add_member(a, roles=[{"role": "org_admin"}])
    _submit(a, rid)
    r = a.post(f"finance/requests/{rid}/approve")
    assert r.status_code == 403 and r.json()["error"]["code"] == "self_approval_forbidden"
    assert second.post(f"finance/requests/{rid}/approve").json()["status"] == "APPROVED"


def test_reject_revise_resubmit_keeps_history(org):
    a = org["admin"]
    emp = add_member(a)
    rid = _req(emp, org["cat"], 100_00)["id"]
    _submit(emp, rid)
    assert a.post(f"finance/requests/{rid}/reject", {}).status_code == 422  # comment required
    r = a.post(f"finance/requests/{rid}/reject", {"comment": "too pricey"})
    assert r.json()["status"] == "REJECTED"
    assert a.post(f"finance/requests/{rid}/approve").status_code == 409
    emp.post(f"finance/requests/{rid}/revise")
    etag = emp.get(f"finance/requests/{rid}").headers["ETag"]
    r = emp.patch(
        f"finance/requests/{rid}", {"estimated_amount_minor": 80_00}, headers={"If-Match": etag}
    )
    assert r.status_code == 200
    sub = _submit(emp, rid)
    assert sub["approval_round"] == 2
    assert [(s["round"], s["status"]) for s in sub["steps"]] == [(1, "REJECTED"), (2, "PENDING")]
    drain()
    titles = [n["title"] for n in emp.get("notifications").json()["items"]]
    assert "Request rejected: Pizza" in titles


def test_policy_change_does_not_affect_in_flight_requests(org):
    a = org["admin"]
    fin = add_member(a, roles=[{"role": "finance_approver"}])
    p = a.post(
        "finance/policies",
        {"name": "P", "priority": 1, "currency": "UAH", "steps": [{"role": "finance_approver"}]},
    ).json()
    emp = add_member(a)
    rid = _req(emp, org["cat"], 100_00)["id"]
    _submit(emp, rid)
    a.patch(f"finance/policies/{p['id']}", {"active": False})
    assert fin.post(f"finance/requests/{rid}/approve").json()["status"] == "APPROVED"


def test_delegation(org):
    a = org["admin"]
    fin = add_member(a, roles=[{"role": "finance_approver"}])
    deputy = add_member(a)
    a.post(
        "finance/policies",
        {"name": "P", "priority": 1, "currency": "UAH", "steps": [{"role": "finance_approver"}]},
    )
    now = datetime.now(UTC)
    emp = add_member(a)
    rid = _req(emp, org["cat"], 100_00)["id"]
    _submit(emp, rid)
    assert deputy.post(f"finance/requests/{rid}/approve").status_code == 404
    assert (
        emp.post(
            "finance/delegations",
            {
                "delegate_user_id": deputy.user_id,
                "starts_at": iso(now),
                "ends_at": iso(now + timedelta(days=1)),
            },
        ).status_code
        == 403
    )  # employees hold no approval authority
    d = fin.post(
        "finance/delegations",
        {
            "delegate_user_id": deputy.user_id,
            "starts_at": iso(now - timedelta(minutes=1)),
            "ends_at": iso(now + timedelta(days=7)),
        },
    ).json()
    r = deputy.post(f"finance/requests/{rid}/approve")
    assert r.status_code == 200
    step = r.json()["steps"][0]
    assert step["decided_by_user_id"] == deputy.user_id
    assert step["on_behalf_of_user_id"] == fin.user_id
    # Revoked delegation stops working.
    rid2 = _req(emp, org["cat"], 100_00)["id"]
    _submit(emp, rid2)
    fin.post(f"finance/delegations/{d['id']}/revoke")
    assert deputy.post(f"finance/requests/{rid2}/approve").status_code == 404


def test_delegate_cannot_approve_delegators_own_request(org):
    a = org["admin"]
    fin = add_member(a, roles=[{"role": "finance_approver"}])
    add_member(a, roles=[{"role": "finance_approver"}])
    deputy = add_member(a)
    a.post(
        "finance/policies",
        {"name": "P", "priority": 1, "currency": "UAH", "steps": [{"role": "finance_approver"}]},
    )
    now = datetime.now(UTC)
    fin.post(
        "finance/delegations",
        {
            "delegate_user_id": deputy.user_id,
            "starts_at": iso(now - timedelta(minutes=1)),
            "ends_at": iso(now + timedelta(days=7)),
        },
    )
    rid = _req(fin, org["cat"], 100_00)["id"]
    _submit(fin, rid)
    r = deputy.post(f"finance/requests/{rid}/approve")
    assert r.status_code == 403 and r.json()["error"]["code"] == "self_approval_forbidden"


def test_budget_limit_enforced_on_final_approval(org):
    a = org["admin"]
    add_member(a, roles=[{"role": "org_admin"}])
    today = date.today()
    r = a.post(
        "finance/budgets",
        {
            "name": "Q",
            "category_id": org["cat"],
            "currency": "UAH",
            "period_start": today.isoformat(),
            "period_end": (today + timedelta(days=90)).isoformat(),
            "limit_minor": 50_000_00,
        },
    )
    assert r.status_code == 201
    emp = add_member(a)
    r1 = _req(emp, org["cat"], 30_000_00)["id"]
    r2 = _req(emp, org["cat"], 30_000_00)["id"]
    _submit(emp, r1)
    _submit(emp, r2)
    assert a.post(f"finance/requests/{r1}/approve").json()["status"] == "APPROVED"
    r = a.post(f"finance/requests/{r2}/approve")
    assert r.status_code == 409 and r.json()["error"]["code"] == "budget_exceeded"
    assert a.get(f"finance/requests/{r2}").json()["status"] == "PENDING_APPROVAL"
    rep = a.get("finance/reports/budgets").json()[0]
    assert rep["used_minor"] == 30_000_00 and rep["remaining_minor"] == 20_000_00
    assert rep["utilization_percent"] == 60.0
    assert rep["pending_minor"] == 30_000_00
    assert rep["reserved_pending_minor"] == 0
    # A budget in another currency is not affected.
    eur = _req(emp, org["cat"], 40_000_00, currency="EUR")["id"]
    _submit(emp, eur)
    assert a.post(f"finance/requests/{eur}/approve").json()["status"] == "APPROVED"


def test_concurrent_final_approvals_respect_budget(org):
    a = org["admin"]
    today = date.today()
    a.post(
        "finance/budgets",
        {
            "name": "Q",
            "currency": "UAH",
            "period_start": today.isoformat(),
            "period_end": (today + timedelta(days=90)).isoformat(),
            "limit_minor": 50_000_00,
        },
    )
    emp = add_member(a)
    ids = [_req(emp, org["cat"], 30_000_00)["id"] for _ in range(4)]
    for i in ids:
        _submit(emp, i)
    barrier = threading.Barrier(len(ids))
    codes = []

    def go(rid):
        c = a.clone()
        barrier.wait()
        codes.append(c.post(f"finance/requests/{rid}/approve").status_code)

    threads = [threading.Thread(target=go, args=(i,)) for i in ids]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(codes) == [200, 409, 409, 409]


def test_expenses_and_completion(org):
    a = org["admin"]
    emp = add_member(a)
    rid = _req(emp, org["cat"], 1_000_00)["id"]
    assert (
        emp.post(
            f"finance/requests/{rid}/expenses",
            {"amount_minor": 100, "currency": "UAH", "incurred_on": DAY},
        ).status_code
        == 409
    )
    _submit(emp, rid)
    a.post(f"finance/requests/{rid}/approve")
    base = {"currency": "UAH", "incurred_on": DAY}
    r = emp.post(
        f"finance/requests/{rid}/expenses", {**base, "amount_minor": 100, "currency": "EUR"}
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "currency_mismatch"
    r = emp.post(
        f"finance/requests/{rid}/expenses",
        {**base, "amount_minor": 600_00, "external_ref": "INV-1"},
        headers={"Idempotency-Key": "e1"},
    )
    assert r.status_code == 201
    replay = emp.post(
        f"finance/requests/{rid}/expenses",
        {**base, "amount_minor": 600_00, "external_ref": "INV-1"},
        headers={"Idempotency-Key": "e1"},
    )
    assert replay.json()["id"] == r.json()["id"]
    r = emp.post(
        f"finance/requests/{rid}/expenses", {**base, "amount_minor": 10_00, "external_ref": "INV-1"}
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "duplicate_expense"
    r = emp.post(f"finance/requests/{rid}/expenses", {**base, "amount_minor": 500_00})
    assert r.status_code == 409 and r.json()["error"]["code"] == "overspend"
    emp.post(f"finance/requests/{rid}/expenses", {**base, "amount_minor": 350_00})
    assert emp.post(f"finance/requests/{rid}/cancel").status_code == 409
    r = emp.post(f"finance/requests/{rid}/complete")
    assert r.json()["status"] == "COMPLETED" and r.json()["actual_amount_minor"] == 950_00


def test_overspend_tolerance_setting(org):
    a = org["admin"]
    a.patch("modules/finance", {"settings": {"overspend_tolerance_percent": 10}})
    emp = add_member(a)
    rid = _req(emp, org["cat"], 1_000_00)["id"]
    _submit(emp, rid)
    a.post(f"finance/requests/{rid}/approve")
    r = emp.post(
        f"finance/requests/{rid}/expenses",
        {"amount_minor": 1_100_00, "currency": "UAH", "incurred_on": DAY},
    )
    assert r.status_code == 201


def test_visibility(org):
    a = org["admin"]
    e1 = add_member(a, department_id=org["eng"])
    e2 = add_member(a, department_id=org["eng"])
    mgr = add_member(
        a,
        roles=[{"role": "department_manager", "department_id": org["sales"]}],
        department_id=org["sales"],
    )
    rid = _req(e1, org["cat"], 100_00)["id"]
    assert e2.get(f"finance/requests/{rid}").status_code == 404
    assert mgr.get(f"finance/requests/{rid}").status_code == 404
    assert a.get(f"finance/requests/{rid}").status_code == 200
    s = add_member(a, department_id=org["sales"])
    sid = _req(s, org["cat"], 100_00)["id"]
    assert [x["id"] for x in mgr.get("finance/requests").json()["items"]] == [sid]
    assert e2.get("finance/reports/summary", params={"group_by": "category"}).status_code == 403


def test_reports(org):
    a = org["admin"]
    emp = add_member(a, department_id=org["eng"])
    other = a.post("finance/categories", {"name": "Hardware"}).json()["id"]
    for cat, amt, cur in (
        (org["cat"], 100_00, "UAH"),
        (org["cat"], 200_00, "UAH"),
        (other, 300_00, "UAH"),
        (org["cat"], 50_00, "EUR"),
    ):
        rid = _req(emp, cat, amt, currency=cur)["id"]
        _submit(emp, rid)
        a.post(f"finance/requests/{rid}/approve")
    _req(emp, org["cat"], 999_00)  # drafts are excluded
    rows = a.get("finance/reports/summary", params={"group_by": "category"}).json()
    got = {(r["key"], r["currency"]): (r["requests"], r["approved_minor"]) for r in rows}
    assert got == {
        ("Hardware", "UAH"): (1, 300_00),
        ("Team events", "EUR"): (1, 50_00),
        ("Team events", "UAH"): (2, 300_00),
    }
    rows = a.get("finance/reports/summary", params={"group_by": "department"}).json()
    assert {r["key"] for r in rows} == {"Engineering"}
    stats = a.get("finance/reports/approvals").json()
    assert stats["approved"] == 4 and stats["pending"] == 0
    assert stats["avg_hours_to_decision"] is not None


def test_event_budget_link_and_cancellation(org):
    a = org["admin"]
    party = a.post(
        "events",
        {
            "title": "NY party",
            "template_id": template_id(a, "corporate_party"),
            "starts_at": iso(future(48)),
        },
    ).json()
    emp = add_member(a)
    rid = _req(a, org["cat"], 5_000_00, event_id=party["id"])["id"]
    add_member(a, roles=[{"role": "org_admin"}])
    _submit(a, rid)
    assert a.get("finance/requests", params={"event_id": party["id"]}).json()["total"] == 1
    r = _req_status(emp, org["cat"], party["id"])
    assert r == 404  # employee cannot see the draft event
    a.post(f"events/{party['id']}/cancel")
    assert a.get(f"finance/requests/{rid}").json()["status"] == "CANCELLED"
    webinar = a.post(
        "events",
        {
            "title": "W",
            "template_id": template_id(a, "webinar"),
            "starts_at": iso(future(48)),
            "location_mode": "ONLINE",
            "online_url": "https://meet.example.com/w",
        },
    ).json()
    r = a.post(
        "finance/requests",
        {
            "title": "x",
            "category_id": org["cat"],
            "estimated_amount_minor": 100,
            "expected_on": DAY,
            "event_id": webinar["id"],
        },
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "finance_capability_missing"


def _req_status(api, cat, event_id):
    return api.post(
        "finance/requests",
        {
            "title": "x",
            "category_id": cat,
            "estimated_amount_minor": 100,
            "expected_on": DAY,
            "event_id": event_id,
        },
    ).status_code


def test_module_disabled(org):
    a = org["admin"]
    a.patch("modules/finance", {"enabled": False})
    assert a.get("finance/requests").status_code == 403


def test_cross_tenant(org, app):
    a = org["admin"]
    emp = add_member(a)
    rid = _req(emp, org["cat"], 100_00)["id"]
    b = signup_login(app)
    create_org(b)
    assert b.get(f"finance/requests/{rid}").status_code == 404
    assert b.post(f"finance/requests/{rid}/approve").status_code == 404
    r = b.post(
        "finance/requests",
        {
            "title": "x",
            "category_id": org["cat"],
            "estimated_amount_minor": 100,
            "expected_on": DAY,
        },
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_category"
    assert b.get("finance/policies").json() == []
    assert b.get("finance/reports/summary", params={"group_by": "status"}).json() == []
    r = b.post(
        "finance/delegations",
        {
            "delegate_user_id": emp.user_id,
            "starts_at": iso(datetime.now(UTC)),
            "ends_at": iso(datetime.now(UTC) + timedelta(days=1)),
        },
    )
    assert r.status_code == 422


def test_pending_reservations_serialize_and_convert_once(org):
    admin = org["admin"]
    assert admin.patch("modules/finance", {"settings": {"reserve_pending": True}}).is_success
    for name, scope in [("All", {}), ("Category", {"category_id": org["cat"]})]:
        assert (
            admin.post(
                "finance/budgets",
                {
                    "name": name,
                    "currency": "UAH",
                    "period_start": DAY,
                    "period_end": (date.fromisoformat(DAY) + timedelta(days=30)).isoformat(),
                    "limit_minor": 50000,
                    **scope,
                },
            ).status_code
            == 201
        )
    employee = add_member(admin)
    ids = [_req(employee, org["cat"], 30000)["id"] for _ in range(2)]
    barrier = threading.Barrier(2)
    results = {}

    def submit(rid):
        client = employee.clone()
        barrier.wait(timeout=10)
        results[rid] = client.post(f"finance/requests/{rid}/submit").status_code

    threads = [threading.Thread(target=submit, args=(rid,)) for rid in ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results.values()) == [200, 409]
    winner, other = sorted(ids, key=results.__getitem__)

    def check(pending, used):
        reports = admin.get("finance/reports/budgets").json()
        assert len(reports) == 2
        for b in reports:
            assert b["reserved_pending_minor"] == pending
            assert b["outstanding_minor"] == used - pending
            assert (b["pending_minor"], b["used_minor"], b["remaining_minor"]) == (
                pending,
                used,
                50000 - used,
            )

    check(30000, 30000)
    assert employee.post(f"finance/requests/{winner}/cancel").is_success
    check(0, 0)
    _submit(employee, other)
    assert admin.post(
        f"finance/requests/{other}/approve", {"approved_amount_minor": 20000}
    ).is_success
    check(0, 20000)
