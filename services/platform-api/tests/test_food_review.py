"""A food order must cost, notify and settle what really happened at the vendor."""

import csv
import io
import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.core.db import get_engine
from app.core.scheduler import run_due
from app.modules.finance import facade
from app.modules.food import service
from app.modules.food.models import FulfillmentGroup
from tests.conftest import add_member, create_org, future, iso, signup_login
from tests.test_fix_business_food_finance import (
    actual,
    code,
    flow,
    ok,
    order,
    session,
    vendor,
)


def summary(api, sid):
    return ok(api.get(f"food/sessions/{sid}/summary"))


def status(api, sid):
    return ok(api.get(f"food/sessions/{sid}"))["status"]


def closed(api, sid):
    """Closed and finalized; returns the ids of the vendor groups."""
    ok(api.post(f"food/sessions/{sid}/close"))
    ok(api.post(f"food/sessions/{sid}/finalize"))
    return [g["id"] for g in summary(api, sid)["groups"]]


def pending(admin, **kw):
    """A company-paid order of 100.00 whose expense request waits for approval."""
    boss = add_member(admin, roles=[{"role": "org_admin"}])
    cat = ok(admin.post("finance/categories", {"name": "Food"}))
    v, item = vendor(admin)
    s = session(admin, [v], finance_category_id=cat["id"], **kw)
    ok(order(add_member(admin), s["id"], item))
    (gid,) = closed(admin, s["id"])
    return boss, s["id"], ok(admin.get(f"food/sessions/{s['id']}"))["finance_request_id"], gid


def request(api, fid):
    return ok(api.get(f"finance/requests/{fid}"))


def event(api, start, **kw):
    body = {
        "title": "Offsite",
        "category": "meeting",
        "capabilities": ["rsvp", "food", "finance"],
        "starts_at": iso(start),
        "ends_at": iso(start + timedelta(hours=2)),
        **kw,
    }
    return ok(api.post("events", body))


def substitute(api, gid, item, delta, **kw):
    body = {
        "original_menu_item_id": item["id"],
        "substitute_name": "Other",
        "price_delta_minor": delta,
    }
    return api.post(f"food/groups/{gid}/substitute", body, **kw)


# ------------------------------------------------------------------ what the vendor must know


def test_dietary_notes_reach_the_organizer_and_the_vendor_file(admin):
    v, item = vendor(admin)
    s = session(admin, [v], funding="EMPLOYEE")
    line = {"menu_item_id": item["id"], "quantity": 2, "dietary_note": "no nuts", "note": "hot"}
    ok(admin.put(f"food/sessions/{s['id']}/my-order", {"lines": [line]}))
    ok(order(add_member(admin), s["id"], item))
    (gid,) = closed(admin, s["id"])
    (row,) = summary(admin, s["id"])["groups"][0]["lines"]
    assert row["quantity"] == 3 and row["notes"] == ["2 x no nuts; hot"]
    text = admin.get(f"food/groups/{gid}/export.csv").text
    assert ["Dish A", "3", "10000", "30000", "2 x no nuts; hot"] in list(
        csv.reader(io.StringIO(text))
    )


# ------------------------------------------------------------------ who pays


def test_a_substitute_is_paid_by_those_who_ordered_the_original(admin):
    v, item = vendor(admin)
    salad = ok(admin.post(f"food/vendors/{v['id']}/menu", {"name": "Salad", "price_minor": 50_00}))
    s = session(admin, [v], funding="EMPLOYEE")
    a, b = add_member(admin), add_member(admin)
    ok(order(a, s["id"], item))
    ok(order(b, s["id"], salad))
    (gid,) = closed(admin, s["id"])
    ok(admin.post(f"food/groups/{gid}/submit"))
    ok(substitute(admin, gid, item, 25_00))
    sm = summary(admin, s["id"])
    owes = {c["user_id"]: c["total_minor"] for c in sm["participants"]}
    assert owes == {a.user_id: 125_00, b.user_id: 50_00}
    assert sm["total_minor"] == sm["groups"][0]["total_minor"] == 175_00


