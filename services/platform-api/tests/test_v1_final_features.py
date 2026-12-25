"""Comprehensive verification of OfficeFlow 1.0 final platform features:
Core/SDK/Org/RLS/Audit, Events QR+ICS, Booking approvals/quotas/priorities,
Food canteens/dietary/offboarding handover, and Finance cost centers/projects/
invoices/reconciliation/FX/tax snapshots/pending budgets.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.core import db as core_db
from app.core import modules
from app.core.clock import local_today
from app.core.models import AuditEvent
from app.core.modules import ModuleSpec
from tests.conftest import add_member, create_department, create_org, signup_login


def test_core_manifest_org_units_traceparent_audit_immutability_and_rls(app, admin):
    dept_id = create_department(admin, "Engineering")
    emp = add_member(admin, roles=[{"role": "employee"}], department_id=dept_id, name="V1 Employee")

    # 1. W3C traceparent echo
    tp = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    r = admin.get("modules/manifest", headers={"traceparent": tp})
    assert r.status_code == 200
    assert r.headers.get("traceparent") == tp
    manifest = r.json()
    assert manifest["core_api_version"] == "1.1.0"
    assert set(manifest["enabled_modules"]) >= {"events", "booking", "food", "finance"}
    assert all("health" in m and "frontend_routes" in m for m in manifest["modules"])

    # 2. Flexible OrgUnits: branches, offices, floors, teams
    branch = admin.post(
        "organizations/current/org-units",
        {"unit_type": "BRANCH", "name": "Ukraine HQ", "code": "UA-HQ"},
    )
    assert branch.status_code == 201
    office = admin.post(
        "organizations/current/org-units",
        {
            "unit_type": "OFFICE",
            "name": "Kyiv Central",
            "parent_id": branch.json()["id"],
            "location": "Khreshchatyk 1",
        },
    )
    assert office.status_code == 201
    team = admin.post(
        "organizations/current/org-units",
        {"unit_type": "TEAM", "name": "Platform Guild"},
    )
    assert team.status_code == 201

    # Employee can belong to both an Office and a Team (non-rigid hierarchy)
    for uid_unit in (office.json()["id"], team.json()["id"]):
        m = admin.post(
            f"organizations/current/org-units/{uid_unit}/members",
            {"user_id": emp.user_id, "role_in_unit": "LEAD"},
        )
        assert m.status_code == 201
    members = emp.get(f"organizations/current/org-units/{team.json()['id']}/members")
    assert members.status_code == 200
    assert len(members.json()) == 1 and members.json()[0]["role_in_unit"] == "LEAD"

    # 3. Append-only audit trigger rejects UPDATE and DELETE
    with core_db.session_factory()() as db:
        ev = db.query(AuditEvent).first()
        assert ev is not None
        with pytest.raises(Exception, match="append-only"):
            db.execute(
                text("UPDATE audit.audit_events SET action = 'tampered' WHERE id = :id"),
                {"id": ev.id},
            )
        db.rollback()
        with pytest.raises(Exception, match="append-only"):
            db.execute(text("DELETE FROM audit.audit_events WHERE id = :id"), {"id": ev.id})
        db.rollback()

    # 4. PostgreSQL Row-Level Security: the role API requests run under
    other_admin = signup_login(app, name="Other Admin")
    create_org(other_admin)
    create_department(other_admin, "Secret Dept")
    with core_db.get_engine().begin() as conn:
        conn.execute(text("SET LOCAL ROLE officeflow_tenant"))
        conn.execute(
            text("SELECT set_config('app.current_org_id', :oid, true)"),
            {"oid": admin.org},
        )
        visible = conn.execute(text("SELECT name FROM core.departments")).scalars().all()
        assert "Engineering" in visible
        assert "Secret Dept" not in visible


def test_events_qr_checkin_and_ics_export(admin):
    emp = add_member(admin, roles=[{"role": "employee"}], name="QR Employee")
    now = datetime.now(UTC)
    ev = admin.post(
        "events",
        {
            "title": "All Hands Q4",
            "category": "townhall",
            "visibility": "ORGANIZATION",
            "location_mode": "ONSITE",
            "location_text": "Main Hall",
            "starts_at": (now + timedelta(minutes=10)).isoformat(),
            "ends_at": (now + timedelta(hours=2)).isoformat(),
            "timezone": "Europe/Kyiv",
            "capabilities": ["rsvp"],
            "requires_approval": False,
        },
    ).json()
    assert admin.post(f"events/{ev['id']}/publish").status_code == 200

    # Export ICS
    ics = emp.get(f"events/{ev['id']}/export.ics")
    assert ics.status_code == 200
    assert "BEGIN:VCALENDAR" in ics.text and "All Hands Q4" in ics.text

    # Issue QR code (only organizer)
    assert emp.post(f"events/{ev['id']}/check-in-code").status_code == 403
    issued = admin.post(f"events/{ev['id']}/check-in-code", {"ttl_minutes": 60})
    assert issued.status_code == 201
    token = issued.json()["token"]
    assert ev["id"] in issued.json()["check_in_url"]

    # Bad token rejected
    assert emp.post(f"events/{ev['id']}/check-in/qr", {"token": "x" * 32}).status_code == 422

    # Valid QR check-in records QR_CODE method
    ok = emp.post(f"events/{ev['id']}/check-in/qr", {"token": token})
    assert ok.status_code == 200
    assert ok.json()["method"] == "QR_CODE"
    assert ok.json()["already_checked_in"] is False

    # Duplicate QR check-in is idempotent and flagged
    dup = emp.post(f"events/{ev['id']}/check-in/qr", {"token": token})
    assert dup.status_code == 200
    assert dup.json()["already_checked_in"] is True

    # Rotating QR revokes the previous token
    assert admin.post(f"events/{ev['id']}/check-in-code").status_code == 201
    assert admin.post(f"events/{ev['id']}/check-in/qr", {"token": token}).status_code == 422


def test_booking_approvals_priorities_and_department_quotas(admin):
    dept_id = create_department(admin, "Sales")
    emp = add_member(admin, roles=[{"role": "employee"}], department_id=dept_id, name="Booker")
    res = admin.post(
        "resources",
        {
            "resource_type": "ROOM",
            "name": "Boardroom VIP",
            "capacity": 12,
            "requires_approval": True,
            "min_priority": 5,
        },
    )
    assert res.status_code == 201
    rid = res.json()["id"]

    # Anchor on Tuesday 10:00 UTC so b1 and b2 always share one calendar week in any timezone.
    base = datetime.now(UTC).replace(hour=10, minute=0, second=0, microsecond=0) + timedelta(days=2)
    start = base + timedelta(days=(1 - base.weekday()) % 7)
    end = start + timedelta(hours=2)

    # Priority below min_priority refused for employee
    low_p = emp.post(
        "bookings",
        {
            "resource_id": rid,
            "starts_at": start.isoformat(),
            "ends_at": end.isoformat(),
            "purpose": "Quick chat",
            "priority": 1,
        },
    )
    assert low_p.status_code == 403

    # Department quota: 2 hours/week max for ROOM
    q = admin.put(
        "booking/quotas",
        {
            "department_id": dept_id,
            "resource_type": "ROOM",
            "max_hours_per_week": 2,
            "max_active_bookings": 2,
        },
    )
    assert q.status_code == 200

    # Valid priority booking goes to PENDING_APPROVAL
    b1 = emp.post(
        "bookings",
        {
            "resource_id": rid,
            "starts_at": start.isoformat(),
            "ends_at": end.isoformat(),
            "purpose": "Board meeting",
            "priority": 10,
        },
    )
    assert b1.status_code == 201
    assert b1.json()["status"] == "PENDING_APPROVAL"

    # Second booking in same week exceeds 2h department quota
    b2 = emp.post(
        "bookings",
        {
            "resource_id": rid,
            "starts_at": (end + timedelta(hours=1)).isoformat(),
            "ends_at": (end + timedelta(hours=2)).isoformat(),
            "purpose": "Overflow",
            "priority": 10,
        },
    )
    assert b2.status_code == 409
    assert b2.json()["error"]["code"] == "department_quota_exceeded"

    # Manager approves pending booking
    approved = admin.post(f"bookings/{b1.json()['id']}/approve", {"comment": "Approved for board"})
    assert approved.status_code == 200
    assert approved.json()["status"] == "CONFIRMED"
    assert approved.json()["approval_comment"] == "Approved for board"


def test_food_canteen_dietary_notes_and_offboarding_handover(admin):
    emp = add_member(admin, roles=[{"role": "office_manager"}], name="Food Coord")
    vendor = admin.post(
        "food/vendors",
        {
            "name": "HQ Canteen",
            "kind": "CORPORATE_CANTEEN",
            "currency": "UAH",
            "min_order_minor": 0,
            "delivery_fee_minor": 0,
        },
    )
    assert vendor.status_code == 201
    item = admin.post(
        f"food/vendors/{vendor.json()['id']}/menu",
        {"name": "Borscht", "price_minor": 12000, "allergens": ["celery"]},
    ).json()

    sess = emp.post(
        "food/sessions",
        {
            "title": "Friday Canteen",
            "vendor_ids": [vendor.json()["id"]],
            "vendor_policy": "SINGLE",
            "funding": "EMPLOYEE",
            "deadline_at": (datetime.now(UTC) + timedelta(hours=3)).isoformat(),
            "timezone": "Europe/Kyiv",
        },
    )
    assert sess.status_code == 201
    assert sess.json()["timezone"] == "Europe/Kyiv"

    order = admin.put(
        f"food/sessions/{sess.json()['id']}/my-order",
        {
            "lines": [
                {
                    "menu_item_id": item["id"],
                    "quantity": 1,
                    "note": "No sour cream",
                    "dietary_note": "Lactose-free",
                }
            ]
        },
    )
    assert order.status_code == 200
    assert order.json()["lines"][0]["dietary_note"] == "Lactose-free"

    # Offboarding emp hands over food session ownership to admin
    members = admin.get("organizations/current/members").json()["items"]
    emp_m = next(m for m in members if m["user_id"] == emp.user_id)
    off = admin.patch(
        f"organizations/current/members/{emp_m['membership_id']}",
        {"status": "DEACTIVATED"},
    )
    assert off.status_code == 200
    after = admin.get(f"food/sessions/{sess.json()['id']}").json()
    assert after["organizer_user_id"] == admin.user_id


def test_finance_cost_centers_projects_invoices_reconciliation_fx_and_tax_snapshot(admin):
    dept_id = create_department(admin, "R&D")
    emp = add_member(admin, roles=[{"role": "employee"}], department_id=dept_id, name="Fin Emp")
    cat = admin.post("finance/categories", {"name": "Hardware"}).json()

    # 1. Cost center & project
    cc = admin.post(
        "finance/cost-centers",
        {"code": "CC-ENG", "name": "Engineering CC", "department_id": dept_id},
    )
    assert cc.status_code == 201
    proj = admin.post(
        "finance/projects",
        {
            "code": "PRJ-V1",
            "name": "OfficeFlow 1.0",
            "cost_center_id": cc.json()["id"],
            "budget_minor": 500000,
            "currency": "USD",
        },
    )
    assert proj.status_code == 201

    this_year = local_today("Europe/Kyiv").year
    b = admin.post(
        "finance/budgets",
        {
            "name": "Q4 Project Budget",
            "cost_center_id": cc.json()["id"],
            "project_id": proj.json()["id"],
            "currency": "USD",
            "period_start": f"{this_year}-01-01",
            "period_end": f"{this_year + 1}-01-01",
            "limit_minor": 500000,
        },
    )
    assert b.status_code == 201

    # 2. Tax snapshot + pending budget
    rule = admin.post(
        "finance/tax-rules",
        {
            "country_code": "UA",
            "regime": "VAT_STANDARD_DRAFT",
            "name": "Draft VAT",
            "effective_from": "2026-01-01",
            "rate_percent": "20.0000",
            "fixed_fee_minor": 0,
            "currency": "USD",
            "is_verified_legal": False,
        },
    )
    assert rule.status_code == 201

    req = emp.post(
        "finance/requests",
        {
            "title": "Dev Monitors",
            "kind": "REIMBURSEMENT",
            "category_id": cat["id"],
            "cost_center_id": cc.json()["id"],
            "project_id": proj.json()["id"],
            "currency": "USD",
            "estimated_amount_minor": 100000,
            "expected_on": local_today("Europe/Kyiv").isoformat(),
        },
    )
    assert req.status_code == 201
    rid = req.json()["id"]

    # Official filing refused on unverified rule
    bad_tax = emp.post(
        f"finance/requests/{rid}/apply-tax",
        {"country_code": "UA", "regime": "VAT_STANDARD_DRAFT", "official_filing": True},
    )
    assert bad_tax.status_code == 403

    # Apply unverified tax calculation -> persisted snapshot with warning flag
    taxed = emp.post(
        f"finance/requests/{rid}/apply-tax",
        {"country_code": "UA", "regime": "VAT_STANDARD_DRAFT"},
    )
    assert taxed.status_code == 200
    assert taxed.json()["tax_amount_minor"] == 20000
    assert taxed.json()["tax_is_verified_legal"] is False
    assert taxed.json()["tax_snapshot"]["unverified_warning"] is not None

    # Submit -> pending_minor appears in budget report
    assert emp.post(f"finance/requests/{rid}/submit").status_code == 200
    brep = admin.get("finance/reports/budgets").json()
    assert any(x["id"] == b.json()["id"] and x["pending_minor"] == 100000 for x in brep)

    # Approve, record expense, reconcile expense & payout
    assert admin.post(f"finance/requests/{rid}/approve").status_code == 200
    exp = emp.post(
        f"finance/requests/{rid}/expenses",
        {
            "amount_minor": 95000,
            "currency": "USD",
            "incurred_on": local_today("Europe/Kyiv").isoformat(),
            "note": "Receipt #1",
        },
    ).json()
    rec = admin.post(
        f"finance/expenses/{exp['id']}/reconcile",
        {"status": "RECONCILED", "reconciliation_ref": "BANK-2026-001"},
    )
    assert rec.status_code == 200
    assert rec.json()["reconciliation_status"] == "RECONCILED"

    # Cannot jump UNPAID -> RECONCILED on reimbursement without PAID
    assert (
        admin.post(
            f"finance/requests/{rid}/payout",
            {"payout_status": "RECONCILED", "reconciliation_ref": "PAY-1"},
        ).status_code
        == 409
    )
    paid = admin.post(f"finance/requests/{rid}/payout", {"payout_status": "PAID"})
    assert paid.status_code == 200 and paid.json()["payout_status"] == "PAID"
    reconciled = admin.post(
        f"finance/requests/{rid}/payout",
        {"payout_status": "RECONCILED", "reconciliation_ref": "PAY-1"},
    )
    assert reconciled.status_code == 200 and reconciled.json()["payout_status"] == "RECONCILED"

    payout_path = f"finance/requests/{rid}/payout"
    same = {"payout_status": "RECONCILED", "reconciliation_ref": "PAY-1"}
    assert admin.post(payout_path, same).json() == reconciled.json()
    assert admin.post(payout_path, {"payout_status": "PAID"}).status_code == 409
    assert admin.post(payout_path, {**same, "reconciliation_ref": "PAY-2"}).status_code == 409

    # 3. Invoice lifecycle: a vendor is paid for a purchase, not for the reimbursement
    purchase = emp.post(
        "finance/requests",
        {
            "title": "Dev Monitors, second batch",
            "category_id": cat["id"],
            "currency": "USD",
            "estimated_amount_minor": 100000,
            "expected_on": local_today("Europe/Kyiv").isoformat(),
        },
    ).json()["id"]
    assert emp.post(f"finance/requests/{purchase}/submit").status_code == 200
    assert admin.post(f"finance/requests/{purchase}/approve").status_code == 200
    inv = admin.post(
        "finance/invoices",
        {
            "vendor_name": "DisplayCorp",
            "invoice_number": "INV-2026-99",
            "issue_date": "2026-12-01",
            "due_date": "2026-12-31",
            "amount_minor": 95000,
            "currency": "USD",
            "request_id": purchase,
            "cost_center_id": cc.json()["id"],
            "project_id": proj.json()["id"],
        },
    )
    assert inv.status_code == 201
    iid = inv.json()["id"]
    assert (
        admin.post(f"finance/invoices/{iid}/transition", {"status": "APPROVED"}).status_code == 200
    )
    assert admin.post(f"finance/invoices/{iid}/transition", {"status": "PAID"}).status_code == 200
    inv_rec = admin.post(f"finance/invoices/{iid}/reconcile")
    assert inv_rec.status_code == 200 and inv_rec.json()["reconciled_at"] is not None

    replay = admin.post(f"finance/invoices/{iid}/reconcile")
    assert replay.status_code == 200
    assert replay.json() == inv_rec.json()

    # 4. Historical exchange rates & deterministic conversion
    fx = admin.post(
        "finance/exchange-rates",
        {
            "base_currency": "USD",
            "quote_currency": "UAH",
            "rate": "41.25000000",
            "effective_date": "2026-12-01",
            "source": "NBU_MANUAL_ENTRY",
        },
    )
    assert fx.status_code == 201
    conv = emp.post(
        "finance/exchange-rates/convert",
        {
            "amount_minor": 10000,
            "from_currency": "USD",
            "to_currency": "UAH",
            "on_date": "2026-12-15",
        },
    )
    assert conv.status_code == 200
    assert conv.json()["converted_minor"] == 412500


def test_module_to_module_semver_compatibility_rejected():
    """Registering a module with incompatible peer version constraint fails clearly."""
    bad_spec = ModuleSpec(
        id="bad_peer_ver",
        version="1.0.0",
        description="Needs events >= 2.0.0",
        router_factory=lambda: __import__("fastapi").APIRouter(),
        compatibility=modules.Compatibility(depends_on={"events": ">=2.0.0"}),
    )
    with pytest.raises(ValueError, match="requires 'events' '>=2.0.0'"):
        modules.register(bad_spec)


def test_finance_reference_updates_persist_and_are_audited(admin):
    dept = create_department(admin, "Operations")
    first = admin.post("finance/cost-centers", {"code": "FIRST", "name": "First"})
    second = admin.post("finance/cost-centers", {"code": "SECOND", "name": "Second"})
    assert first.status_code == second.status_code == 201
    first_id, second_id = first.json()["id"], second.json()["id"]
    project = admin.post(
        "finance/projects", {"code": "PRJ", "name": "Project", "cost_center_id": first_id}
    )
    assert project.status_code == 201
    project_id = project.json()["id"]
    updated = admin.patch(f"finance/cost-centers/{first_id}", {"department_id": dept})
    assert updated.status_code == 200, updated.text
    assert updated.json()["department_id"] == dept
    moved = admin.patch(f"finance/projects/{project_id}", {"cost_center_id": second_id})
    assert moved.status_code == 200, moved.text
    assert moved.json()["cost_center_id"] == second_id
    with core_db.session_factory()() as db:
        for action, entity_id, field, value in (
            ("finance.cost_center_updated", first_id, "department_id", dept),
            ("finance.project_updated", project_id, "cost_center_id", second_id),
        ):
            event = db.query(AuditEvent).filter_by(action=action, entity_id=entity_id).one()
            assert event.data[field] == value


def test_org_unit_reparenting_persists_parent_and_audit(admin):
    path = "organizations/current/org-units"
    first = admin.post(path, {"unit_type": "OFFICE", "name": "First office"})
    second = admin.post(path, {"unit_type": "OFFICE", "name": "Second office"})
    assert first.status_code == second.status_code == 201
    first_id, second_id = first.json()["id"], second.json()["id"]
    floor = admin.post(path, {"unit_type": "FLOOR", "name": "First floor", "parent_id": first_id})
    assert floor.status_code == 201, floor.text
    floor_id = floor.json()["id"]
    moved = admin.patch(f"{path}/{floor_id}", {"parent_id": second_id})
    assert moved.status_code == 200, moved.text
    assert moved.json()["parent_id"] == second_id
    listed = admin.get(path)
    assert listed.status_code == 200, listed.text
    assert next(unit for unit in listed.json() if unit["id"] == floor_id)["parent_id"] == second_id
    with core_db.session_factory()() as db:
        event = db.query(AuditEvent).filter_by(action="org_unit.updated", entity_id=floor_id).one()
        assert event.data == {"parent_id": second_id}


@pytest.mark.parametrize(
    ("base", "quote", "rate", "amount_minor", "expected_minor"),
    [
        ("USD", "JPY", "150.5", 100, 151),
        ("JPY", "USD", "0.0067", 100, 67),
        ("KWD", "USD", "3.25", 1005, 327),
        ("USD", "KWD", "0.3075", 100, 308),
    ],
)
def test_finance_historical_fx_respects_currency_exponents(
    admin, base, quote, rate, amount_minor, expected_minor
):
    for effective_date, value in (("2026-01-01", rate), ("2026-02-01", "1")):
        fx = admin.post(
            "finance/exchange-rates",
            {
                "base_currency": base,
                "quote_currency": quote,
                "rate": value,
                "effective_date": effective_date,
            },
        )
        assert fx.status_code == 201, fx.text
    converted = admin.post(
        "finance/exchange-rates/convert",
        {
            "amount_minor": amount_minor,
            "from_currency": base,
            "to_currency": quote,
            "on_date": "2026-01-15",
        },
    )
    assert converted.status_code == 200, converted.text
    assert converted.json()["converted_minor"] == expected_minor
    assert converted.json()["rate_effective_date"] == "2026-01-01"
