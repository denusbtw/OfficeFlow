from datetime import UTC, datetime, timedelta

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

DEADLINE = iso(datetime.now(UTC) + timedelta(hours=3))


@pytest.fixture
def food(admin):
    om = add_member(admin, roles=[{"role": "office_manager"}], name="Office Manager")
    pizza = om.post(
        "food/vendors",
        {
            "name": "Pizzeria",
            "kind": "RESTAURANT",
            "currency": "UAH",
            "delivery_fee_minor": 50_00,
            "integration": "SIMULATED",
        },
    ).json()
    sushi = om.post(
        "food/vendors",
        {
            "name": "Sushi",
            "kind": "RESTAURANT",
            "currency": "UAH",
            "min_order_minor": 0,
            "integration": "MANUAL",
        },
    ).json()
    items = {}
    for v, name, price in (
        (pizza, "Margherita", 300_00),
        (pizza, "Cola", 40_00),
        (sushi, "Set", 450_00),
    ):
        r = om.post(f"food/vendors/{v['id']}/menu", {"name": name, "price_minor": price})
        assert r.status_code == 201, r.text
        items[name] = r.json()["id"]
    users = [add_member(admin, name=f"U{i}") for i in range(3)]
    return {
        "admin": admin,
        "om": om,
        "pizza": pizza,
        "sushi": sushi,
        "items": items,
        "users": users,
    }


def _session(api, f, **extra):
    body = {
        "title": "Friday lunch",
        "vendor_ids": [f["pizza"]["id"], f["sushi"]["id"]],
        "vendor_policy": "MULTIPLE",
        "funding": "COMPANY",
        "deadline_at": DEADLINE,
        **extra,
    }
    r = api.post("food/sessions", body)
    assert r.status_code == 201, r.text
    return r.json()