def test_a_substitute_replaces_an_ordered_item_and_never_costs_less_than_nothing(admin):
    v, item = vendor(admin)
    unordered = ok(admin.post(f"food/vendors/{v['id']}/menu", {"name": "Tea", "price_minor": 100}))
    s = session(admin, [v], funding="EMPLOYEE")
    ok(order(admin, s["id"], item))
    (gid,) = closed(admin, s["id"])
    ok(admin.post(f"food/groups/{gid}/submit"))
    r = substitute(admin, gid, unordered, 0)
    assert r.status_code == 422 and code(r) == "item_not_in_order", r.text
    ok(substitute(admin, gid, item, -60_00))
    assert substitute(admin, gid, item, -60_00).status_code == 422


def test_a_dearer_substitute_within_the_allowance_still_needs_approved_money(admin):
    _, _, (a, _), item = flow(admin, funding="MIXED", allowance=150_00)
    r = substitute(admin, a, item, 40_00)
    assert r.status_code == 409 and code(r) == "overspend", r.text


def test_nobody_is_charged_for_a_vendor_that_failed(admin):
    s, fid, (a, b), _ = flow(admin)
    ok(admin.post(f"food/groups/{a}/deliver", {}))
    ok(admin.post(f"food/groups/{b}/fail", {}))
    sm = summary(admin, s["id"])
    assert len(sm["participants"]) == 1
    assert sm["company_total_minor"] == sm["total_minor"] == 100_00 == actual(admin, fid)


def test_a_failed_vendor_gives_the_monthly_subsidy_back(admin):
    limit = {"settings": {"monthly_subsidy_limit_minor": 100_00}}
    ok(admin.patch("modules/food", limit))
    (v1, i1), (v2, i2) = vendor(admin, "A"), vendor(admin, "B")
    eater, other = add_member(admin), add_member(admin)
    deadline = iso(datetime.now(UTC) + timedelta(minutes=1))
    s = session(admin, [v1, v2], deadline_at=deadline)
    ok(order(eater, s["id"], i1))
    ok(order(other, s["id"], i2))
    closed(admin, s["id"])
    for g in summary(admin, s["id"])["groups"]:
        ok(admin.post(f"food/groups/{g['id']}/submit"))
        ok(admin.post(f"food/groups/{g['id']}/confirm", {}))
        end = "fail" if g["vendor_id"] == v1["id"] else "deliver"
        ok(admin.post(f"food/groups/{g['id']}/{end}", {}))
    again = session(admin, [v1], deadline_at=deadline)
    ok(order(eater, again["id"], i1))
    assert order(other, again["id"], i1).status_code == 409


def test_the_subsidy_month_is_the_organizations_month(admin):
    """1 March 00:30 in Kyiv is still February in UTC."""
    ok(admin.patch("modules/food", {"settings": {"monthly_subsidy_limit_minor": 100_00}}))
    v, item = vendor(admin)
    year = datetime.now(UTC).year + 1
    february = session(admin, [v], deadline_at=f"{year}-02-10T10:00:00Z")
    march = session(admin, [v], deadline_at=f"{year}-02-28T22:30:00Z")
    if year % 4 == 0:
        march = session(admin, [v], deadline_at=f"{year}-02-29T22:30:00Z")
    eater = add_member(admin)
    ok(order(eater, february["id"], item))
    ok(order(eater, march["id"], item))
    late_march = session(admin, [v], deadline_at=f"{year}-03-20T10:00:00Z")
    assert order(eater, late_march["id"], item).status_code == 409


# ------------------------------------------------------------------ finance


def test_an_order_is_not_sent_for_more_than_finance_approved(admin):
    boss, sid, fid, gid = pending(admin)
    ok(boss.post(f"finance/requests/{fid}/approve", {"approved_amount_minor": 40_00}))
    r = admin.post(f"food/groups/{gid}/submit")
    assert r.status_code == 409 and code(r) == "overspend", r.text


