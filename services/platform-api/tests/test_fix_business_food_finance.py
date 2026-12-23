"""Regressions for the Food/Finance defects of the final business audit
(NB-02, 03, 05, 06, 09, 11, 17, 18, 20) and migration 0014."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import psycopg
from alembic import command
from alembic.config import Config

from tests.conftest import add_member, drain, future, iso


def ok(r, *codes):
    assert r.status_code in (codes or (200, 201, 204)), (r.status_code, r.text)
    return r.json() if r.content else None


def code(r):
    return r.json()["error"]["code"]


def vendor(admin, name="A", **kw):
    v = ok(
        admin.post("food/vendors", {"name": name, "kind": "RESTAURANT", "currency": "UAH", **kw})
    )
    item = ok(
        admin.post(f"food/vendors/{v['id']}/menu", {"name": f"Dish {name}", "price_minor": 100_00})
    )
    return v, item


def session(admin, vendors, **kw):
    body = {
        "title": "Lunch",
        "vendor_ids": [v["id"] for v in vendors],
        "vendor_policy": "MULTIPLE",
        "funding": "COMPANY",
        "deadline_at": iso(datetime.now(UTC) + timedelta(hours=3)),
        **kw,
    }
    return ok(admin.post("food/sessions", body))


def order(api, sid, item, quantity=1):
    return api.put(
        f"food/sessions/{sid}/my-order",
        {"lines": [{"menu_item_id": item["id"], "quantity": quantity}]},
    )


def flow(admin, funding="COMPANY", allowance=None, **session_kw):
    """Two vendors, one 100.00 order each, finance-approved and confirmed."""
    boss = add_member(admin, roles=[{"role": "org_admin"}])
    cat = ok(admin.post("finance/categories", {"name": "Food"}))
    (v1, i1), (v2, i2) = vendor(admin, "A"), vendor(admin, "B")
    extra = {"company_allowance_minor": allowance} if allowance else {}
    s = session(
        admin, [v1, v2], funding=funding, finance_category_id=cat["id"], **extra, **session_kw
    )
    ok(order(add_member(admin), s["id"], i1))
    ok(order(add_member(admin), s["id"], i2))
    ok(admin.post(f"food/sessions/{s['id']}/close"))
    ok(admin.post(f"food/sessions/{s['id']}/finalize"))
    fid = ok(admin.get(f"food/sessions/{s['id']}"))["finance_request_id"]
    ok(boss.post(f"finance/requests/{fid}/approve", {}))
    summary = ok(admin.get(f"food/sessions/{s['id']}/summary"))
    groups = {g["vendor_id"]: g["id"] for g in summary["groups"]}
    for gid in groups.values():
        ok(admin.post(f"food/groups/{gid}/submit"))
        ok(admin.post(f"food/groups/{gid}/confirm", {}))
    return s, fid, [groups[v1["id"]], groups[v2["id"]]], i1


def actual(admin, fid):
    return ok(admin.get(f"finance/requests/{fid}"))["actual_amount_minor"]


def test_refunding_a_failed_group_keeps_other_vendors_spend(admin):
    _, fid, (a, b), _ = flow(admin)
    ok(admin.post(f"food/groups/{a}/deliver", {}))
    ok(admin.post(f"food/groups/{b}/fail", {}))
    assert actual(admin, fid) == 100_00
    ok(admin.post(f"food/groups/{b}/refund", {"refund_minor": 100_00}))
    assert actual(admin, fid) == 100_00


def test_mixed_refund_after_completion_reduces_only_the_company_share(admin):
    _, fid, (a, b), _ = flow(admin, funding="MIXED", allowance=60_00)
    for gid in (a, b):
        ok(admin.post(f"food/groups/{gid}/deliver", {}))
    assert actual(admin, fid) == 120_00
    ok(admin.post(f"food/groups/{a}/refund", {"refund_minor": 40_00}))
    assert actual(admin, fid) == 120_00  # 160.00 still paid, allowances cover 120.00
    ok(admin.post(f"food/groups/{a}/refund", {"refund_minor": 60_00}))
    # Only the second person's order is left. Their allowance is 60.00, so they pay 40.00
    # themselves; the first person's unused allowance does not cover it.
    assert actual(admin, fid) == 60_00


def test_company_refund_after_completion_is_deducted(admin):
    _, fid, (a, b), _ = flow(admin)
    for gid in (a, b):
        ok(admin.post(f"food/groups/{gid}/deliver", {}))
    ok(admin.post(f"food/groups/{a}/refund", {"refund_minor": 30_00}))
    assert actual(admin, fid) == 170_00


def test_dearer_substitute_cannot_pass_the_approved_amount(admin):
    _, fid, (a, _), item = flow(admin)
    body = {
        "original_menu_item_id": item["id"],
        "substitute_name": "Lobster",
        "price_delta_minor": 5000_00,
    }
    r = admin.post(f"food/groups/{a}/substitute", body)
    assert r.status_code == 409 and code(r) == "overspend", r.text
    ok(admin.post(f"food/groups/{a}/substitute", {**body, "price_delta_minor": -10_00}))


def test_adjustments_are_idempotent_and_not_self_recorded(admin):
    _, fid, (a, b), _ = flow(admin)
    for gid in (a, b):
        ok(admin.post(f"food/groups/{gid}/deliver", {}))
    body = {"kind": "REFUND", "amount_minor": 10_00, "currency": "UAH", "reason": "credit"}
    url = f"finance/requests/{fid}/adjustments"
    requester = admin.post(url, body)
    assert requester.status_code == 403, requester.text
    finance = add_member(admin, roles=[{"role": "org_admin"}])
    first = finance.post(url, body, headers={"Idempotency-Key": "k1"})
    again = finance.post(url, body, headers={"Idempotency-Key": "k1"})
    assert first.status_code == again.status_code == 201
    assert first.json()["id"] == again.json()["id"]
    assert actual(admin, fid) == 190_00
    ref = {**body, "external_ref": "CN-1"}
    ok(finance.post(url, ref))
    r = finance.post(url, ref)
    assert r.status_code == 409 and code(r) == "duplicate_adjustment", r.text


def test_concurrent_orders_cannot_pass_the_monthly_subsidy_limit(admin):
    v, item = vendor(admin)
    member = add_member(admin)
    for attempt in range(6):
        limit = attempt * 200_00 + 150_00  # room for exactly one more 100.00 order
        ok(
            admin.patch(
                "modules/food",
                {"enabled": True, "settings": {"monthly_subsidy_limit_minor": limit}},
            )
        )
        a, b = session(admin, [v]), session(admin, [v])
        with ThreadPoolExecutor(2) as pool:
            codes = sorted(
                r.status_code
                for r in pool.map(lambda s: order(member.clone(), s["id"], item), (a, b))
            )
        assert codes == [200, 409], codes
        # Bring the month's spend to a round 200.00 per attempt.
        ok(
            admin.patch(
                "modules/food",
                {"enabled": True, "settings": {"monthly_subsidy_limit_minor": 10_000_00}},
            )
        )
        ok(order(member, session(admin, [v])["id"], item))


def test_offboarding_keeps_a_shared_item_for_the_other_sharer(admin):
    v, item = vendor(admin)
    s = session(admin, [v], funding="EMPLOYEE")
    stays, leaves = add_member(admin), add_member(admin)
    shares = [{"user_id": leaves.user_id}, {"user_id": stays.user_id}]
    ok(
        leaves.post(
            f"food/sessions/{s['id']}/shared-items",
            {"menu_item_id": item["id"], "quantity": 1, "shares": shares},
        )
    )
    members = ok(admin.get("organizations/current/members"))
    members = members["items"] if isinstance(members, dict) else members
    m = next(x for x in members if x["user_id"] == leaves.user_id)
    mid = m.get("membership_id", m.get("id"))
    ok(admin.patch(f"organizations/current/members/{mid}", {"status": "DEACTIVATED"}))
    mine = ok(stays.get(f"food/sessions/{s['id']}/my-order"))
    assert mine["items_minor"] == 100_00, mine


def test_event_cancellation_flags_an_order_already_with_the_vendor(admin):
    start = future(72)
    ev = ok(
        admin.post(
            "events",
            {
                "title": "Offsite",
                "category": "meeting",
                "starts_at": iso(start),
                "ends_at": iso(start + timedelta(hours=1)),
                "capabilities": ["rsvp", "food"],
            },
        )
    )
    v, item = vendor(admin)
    s = session(admin, [v], funding="EMPLOYEE", event_id=ev["id"])
    ok(order(admin, s["id"], item))
    ok(admin.post(f"food/sessions/{s['id']}/close"))
    ok(admin.post(f"food/sessions/{s['id']}/finalize"))
    gid = ok(admin.get(f"food/sessions/{s['id']}/summary"))["groups"][0]["id"]
    ok(admin.post(f"food/groups/{gid}/submit"))
    ok(admin.post(f"events/{ev['id']}/cancel", {}))
    drain()
    got = ok(admin.get("notifications"))["items"]
    assert any(n["title"].startswith("Cancel the food order") for n in got), got


def test_vendor_csv_neutralises_formulas_in_every_text_cell(admin):
    v, item = vendor(admin, "=Vendor")
    s = session(admin, [v], funding="EMPLOYEE", title="+Title")
    ok(order(admin, s["id"], item))
    ok(admin.post(f"food/sessions/{s['id']}/close"))
    gid = ok(admin.get(f"food/sessions/{s['id']}/summary"))["groups"][0]["id"]
    text = admin.get(f"food/groups/{gid}/export.csv").text
    assert "vendor,'=Vendor" in text and "session,'+Title" in text, text


def test_migration_0014_tolerates_duplicate_references_and_downgrades(monkeypatch):
    from tests.test_scenarios_e2e import ADMIN_URL, ALEMBIC_INI, MIGRATIONS_DIR

    name = f"officeflow_m14_{uuid.uuid4().hex[:8]}"
    url = f"{ADMIN_URL.rsplit('/', 1)[0]}/{name}"
    sa_url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        cfg = Config(ALEMBIC_INI)
        cfg.set_main_option("script_location", MIGRATIONS_DIR)
        cfg.attributes["database_url"] = sa_url
        monkeypatch.setenv("OFFICEFLOW_DATABASE_URL", sa_url)
        command.upgrade(cfg, "0013")
        with psycopg.connect(url) as conn:
            conn.execute("SET session_replication_role = replica")  # skip FK setup
            for _ in range(2):
                conn.execute(
                    "INSERT INTO finance.expense_adjustments (id, organization_id, request_id, "
                    "kind, amount_minor, currency, reason, external_ref, recorded_by_user_id) "
                    "VALUES (gen_random_uuid(), %s, gen_random_uuid(), 'REFUND', -1, 'UAH', "
                    "'r', 'CN-1', gen_random_uuid())",
                    (uuid.UUID(int=1),),
                )
        command.upgrade(cfg, "0014")
        with psycopg.connect(url) as conn:
            refs = [
                r[0] for r in conn.execute("SELECT external_ref FROM finance.expense_adjustments")
            ]
        assert len(refs) == 2 and len(set(refs)) == 2 and "CN-1" in refs, refs
        command.downgrade(cfg, "0013")
        command.upgrade(cfg, "0014")
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def test_disable_optional_peer_degrades_cleanly(admin):
    """C-004: with Finance off, Food keeps working and creates no finance record."""
    cat = ok(admin.post("finance/categories", {"name": "Food"}))
    v, item = vendor(admin)
    s = session(admin, [v], finance_category_id=cat["id"])
    ok(admin.patch("modules/finance", {"enabled": False}))
    ok(order(admin, s["id"], item))
    ok(admin.post(f"food/sessions/{s['id']}/close"))
    done = ok(admin.post(f"food/sessions/{s['id']}/finalize"))
    assert done["status"] == "READY_FOR_SUBMISSION" and done["finance_request_id"] is None


def test_food_session_follows_an_event_reschedule(admin):
    start = datetime.now(UTC) + timedelta(days=3)
    ev = ok(
        admin.post(
            "events",
            {
                "title": "Offsite",
                "category": "meeting",
                "capabilities": ["food"],
                "starts_at": iso(start),
                "ends_at": iso(start + timedelta(hours=2)),
            },
        )
    )
    v, _ = vendor(admin, "R")
    s = session(admin, [v], event_id=ev["id"], delivery_at=iso(start))
    ok(admin.post(f"events/{ev['id']}/publish"))
    version = ok(admin.get(f"events/{ev['id']}"))["version"]
    shift = timedelta(days=1)
    ok(
        admin.post(
            f"events/{ev['id']}/reschedule",
            {"starts_at": iso(start + shift), "ends_at": iso(start + shift + timedelta(hours=2))},
            headers={"If-Match": str(version)},
        )
    )
    moved = ok(admin.get(f"food/sessions/{s['id']}"))
    for field in ("delivery_at", "deadline_at"):
        was, is_now = (datetime.fromisoformat(x[field]) for x in (s, moved))
        assert is_now - was == shift