def _order(api, sid, *lines):
    r = api.put(
        f"food/sessions/{sid}/my-order",
        {"lines": [{"menu_item_id": i, "quantity": q} for i, q in lines]},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _share(api, sid, item, users, weights=None):
    r = api.post(
        f"food/sessions/{sid}/shared-items",
        {
            "menu_item_id": item,
            "shares": [
                {"user_id": u.user_id, "weight": (weights or {}).get(u.user_id, 1)} for u in users
            ],
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_vendor_management_permissions(food):
    emp = food["users"][0]
    assert (
        emp.post("food/vendors", {"name": "X", "kind": "OTHER", "currency": "UAH"}).status_code
        == 403
    )
    assert [v["name"] for v in emp.get("food/vendors").json()] == ["Pizzeria", "Sushi"]
    assert len(emp.get(f"food/vendors/{food['pizza']['id']}/menu").json()) == 2
    r = food["om"].post("food/vendors", {"name": "Euro", "kind": "OTHER", "currency": "EUR"})
    eur = r.json()["id"]
    r = food["om"].post(
        "food/sessions",
        {
            "title": "x",
            "vendor_ids": [eur],
            "vendor_policy": "SINGLE",
            "funding": "COMPANY",
            "deadline_at": DEADLINE,
        },
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "currency_mismatch"
    assert (
        emp.post(
            "food/sessions",
            {
                "title": "x",
                "vendor_ids": [food["pizza"]["id"]],
                "vendor_policy": "SINGLE",
                "funding": "COMPANY",
                "deadline_at": DEADLINE,
            },
        ).status_code
        == 403
    )


def test_session_validation(food):
    om = food["om"]
    base = {"title": "x", "funding": "COMPANY", "deadline_at": DEADLINE}
    r = om.post(
        "food/sessions",
        {
            **base,
            "vendor_policy": "SINGLE",
            "vendor_ids": [food["pizza"]["id"], food["sushi"]["id"]],
        },
    )
    assert r.status_code == 422 and "exactly one vendor" in r.text, r.text
    r = om.post(
        "food/sessions",
        {
            **base,
            "vendor_policy": "SINGLE",
            "funding": "MIXED",
            "vendor_ids": [food["pizza"]["id"]],
        },
    )
    assert r.status_code == 422 and "company_allowance_minor" in r.text, r.text
    r = om.post(
        "food/sessions",
        {
            **base,
            "vendor_policy": "SINGLE",
            "vendor_ids": [food["pizza"]["id"]],
            "deadline_at": iso(datetime.now(UTC) - timedelta(minutes=1)),
        },
    )
    assert r.status_code == 422 and "deadline" in r.text, r.text


def test_full_multi_vendor_flow_with_shared_pizza(food):
    om, (u1, u2, u3), it = food["om"], food["users"], food["items"]
    s = _session(om, food, funding="MIXED", company_allowance_minor=150_00)
    sid = s["id"]
    _share(u1, sid, it["Margherita"], [u1, u2, u3])
    _order(u1, sid, (it["Set"], 1))
    _order(u2, sid, (it["Cola"], 2))
    mine = u1.get(f"food/sessions/{sid}/my-order").json()
    assert mine["items_minor"] == 100_00 + 450_00
    assert mine["shared"][0]["my_share_minor"] == 100_00
    # Editing before the deadline replaces the selection.
    _order(u3, sid, (it["Cola"], 1))
    _order(u3, sid)  # removes own lines; u3 still shares the pizza
    assert om.post(f"food/sessions/{sid}/close").json()["status"] == "LOCKED"
    r = u3.put(f"food/sessions/{sid}/my-order", {"lines": []})
    assert r.status_code == 409 and r.json()["error"]["code"] == "ordering_closed"

    summ = om.get(f"food/sessions/{sid}/summary").json()
    groups = {g["vendor_name"]: g for g in summ["groups"]}
    assert groups["Pizzeria"]["subtotal_minor"] == 300_00 + 80_00
    assert groups["Pizzeria"]["delivery_fee_minor"] == 50_00
    assert groups["Pizzeria"]["participants"] == 3
    assert groups["Sushi"]["participants"] == 1
    assert all(g["status"] == "PENDING" for g in summ["groups"])
    costs = {c["user_id"]: c for c in summ["participants"]}
    # fee 5000 split by pizzeria spend 10000:18000:10000 -> 1316/2369/1315 (largest remainder)
    assert sum(c["delivery_fee_share_minor"] for c in costs.values()) == 50_00
    assert summ["total_minor"] == 300_00 + 80_00 + 50_00 + 450_00
    assert summ["company_total_minor"] + summ["employee_total_minor"] == summ["total_minor"]
    assert costs[u1.user_id]["company_pays_minor"] == 150_00
    assert costs[u1.user_id]["employee_pays_minor"] == costs[u1.user_id]["total_minor"] - 150_00

    assert om.post(f"food/sessions/{sid}/finalize").json()["status"] == "READY_FOR_SUBMISSION"
    gid = {g["vendor_name"]: g["id"] for g in summ["groups"]}
    csv = om.get(f"food/groups/{gid['Pizzeria']}/export.csv").text
    assert "Margherita,1,30000,30000" in csv and "Cola,2,4000,8000" in csv
    assert om.post(f"food/groups/{gid['Pizzeria']}/submit").status_code == 204
    assert om.post(f"food/groups/{gid['Sushi']}/submit").status_code == 204
    drain()
    groups = {g["vendor_name"]: g for g in om.get(f"food/sessions/{sid}/summary").json()["groups"]}
    assert groups["Pizzeria"]["status"] == "CONFIRMED"
    assert groups["Pizzeria"]["external_ref"].startswith("SIM-")
    assert groups["Sushi"]["status"] == "SUBMITTED"  # manual vendor: a person confirms
    om.post(f"food/groups/{gid['Sushi']}/confirm", {"external_ref": "phone order 17"})
    om.post(f"food/groups/{gid['Sushi']}/deliver")
    om.post(f"food/groups/{gid['Pizzeria']}/deliver")
    assert om.get(f"food/sessions/{sid}").json()["status"] == "COMPLETED"
    titles = [n["title"] for n in u2.get("notifications").json()["items"]]
    assert "Food order locked: Friday lunch" in titles


def test_price_snapshot(food):
    om, (u1, *_), it = food["om"], food["users"], food["items"]
    sid = _session(om, food)["id"]
    _order(u1, sid, (it["Cola"], 1))
    om.patch(f"food/menu-items/{it['Cola']}", {"price_minor": 99_00})
    assert u1.get(f"food/sessions/{sid}/my-order").json()["items_minor"] == 40_00


def test_unavailable_and_foreign_items_rejected(food, app):
    om, (u1, *_), it = food["om"], food["users"], food["items"]
    sid = _session(om, food, vendor_ids=[food["pizza"]["id"]], vendor_policy="SINGLE")["id"]
    r = u1.put(f"food/sessions/{sid}/my-order", {"lines": [{"menu_item_id": it["Set"]}]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "item_not_orderable"
    om.patch(f"food/menu-items/{it['Cola']}", {"available": False})
    r = u1.put(f"food/sessions/{sid}/my-order", {"lines": [{"menu_item_id": it["Cola"]}]})
    assert r.status_code == 422


def test_shared_item_rules(food, admin):
    om, (u1, u2, _), it = food["om"], food["users"], food["items"]
    sid = _session(om, food)["id"]
    r = u1.post(
        f"food/sessions/{sid}/shared-items",
        {
            "menu_item_id": it["Margherita"],
            "shares": [{"user_id": u2.user_id}, {"user_id": om.user_id}],
        },
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "creator_not_sharing"
    r = u1.post(
        f"food/sessions/{sid}/shared-items",
        {
            "menu_item_id": it["Margherita"],
            "shares": [{"user_id": u1.user_id}, {"user_id": u1.user_id}],
        },
    )
    assert r.status_code == 422
    # Weighted: 2:1 split of 30000 -> 20000 / 10000
    _share(u1, sid, it["Margherita"], [u1, u2], {u1.user_id: 2})
    assert u2.get(f"food/sessions/{sid}/my-order").json()["items_minor"] == 100_00
    sh = u1.get(f"food/sessions/{sid}/my-order").json()["shared"][0]
    assert sh["my_share_minor"] == 200_00
    assert u2.request("DELETE", f"food/shared-items/{sh['shared_item_id']}").status_code == 403
    assert u1.request("DELETE", f"food/shared-items/{sh['shared_item_id']}").status_code == 204


def test_vendor_threshold_requires_explicit_decision(food):
    om, (u1, u2, u3), it = food["om"], food["users"], food["items"]
    sid = _session(om, food, threshold_percent=50)["id"]
    for u in (u1, u2, u3):
        _order(u, sid, (it["Cola"], 1))
    _order(u3, sid, (it["Cola"], 1), (it["Set"], 1))  # sushi: 1 of 3 people = 33%
    om.post(f"food/sessions/{sid}/close")
    groups = {g["vendor_name"]: g for g in om.get(f"food/sessions/{sid}/summary").json()["groups"]}
    assert groups["Sushi"]["status"] == "INELIGIBLE"
    assert groups["Sushi"]["ineligible_reasons"] == ["BELOW_THRESHOLD"]
    assert groups["Pizzeria"]["status"] == "PENDING"
    r = om.post(f"food/sessions/{sid}/finalize")
    assert r.status_code == 409 and r.json()["error"]["code"] == "ineligible_groups_pending"
    om.post(f"food/groups/{groups['Sushi']['id']}/drop", {"note": "too few people"})
    drain()
    titles = [n["title"] for n in u3.get("notifications").json()["items"]]
    assert "Your order from Sushi was dropped: Friday lunch" in titles
    assert u1.get("notifications").json()["total"] == 1  # only the lock notice
    summ = om.get(f"food/sessions/{sid}/summary").json()
    assert summ["total_minor"] == 3 * 40_00 + 50_00  # sushi excluded, nothing moved
    assert om.post(f"food/sessions/{sid}/finalize").json()["status"] == "READY_FOR_SUBMISSION"


def test_keep_ineligible_group_and_min_order(food):
    om, (u1, *_), it = food["om"], food["users"], food["items"]
    om.patch(f"food/vendors/{food['sushi']['id']}", {"min_order_minor": 1_000_00})
    sid = _session(om, food)["id"]
    _order(u1, sid, (it["Set"], 1))
    om.post(f"food/sessions/{sid}/close")
    g = om.get(f"food/sessions/{sid}/summary").json()["groups"][0]
    assert g["ineligible_reasons"] == ["MIN_ORDER_NOT_MET"]
    assert (
        om.post(f"food/groups/{g['id']}/keep", {"note": "paying the difference"}).status_code == 204
    )
    assert om.post(f"food/sessions/{sid}/finalize").status_code == 200


def test_finance_handoff(food):
    a, om, (u1, *_), it = food["admin"], food["om"], food["users"], food["items"]
    cat = a.post("finance/categories", {"name": "Meals"}).json()["id"]
    sid = _session(om, food, finance_category_id=cat)["id"]
    _order(u1, sid, (it["Set"], 1))
    om.post(f"food/sessions/{sid}/close")
    s = om.post(f"food/sessions/{sid}/finalize").json()
    assert s["status"] == "PENDING_APPROVAL" and s["finance_request_id"]
    req = a.get(f"finance/requests/{s['finance_request_id']}").json()
    assert req["estimated_amount_minor"] == 450_00 and req["status"] == "PENDING_APPROVAL"
    a.post(f"finance/requests/{req['id']}/reject", {"comment": "use cafeteria"})
    s = om.get(f"food/sessions/{sid}").json()
    assert s["status"] == "LOCKED" and s["finance_request_id"] is None
    s = om.post(f"food/sessions/{sid}/finalize").json()
    a.post(f"finance/requests/{s['finance_request_id']}/approve")
    assert om.get(f"food/sessions/{sid}").json()["status"] == "READY_FOR_SUBMISSION"


def test_employee_funded_session_skips_finance(food):
    a, om, (u1, *_), it = food["admin"], food["om"], food["users"], food["items"]
    cat = a.post("finance/categories", {"name": "Meals"}).json()["id"]
    sid = _session(om, food, funding="EMPLOYEE", finance_category_id=cat)["id"]
    _order(u1, sid, (it["Set"], 1))
    om.post(f"food/sessions/{sid}/close")
    assert om.post(f"food/sessions/{sid}/finalize").json()["status"] == "READY_FOR_SUBMISSION"


def test_event_link_and_cancellation(food):
    a, om = food["admin"], food["om"]
    ev = a.post(
        "events",
        {
            "title": "Team lunch",
            "template_id": template_id(a, "team_lunch"),
            "visibility": "ORGANIZATION",
            "starts_at": iso(future(48)),
        },
    ).json()
    r = om.post(
        "food/sessions",
        {
            "title": "x",
            "vendor_ids": [food["pizza"]["id"]],
            "vendor_policy": "SINGLE",
            "funding": "COMPANY",
            "deadline_at": DEADLINE,
            "event_id": ev["id"],
        },
    )
    assert r.status_code == 404  # office manager cannot see the admin's draft event
    sid = _session(a, food, event_id=ev["id"])["id"]
    a.post(f"events/{ev['id']}/cancel")
    assert a.get(f"food/sessions/{sid}").json()["status"] == "CANCELLED"
    train = a.post(
        "events",
        {"title": "T", "template_id": template_id(a, "training"), "starts_at": iso(future(48))},
    ).json()
    r = a.post(
        "food/sessions",
        {
            "title": "x",
            "vendor_ids": [food["pizza"]["id"]],
            "vendor_policy": "SINGLE",
            "funding": "COMPANY",
            "deadline_at": DEADLINE,
            "event_id": train["id"],
        },
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "food_capability_missing"


def test_department_audience(food, admin):
    eng = create_department(admin, "Eng")
    e = add_member(admin, department_id=eng)
    om, it = food["om"], food["items"]
    sid = _session(om, food, audience="DEPARTMENT", department_id=eng)["id"]
    _order(e, sid, (it["Cola"], 1))
    outsider = food["users"][0]
    assert outsider.get(f"food/sessions/{sid}").status_code == 404
    r = e.post(
        f"food/sessions/{sid}/shared-items",
        {
            "menu_item_id": it["Margherita"],
            "shares": [{"user_id": e.user_id}, {"user_id": outsider.user_id}],
        },
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_users"


def test_only_organizer_manages_and_summary_is_private(food):
    om, (u1, *_), it = food["om"], food["users"], food["items"]
    sid = _session(om, food)["id"]
    _order(u1, sid, (it["Cola"], 1))
    assert u1.post(f"food/sessions/{sid}/close").status_code == 403
    assert u1.get(f"food/sessions/{sid}/summary").status_code == 403
    assert om.post(f"food/sessions/{sid}/cancel").json()["status"] == "CANCELLED"


def test_empty_session_cannot_close(food):
    sid = _session(food["om"], food)["id"]
    r = food["om"].post(f"food/sessions/{sid}/close")
    assert r.status_code == 409 and r.json()["error"]["code"] == "empty_session"


def test_cross_tenant(food, app):
    om, it = food["om"], food["items"]
    sid = _session(om, food)["id"]
    b = signup_login(app)
    create_org(b)
    assert b.get(f"food/sessions/{sid}").status_code == 404
    assert b.get(f"food/vendors/{food['pizza']['id']}/menu").status_code == 404
    assert b.get("food/vendors").json() == []
    bv = b.post("food/vendors", {"name": "B", "kind": "OTHER", "currency": "UAH"}).json()
    bs = b.post(
        "food/sessions",
        {
            "title": "b",
            "vendor_ids": [bv["id"]],
            "vendor_policy": "SINGLE",
            "funding": "COMPANY",
            "deadline_at": DEADLINE,
        },
    ).json()
    r = b.put(f"food/sessions/{bs['id']}/my-order", {"lines": [{"menu_item_id": it["Cola"]}]})
    assert r.status_code == 422


def test_session_create_idempotent(admin):
    from tests.conftest import future, iso

    r = admin.post("food/vendors", {"name": "Idem Pizza", "kind": "RESTAURANT", "currency": "UAH"})
    assert r.status_code == 201, r.text
    body = {
        "title": "Lunch",
        "vendor_ids": [r.json()["id"]],
        "vendor_policy": "SINGLE",
        "funding": "EMPLOYEE",
        "deadline_at": iso(future(hours=30)),
    }
    h = {"Idempotency-Key": "food-1"}
    a = admin.post("food/sessions", body, headers=h)
    b = admin.post("food/sessions", body, headers=h)
    assert a.status_code == b.status_code == 201, a.text
    assert a.json()["id"] == b.json()["id"] and b.headers["Idempotent-Replayed"] == "true"
    assert len(admin.get("food/sessions").json()) == 1