def test_nothing_delivered_releases_the_approved_money(admin):
    boss, sid, fid, gid = pending(admin)
    ok(boss.post(f"finance/requests/{fid}/approve", {}))
    ok(admin.post(f"food/groups/{gid}/submit"))
    ok(admin.post(f"food/groups/{gid}/confirm", {}))
    ok(admin.post(f"food/groups/{gid}/partial-deliver", {"delivered_amount_minor": 0}))
    assert status(admin, sid) == "COMPLETED"
    assert request(admin, fid)["status"] == "CANCELLED"


def test_money_of_an_order_at_the_vendor_cannot_be_withdrawn(admin):
    s, fid, (a, b), _ = flow(admin)
    r = admin.post(f"finance/requests/{fid}/cancel", {})
    assert r.status_code == 409 and code(r) == "food_order_submitted", r.text
    for gid in (a, b):
        ok(admin.post(f"food/groups/{gid}/deliver", {}))
    assert actual(admin, fid) == 200_00


def test_a_delivery_finance_did_not_record_is_said_aloud(admin):
    s, fid, (a, b), _ = flow(admin)
    ok(admin.patch("modules/finance", {"enabled": False}))
    for gid in (a, b):
        ok(admin.post(f"food/groups/{gid}/deliver", {}))
    done = ok(admin.get(f"food/sessions/{s['id']}"))
    assert done["status"] == "COMPLETED"
    assert "200.00 UAH was not recorded in Finance" in (done["status_reason"] or "")


def test_a_pending_order_goes_on_when_finance_is_switched_off(admin):
    _, sid, _, gid = pending(admin)
    assert admin.post(f"food/sessions/{sid}/finalize").status_code == 409
    ok(admin.patch("modules/finance", {"enabled": False}))
    assert ok(admin.post(f"food/sessions/{sid}/finalize"))["status"] == "READY_FOR_SUBMISSION"
    ok(admin.post(f"food/groups/{gid}/submit"))


def test_cancelling_with_finance_off_leaves_no_request_to_approve(admin):
    boss, sid, fid, _ = pending(admin)
    ok(admin.patch("modules/finance", {"enabled": False}))
    ok(admin.post(f"food/sessions/{sid}/cancel"))
    ok(admin.patch("modules/finance", {"enabled": True}))
    assert request(boss, fid)["status"] == "CANCELLED"


def test_a_refund_with_finance_off_still_corrects_the_spend(admin):
    _, fid, (a, b), _ = flow(admin)
    for gid in (a, b):
        ok(admin.post(f"food/groups/{gid}/deliver", {}))
    ok(admin.patch("modules/finance", {"enabled": False}))
    ok(admin.post(f"food/groups/{a}/refund", {"refund_minor": 30_00}))
    ok(admin.patch("modules/finance", {"enabled": True}))
    assert actual(admin, fid) == 170_00


def test_a_retried_refund_or_substitution_counts_once(admin):
    s, fid, (a, b), item = flow(admin)
    for _ in range(2):
        ok(substitute(admin, a, item, -10_00, headers={"Idempotency-Key": "sub"}))
    for gid in (a, b):
        ok(admin.post(f"food/groups/{gid}/deliver", {}))
    assert actual(admin, fid) == 190_00
    for _ in range(2):
        r = admin.post(
            f"food/groups/{a}/refund", {"refund_minor": 30_00}, headers={"Idempotency-Key": "r"}
        )
        ok(r)
    assert actual(admin, fid) == 160_00


def test_office_manager_finalizes_an_order_linked_to_someone_elses_event(admin):
    organizer = add_member(admin, roles=[{"role": "event_organizer"}])
    ev = event(organizer, future(72), visibility="ORGANIZATION")
    ok(organizer.post(f"events/{ev['id']}/publish"))
    cat = ok(admin.post("finance/categories", {"name": "Food"}))
    v, item = vendor(admin)
    s = session(organizer, [v], event_id=ev["id"], finance_category_id=cat["id"])
    ok(order(organizer, s["id"], item))
    manager = add_member(admin, roles=[{"role": "office_manager"}])
    ok(manager.post(f"food/sessions/{s['id']}/close"))
    done = ok(manager.post(f"food/sessions/{s['id']}/finalize"))
    assert done["status"] == "PENDING_APPROVAL"


# ------------------------------------------------------------------ events


def test_food_never_arrives_after_an_event_that_moved_closer(admin):
    start = future(24 * 10)
    ev = event(admin, start, visibility="ORGANIZATION")
    v, _ = vendor(admin)
    deadline = iso(start - timedelta(days=4))
    s = session(admin, [v], event_id=ev["id"], delivery_at=iso(start), deadline_at=deadline)
    ok(admin.post(f"events/{ev['id']}/publish"))
    version = ok(admin.get(f"events/{ev['id']}"))["version"]
    new = start - timedelta(days=7)
    body = {"starts_at": iso(new), "ends_at": iso(new + timedelta(hours=2))}
    ok(admin.post(f"events/{ev['id']}/reschedule", body, headers={"If-Match": str(version)}))
    moved = ok(admin.get(f"food/sessions/{s['id']}"))
    assert abs(datetime.fromisoformat(moved["delivery_at"]) - new) < timedelta(seconds=1)
    assert moved["deadline_at"] <= moved["delivery_at"]


def test_a_food_order_does_not_reveal_an_invite_only_event(admin):
    ev = event(admin, future(72), visibility="INVITE_ONLY")
    v, _ = vendor(admin)
    s = session(admin, [v], event_id=ev["id"])
    outsider = add_member(admin)
    assert ok(admin.get(f"food/sessions/{s['id']}"))["event_id"] == ev["id"]
    assert ok(outsider.get(f"food/sessions/{s['id']}"))["event_id"] is None
    assert [x["event_id"] for x in ok(outsider.get("food/sessions"))] == [None]


# ------------------------------------------------------------------ lists, jobs, offboarding


def test_sessions_are_listed_in_pages(admin):
    v, _ = vendor(admin)
    ids = {session(admin, [v])["id"] for _ in range(3)}
    first = ok(admin.get("food/sessions?limit=2"))
    rest = ok(admin.get("food/sessions?limit=2&offset=2"))
    assert len(first) == 2 and {s["id"] for s in first + rest} == ids
    assert all(s["vendor_ids"] == [v["id"]] for s in first + rest)


def test_a_switched_off_organization_does_not_block_the_deadline_job(admin, app, monkeypatch):
    monkeypatch.setattr(get_settings(), "job_batch_size", 1)
    off = signup_login(app)
    create_org(off)
    v, _ = vendor(off)
    session(off, [v], deadline_at=iso(datetime.now(UTC) + timedelta(hours=1)))
    ok(off.patch("modules/food", {"enabled": False}))
    v, item = vendor(admin)
    s = session(admin, [v])
    ok(order(admin, s["id"], item))
    later = datetime.now(UTC) + timedelta(hours=4)
    run_due(sessionmaker(get_engine()), now=later, only={"food.autoclose"})
    assert status(admin, s["id"]) == "LOCKED"


def test_offboarding_waits_for_a_session_that_is_being_closed(admin, monkeypatch):
    v, item = vendor(admin)
    s = session(admin, [v], funding="EMPLOYEE")
    leaver = add_member(admin)
    ok(order(leaver, s["id"], item))
    ok(order(admin, s["id"], item))
    members = ok(admin.get("organizations/current/members"))
    members = members["items"] if isinstance(members, dict) else members
    m = next(x for x in members if x["user_id"] == leaver.user_id)
    path = f"organizations/current/members/{m.get('membership_id', m.get('id'))}"
    done = []
    remover = threading.Thread(
        target=lambda: done.append(admin.clone().patch(path, {"status": "DEACTIVATED"}))
    )
    compute = service.compute

    def totals_then_offboarding(*args, **kw):
        monkeypatch.setattr(service, "compute", compute)
        out = compute(*args, **kw)
        remover.start()
        remover.join(2)
        return out

    monkeypatch.setattr(service, "compute", totals_then_offboarding)
    ok(admin.post(f"food/sessions/{s['id']}/close"))
    remover.join()
    ok(done[0])
    sm = summary(admin, s["id"])
    assert sm["groups"][0]["subtotal_minor"] == sm["total_minor"] == 200_00


# ------------------------------------------------------------------ audit of listed capabilities


@pytest.mark.parametrize("currency", ["JPY", "UAH", "KWD"])
def test_shares_and_fees_add_up_to_the_vendor_total(app, currency):
    api = signup_login(app)
    create_org(api)
    from app.core.models import Organization

    with sessionmaker(get_engine())() as db:
        db.execute(update(Organization).where(Organization.id == api.org).values(currency=currency))
        db.commit()
    body = {"kind": "CORPORATE_CANTEEN", "currency": currency, "delivery_fee_minor": 101}
    v = ok(api.post("food/vendors", {"name": "Canteen", **body}))
    item = ok(api.post(f"food/vendors/{v['id']}/menu", {"name": "Soup", "price_minor": 1001}))
    s = session(api, [v], funding="MIXED", company_allowance_minor=333)
    people = [api, add_member(api), add_member(api)]
    shares = [{"user_id": p.user_id} for p in people]
    ok(
        api.post(
            f"food/sessions/{s['id']}/shared-items",
            {"menu_item_id": item["id"], "quantity": 1, "shares": shares},
        )
    )
    ok(order(people[1], s["id"], item))
    closed(api, s["id"])
    sm = summary(api, s["id"])
    parts = sm["participants"]
    assert len(parts) == 3
    assert sum(p["total_minor"] for p in parts) == sm["groups"][0]["total_minor"] == 2103
    assert sum(p["delivery_fee_share_minor"] for p in parts) == 101
    assert all(
        p["company_pays_minor"] + p["employee_pays_minor"] == p["total_minor"] for p in parts
    )


def test_two_deliveries_at_once_complete_the_session_and_record_it_once(admin):
    from concurrent.futures import ThreadPoolExecutor

    s, fid, groups, _ = flow(admin)
    with ThreadPoolExecutor(2) as pool:
        for r in pool.map(lambda g: admin.clone().post(f"food/groups/{g}/deliver", {}), groups):
            ok(r)
    assert status(admin, s["id"]) == "COMPLETED"
    done = request(admin, fid)
    assert done["status"] == "COMPLETED" and done["actual_amount_minor"] == 200_00


def test_food_switched_off_refuses_every_call_and_keeps_the_data(admin):
    v, item = vendor(admin)
    s = session(admin, [v], funding="EMPLOYEE")
    ok(admin.patch("modules/food", {"enabled": False}))
    r = order(admin, s["id"], item)
    assert r.status_code == 403 and code(r) == "module_disabled"
    assert admin.get("food/sessions").status_code == 403
    ok(admin.patch("modules/food", {"enabled": True}))
    ok(order(admin, s["id"], item))


def test_the_vendors_state_is_kept_apart_from_the_session_state(admin):
    v, item = vendor(admin, integration="SIMULATED")
    s = session(admin, [v], funding="EMPLOYEE")
    ok(order(admin, s["id"], item))
    (gid,) = closed(admin, s["id"])
    ok(admin.post(f"food/groups/{gid}/submit"))
    from tests.conftest import drain

    drain()
    with sessionmaker(get_engine())() as db:
        g = db.scalars(select(FulfillmentGroup)).one()
        assert (g.status, g.external_ref[:4]) == ("CONFIRMED", "SIM-")
    assert status(admin, s["id"]) == "SUBMITTED"
    assert admin.post(f"food/groups/{gid}/submit").status_code == 409
    assert admin.post(f"food/sessions/{s['id']}/cancel").status_code == 409


def test_a_partial_delivery_and_a_refund_lower_what_people_pay(admin):
    s, fid, (a, b), _ = flow(admin, funding="MIXED", allowance=60_00)
    ok(admin.post(f"food/groups/{a}/partial-deliver", {"delivered_amount_minor": 70_00}))
    ok(admin.post(f"food/groups/{b}/deliver", {}))
    ok(admin.post(f"food/groups/{b}/refund", {"refund_minor": 50_00}))
    summary = ok(admin.get(f"food/sessions/{s['id']}/summary"))
    shares = sorted(
        (p["total_minor"], p["company_pays_minor"], p["employee_pays_minor"])
        for p in summary["participants"]
    )
    assert shares == [(50_00, 50_00, 0), (70_00, 60_00, 10_00)]
    assert summary["company_total_minor"] == actual(admin, fid) == 110_00


def test_cancelling_the_event_keeps_the_money_of_an_order_at_the_vendor(admin):
    start = future(72)
    event = {
        "title": "Offsite",
        "category": "meeting",
        "starts_at": iso(start),
        "ends_at": iso(start + timedelta(hours=1)),
        "capabilities": ["rsvp", "food", "finance"],
    }
    ev = ok(admin.post("events", event))
    _, fid, (a, b), _ = flow(admin, event_id=ev["id"])
    assert ok(admin.get(f"finance/requests/{fid}"))["event_id"] == ev["id"]
    ok(admin.post(f"events/{ev['id']}/cancel", {}))
    assert ok(admin.get(f"finance/requests/{fid}"))["status"] == "APPROVED"
    for gid in (a, b):
        ok(admin.post(f"food/groups/{gid}/deliver", {}))
    assert actual(admin, fid) == 200_00


def test_company_money_is_not_asked_for_in_another_currency(admin):
    """The session keeps the currency it was opened in; Finance works in the organization's."""
    add_member(admin, roles=[{"role": "org_admin"}])  # somebody who may approve it
    category = ok(admin.post("finance/categories", {"name": "Food"}))["id"]
    v, item = vendor(admin)
    s = session(admin, [v], finance_category_id=category)
    ok(order(admin, s["id"], item))
    ok(admin.post(f"food/sessions/{s['id']}/close"))
    ok(admin.patch("organizations/current", {"currency": "EUR"}))
    r = admin.post(f"food/sessions/{s['id']}/finalize")
    assert (r.status_code, r.json()["error"]["code"]) == (409, "currency_mismatch")
    assert ok(admin.get("finance/requests"))["items"] == []
    ok(admin.patch("organizations/current", {"currency": "UAH"}))
    assert ok(admin.post(f"food/sessions/{s['id']}/finalize"))["status"] == "PENDING_APPROVAL"


def test_refunds_add_up_to_what_was_delivered_at_most(admin):
    _, fid, (a, b), _ = flow(admin)
    for gid in (a, b):
        ok(admin.post(f"food/groups/{gid}/deliver", {}))
    ok(admin.post(f"food/groups/{a}/refund", {"refund_minor": 60_00}))
    r = admin.post(f"food/groups/{a}/refund", {"refund_minor": 40_01})
    assert (r.status_code, code(r)) == (422, "refund_exceeds_total")
    ok(admin.post(f"food/groups/{a}/refund", {"refund_minor": 40_00}))
    assert actual(admin, fid) == 100_00


def test_a_vendor_refund_never_takes_the_recorded_spend_below_zero(admin):
    """Finance may have recorded part of the money coming back already."""
    _, fid, (a, b), _ = flow(admin)
    for gid in (a, b):
        ok(admin.post(f"food/groups/{gid}/deliver", {}))
    finance = add_member(admin, roles=[{"role": "org_admin"}])
    correction = {"kind": "REFUND", "amount_minor": 150_00, "currency": "UAH", "reason": "Bank"}
    ok(finance.post(f"finance/requests/{fid}/adjustments", correction))
    ok(admin.post(f"food/groups/{a}/refund", {"refund_minor": 100_00}))
    assert actual(admin, fid) == 0


def test_a_linked_expense_in_another_currency_is_left_to_people(admin):
    _, fid, _, _ = flow(admin)
    with sessionmaker(get_engine())() as db:
        recorded = facade.record_linked_expense(
            db,
            uuid.UUID(admin.org),
            uuid.UUID(fid),
            amount_minor=1_00,
            currency="EUR",
            incurred_on=datetime.now(UTC).date(),
            note="",
            external_ref=None,
            actor_user_id=uuid.UUID(admin.user_id),
        )
    assert recorded is None


@pytest.mark.parametrize(
    "threshold,minimum,reasons",
    [
        (50, 100_00, []),
        (51, 100_00, ["BELOW_THRESHOLD"]),
        (50, 100_01, ["MIN_ORDER_NOT_MET"]),
    ],
)
def test_a_vendor_that_just_meets_the_conditions_is_eligible(admin, threshold, minimum, reasons):
    first, item = vendor(admin, "A", min_order_minor=minimum)
    second, other = vendor(admin, "B")
    s = session(admin, [first, second], threshold_percent=threshold, funding="EMPLOYEE")
    ok(order(admin, s["id"], item))
    ok(order(add_member(admin), s["id"], other))
    ok(admin.post(f"food/sessions/{s['id']}/close"))
    groups = {g["vendor_name"]: g for g in summary(admin, s["id"])["groups"]}
    assert groups["A"]["ineligible_reasons"] == reasons
    assert groups["A"]["status"] == ("INELIGIBLE" if reasons else "PENDING")


def test_the_delivery_fee_is_fixed_at_closing_and_the_last_to_become_free(admin):
    v, item = vendor(admin, delivery_fee_minor=10_00)
    s = session(admin, [v], funding="EMPLOYEE")
    ok(order(admin, s["id"], item))
    (gid,) = closed(admin, s["id"])
    ok(admin.patch(f"food/vendors/{v['id']}", {"delivery_fee_minor": 99_00}))

    def paid():
        (person,) = summary(admin, s["id"])["participants"]
        return person["items_minor"], person["delivery_fee_share_minor"]

    assert paid() == (100_00, 10_00)
    ok(admin.post(f"food/groups/{gid}/submit"))
    ok(admin.post(f"food/groups/{gid}/confirm", {}))
    body = {"delivered_amount_minor": 50_00}
    ok(admin.post(f"food/groups/{gid}/partial-deliver", body))
    assert paid() == (40_00, 10_00)


@pytest.mark.parametrize("delta", [25_00, 101, -40_00, -200_00])
def test_exported_vendor_csv_reconciles_after_substitution(admin, delta):
    v, item = vendor(admin, delivery_fee_minor=15_00)
    salad = ok(admin.post(f"food/vendors/{v['id']}/menu", {"name": "Salad", "price_minor": 50_00}))
    s = session(admin, [v], funding="EMPLOYEE")
    ok(
        admin.put(
            f"food/sessions/{s['id']}/my-order",
            {
                "lines": [
                    {"menu_item_id": item["id"], "quantity": 2, "dietary_note": "hot"},
                    {"menu_item_id": salad["id"], "quantity": 1},
                ]
            },
        )
    )
    (gid,) = closed(admin, s["id"])
    ok(admin.post(f"food/groups/{gid}/submit"))
    ok(substitute(admin, gid, item, delta))

    sm = summary(admin, s["id"])
    grp = sm["groups"][0]
    assert sum(ln["total_minor"] for ln in grp["lines"]) == grp["subtotal_minor"]
    assert all(ln["quantity"] * ln["unit_price_minor"] == ln["total_minor"] for ln in grp["lines"])
    assert any(ln["name"] == "Other" for ln in grp["lines"])

    text = admin.get(f"food/groups/{gid}/export.csv").text
    rows = list(csv.reader(io.StringIO(text)))
    item_rows = rows[5:-3]
    subtotal_row = rows[-3]
    total_row = rows[-1]
    assert sum(int(r[3]) for r in item_rows) == int(subtotal_row[3]) == grp["subtotal_minor"]
    assert all(int(r[1]) * int(r[2]) == int(r[3]) for r in item_rows)
    assert int(subtotal_row[3]) + 15_00 == int(total_row[3])
