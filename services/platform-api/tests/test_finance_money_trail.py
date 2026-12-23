"""An amount must mean the same in every place it is shown: request, invoice, payout,
budget, tax snapshot and accounting export."""

import csv
import io
from datetime import UTC, date, datetime, timedelta

import pytest

from app.core.db import get_engine
from tests.conftest import add_member, create_department

TODAY = date.today()
DAY = (TODAY + timedelta(days=10)).isoformat()


def ok(r, *codes):
    assert r.status_code in (codes or (200, 201, 204)), (r.status_code, r.text)
    return r.json() if r.content else None


def refused(r, code, status=409):
    assert (r.status_code, r.json()["error"]["code"]) == (status, code), r.text
    return r.json()["error"]


@pytest.fixture
def org(admin):
    dept = create_department(admin, "Office")
    emp = add_member(admin, department_id=dept, name="Requester")
    cat = ok(admin.post("finance/categories", {"name": "Supplies"}))["id"]
    return admin, emp, cat, dept


def approved(admin, emp, cat, amount=100_00, approve=None, **extra):
    r = draft(emp, cat, amount, **extra)
    ok(emp.post(f"finance/requests/{r['id']}/submit"))
    body = {"approved_amount_minor": approve} if approve else None
    return ok(admin.post(f"finance/requests/{r['id']}/approve", body))


def draft(emp, cat, amount=100_00, **extra):
    body = {
        "title": "Chairs",
        "category_id": cat,
        "estimated_amount_minor": amount,
        "expected_on": DAY,
        **extra,
    }
    return ok(emp.post("finance/requests", body))


def spend(api, rid, amount):
    body = {"amount_minor": amount, "currency": "UAH", "incurred_on": TODAY.isoformat()}
    return api.post(f"finance/requests/{rid}/expenses", body)


def invoice(api, amount, number="1", **extra):
    return api.post(
        "finance/invoices",
        {
            "vendor_name": "Vendor",
            "invoice_number": number,
            "issue_date": TODAY.isoformat(),
            "amount_minor": amount,
            "currency": "UAH",
            **extra,
        },
    )


def move(api, inv, status):
    return api.post(f"finance/invoices/{inv['id']}/transition", {"status": status})


# ------------------------------------------------------------------ budgets


def test_a_project_budget_limits_only_its_own_project(org):
    admin, emp, cat, _ = org
    ours, other = (
        ok(admin.post("finance/projects", {"code": c, "name": c, "currency": "UAH"}))["id"]
        for c in ("A", "B")
    )
    ok(
        admin.post(
            "finance/budgets",
            {
                "name": "Project A",
                "project_id": ours,
                "currency": "UAH",
                "period_start": TODAY.isoformat(),
                "period_end": (TODAY + timedelta(days=60)).isoformat(),
                "limit_minor": 50_00,
            },
        )
    )
    approved(admin, emp, cat, 100_00)
    approved(admin, emp, cat, 100_00, project_id=other)
    r = draft(emp, cat, 100_00, project_id=ours)
    ok(emp.post(f"finance/requests/{r['id']}/submit"))
    refused(admin.post(f"finance/requests/{r['id']}/approve"), "budget_exceeded")


def test_each_cost_center_and_project_has_a_budget_of_its_own(org):
    admin = org[0]
    period = {
        "period_start": TODAY.isoformat(),
        "period_end": (TODAY + timedelta(days=60)).isoformat(),
    }
    base = {"name": "B", "currency": "UAH", "limit_minor": 100_00, **period}
    ok(admin.post("finance/budgets", base))
    for path, field in (("cost-centers", "cost_center_id"), ("projects", "project_id")):
        for code in ("A", "B"):
            row = ok(admin.post(f"finance/{path}", {"code": code, "name": code}))
            budget = {**base, field: row["id"]}
            ok(admin.post("finance/budgets", budget))
            refused(admin.post("finance/budgets", budget), "budget_exists")


def test_the_limits_are_exact_to_one_minor_unit(org):
    admin, emp, cat, _ = org
    budget = {"name": "B", "currency": "UAH", "limit_minor": 100_00}
    ok(
        admin.post(
            "finance/budgets",
            {
                **budget,
                "period_start": TODAY.isoformat(),
                "period_end": (TODAY + timedelta(days=60)).isoformat(),
            },
        )
    )
    exact = approved(admin, emp, cat, 99_99)
    over = draft(emp, cat, 2)
    ok(emp.post(f"finance/requests/{over['id']}/submit"))
    refused(admin.post(f"finance/requests/{over['id']}/approve"), "budget_exceeded")
    approved(admin, emp, cat, 1)
    refused(spend(emp, exact["id"], 100_00), "overspend")
    ok(spend(emp, exact["id"], 99_99))
    path = f"finance/requests/{exact['id']}/adjustments"
    refund = {"kind": "REFUND", "currency": "UAH", "reason": "Returned"}
    r = admin.post(path, {**refund, "amount_minor": 100_00})
    refused(r, "negative_actual_amount", 422)
    ok(admin.post(path, {**refund, "amount_minor": 99_99}))


def test_a_pending_request_holds_budget_but_not_against_itself(org):
    admin, emp, cat, _ = org
    ok(admin.patch("modules/finance", {"settings": {"reserve_pending": True}}))
    period = {
        "period_start": TODAY.isoformat(),
        "period_end": (TODAY + timedelta(days=60)).isoformat(),
    }
    ok(
        admin.post(
            "finance/budgets",
            {"name": "B", "currency": "UAH", "limit_minor": 100_00, **period},
        )
    )
    first, second = draft(emp, cat, 60_00), draft(emp, cat, 40_00)
    for r in (first, second):
        ok(emp.post(f"finance/requests/{r['id']}/submit"))
    third = draft(emp, cat, 1)
    refused(emp.post(f"finance/requests/{third['id']}/submit"), "budget_exceeded")
    for r in (first, second):
        ok(admin.post(f"finance/requests/{r['id']}/approve"))


def test_a_budget_does_not_cover_the_day_it_ends(org):
    admin, emp, cat, _ = org
    period = {"period_start": TODAY.isoformat(), "period_end": DAY}
    ok(
        admin.post(
            "finance/budgets",
            {"name": "B", "currency": "UAH", "limit_minor": 1, **period},
        )
    )
    approved(admin, emp, cat, 100_00)
    before = (date.fromisoformat(DAY) - timedelta(days=1)).isoformat()
    r = draft(emp, cat, 100_00, expected_on=before)
    ok(emp.post(f"finance/requests/{r['id']}/submit"))
    refused(admin.post(f"finance/requests/{r['id']}/approve"), "budget_exceeded")


def test_a_deputy_is_not_the_second_approver_of_the_person_they_stand_in_for(org):
    admin, emp, cat, _ = org
    role = [{"role": "finance_approver"}]
    first, second = add_member(admin, roles=role), add_member(admin, roles=role)
    deputy = add_member(admin)
    now = datetime.now(UTC)
    ok(
        first.post(
            "finance/delegations",
            {
                "delegate_user_id": deputy.user_id,
                "starts_at": (now - timedelta(minutes=1)).isoformat(),
                "ends_at": (now + timedelta(days=1)).isoformat(),
            },
        )
    )
    policy = {"name": "Two", "priority": 1, "currency": "UAH", "steps": role * 2}
    ok(admin.post("finance/policies", policy))
    r = draft(emp, cat)
    path = f"finance/requests/{r['id']}"
    ok(emp.post(f"{path}/submit"))
    ok(first.post(f"{path}/approve"))
    refused(deputy.post(f"{path}/approve"), "approver_already_decided", 403)
    assert ok(second.post(f"{path}/approve"))["status"] == "APPROVED"


# ------------------------------------------------------------------ invoices


def test_a_paid_invoice_is_the_expense_of_its_request(org):
    admin, emp, cat, _ = org
    r = approved(admin, emp, cat, 100_00)
    inv = ok(invoice(admin, 80_00, request_id=r["id"]))
    ok(move(admin, inv, "APPROVED"))
    ok(move(admin, inv, "PAID"))
    path = f"finance/requests/{r['id']}"
    assert ok(admin.get(path))["actual_amount_minor"] == 80_00
    (expense,) = ok(admin.get(f"{path}/expenses"))
    assert expense["external_ref"] == f"invoice:{inv['id']}"
    ok(admin.post(f"finance/invoices/{inv['id']}/reconcile"))
    (expense,) = ok(admin.get(f"{path}/expenses"))
    assert expense["reconciliation_status"] == "RECONCILED"
    ok(emp.post(f"{path}/complete"))


def test_approved_invoices_reserve_the_approved_amount(org):
    admin, emp, cat, _ = org
    r = approved(admin, emp, cat, 100_00)
    first = ok(invoice(admin, 70_00, "1", request_id=r["id"]))
    second = ok(invoice(admin, 40_00, "2", request_id=r["id"]))
    ok(move(admin, first, "APPROVED"))
    refused(move(admin, second, "APPROVED"), "overspend")
    refused(spend(emp, r["id"], 40_00), "overspend")
    ok(spend(emp, r["id"], 30_00))
    ok(move(admin, first, "PAID"))
    assert ok(admin.get(f"finance/requests/{r['id']}"))["actual_amount_minor"] == 100_00


def test_a_request_with_unsettled_invoices_stays_open(org):
    admin, emp, cat, _ = org
    r = approved(admin, emp, cat, 100_00)
    inv = ok(invoice(admin, 50_00, request_id=r["id"]))
    path = f"finance/requests/{r['id']}"
    refused(emp.post(f"{path}/cancel"), "open_invoices")
    ok(spend(emp, r["id"], 10_00))
    refused(emp.post(f"{path}/complete"), "open_invoices")
    ok(move(admin, inv, "VOID"))
    ok(emp.post(f"{path}/complete"))


def test_an_invoice_must_match_an_approved_purchase(org):
    admin, emp, cat, _ = org
    unapproved = draft(emp, cat)
    refused(invoice(admin, 1_00, request_id=unapproved["id"]), "invalid_state_transition")
    r = approved(admin, emp, cat)
    refused(invoice(admin, 1_00, request_id=r["id"], currency="USD"), "currency_mismatch", 422)
    own_money = approved(admin, emp, cat, kind="REIMBURSEMENT")
    refused(invoice(admin, 1_00, request_id=own_money["id"]), "invoice_not_applicable", 422)


def test_nobody_settles_an_invoice_or_payout_of_their_own_request(org):
    admin, _, cat, _ = org
    fin = add_member(admin, roles=[{"role": "finance_approver"}], name="Finance")
    r = draft(fin, cat)
    ok(fin.post(f"finance/requests/{r['id']}/submit"))
    ok(admin.post(f"finance/requests/{r['id']}/approve"))
    inv = ok(invoice(fin, 50_00, request_id=r["id"]))
    refused(move(fin, inv, "APPROVED"), "permission_denied", 403)
    ok(move(admin, inv, "APPROVED"))
    refused(move(fin, inv, "PAID"), "permission_denied", 403)
    ok(move(admin, inv, "PAID"))
    refused(fin.post(f"finance/invoices/{inv['id']}/reconcile"), "permission_denied", 403)
    refused(
        fin.post(f"finance/requests/{r['id']}/payout", {"payout_status": "PAID"}),
        "permission_denied",
        403,
    )


def test_a_voided_invoice_can_be_entered_again_but_a_live_one_cannot(org):
    admin, *_ = org
    first = ok(invoice(admin, 10_00, "INV-7"))
    refused(invoice(admin, 10_00, "INV-7"), "invoice_duplicate")
    refused(invoice(admin, 10_00, "inv-7 "), "invoice_duplicate")
    ok(move(admin, first, "VOID"))
    ok(invoice(admin, 10_00, "INV-7"))


def test_a_department_report_viewer_sees_only_that_departments_invoices(org):
    admin, emp, cat, dept = org
    other = create_department(admin, "Other")
    head = add_member(
        admin,
        department_id=other,
        roles=[{"role": "department_manager", "department_id": other}],
        name="Head",
    )
    r = approved(admin, emp, cat)
    ok(invoice(admin, 10_00, "1", request_id=r["id"]))
    ok(invoice(admin, 10_00, "2"))
    assert ok(admin.get("finance/invoices"))["total"] == 2
    assert ok(head.get("finance/invoices"))["items"] == []


# ------------------------------------------------------------------ payouts


def test_spending_after_a_payout_is_still_owed(org):
    admin, emp, cat, _ = org
    r = approved(admin, emp, cat, 100_00, kind="REIMBURSEMENT")
    path = f"finance/requests/{r['id']}"
    refused(admin.post(f"{path}/payout", {"payout_status": "PAID"}), "nothing_owed")
    ok(spend(emp, r["id"], 60_00))
    paid = ok(admin.post(f"{path}/payout", {"payout_status": "PAID"}))
    assert (paid["paid_out_minor"], paid["owed_minor"]) == (60_00, 0)
    ok(spend(emp, r["id"], 15_00))
    assert ok(admin.get(path))["owed_minor"] == 15_00
    refused(
        admin.post(f"{path}/payout", {"payout_status": "RECONCILED", "reconciliation_ref": "x"}),
        "payout_incomplete",
    )
    paid = ok(admin.post(f"{path}/payout", {"payout_status": "PAID"}))
    assert (paid["paid_out_minor"], paid["owed_minor"]) == (75_00, 0)


# ------------------------------------------------------------------ tax


def taxed(admin, emp, cat, amount=100_00):
    ok(
        admin.post(
            "finance/tax-rules",
            {
                "country_code": "UA",
                "regime": "VAT",
                "name": "VAT",
                "effective_from": "2026-01-01",
                "rate_percent": "20",
                "currency": "UAH",
            },
        )
    )
    r = draft(emp, cat, amount)
    path = f"finance/requests/{r['id']}"
    ok(emp.post(f"{path}/apply-tax", {"country_code": "UA", "regime": "VAT"}))
    return path


def test_the_tax_snapshot_follows_the_amount_until_the_decision(org):
    admin, emp, cat, _ = org
    path = taxed(admin, emp, cat)
    r = ok(emp.get(path))
    r = ok(
        emp.patch(path, {"estimated_amount_minor": 50_00}, headers={"If-Match": str(r["version"])})
    )
    assert (r["tax_amount_minor"], r["tax_snapshot"]["taxable_minor"]) == (10_00, 50_00)
    ok(emp.post(f"{path}/submit"))
    r = ok(admin.post(f"{path}/approve", {"approved_amount_minor": 40_00}))
    assert (r["tax_amount_minor"], r["tax_snapshot"]["total_minor"]) == (8_00, 48_00)


def test_the_requester_cannot_change_the_tax_once_submitted(org):
    admin, emp, cat, _ = org
    path = taxed(admin, emp, cat)
    ok(emp.post(f"{path}/submit"))
    body = {"country_code": "UA", "regime": "VAT"}
    refused(emp.post(f"{path}/apply-tax", body), "invalid_state_transition")


# ------------------------------------------------------------------ export


def test_the_export_dates_a_correction_by_the_day_it_was_made(org):
    admin, emp, cat, _ = org
    r = approved(admin, emp, cat)  # expected in ten days
    ok(spend(emp, r["id"], 60_00))
    body = {"kind": "REFUND", "amount_minor": 10_00, "currency": "UAH", "reason": "returned"}
    ok(admin.post(f"finance/requests/{r['id']}/adjustments", body))

    def rows(start, end):
        q = {"from": start.isoformat(), "to": end.isoformat()}
        text = admin.get("finance/reports/export.csv", params=q).text
        return [(x["entry_type"], x["amount_minor"]) for x in csv.DictReader(io.StringIO(text))]

    now = [("EXPENSE", "6000"), ("REFUND", "-1000")]
    assert rows(TODAY - timedelta(days=1), TODAY + timedelta(days=2)) == now
    assert rows(TODAY + timedelta(days=5), TODAY + timedelta(days=30)) == []


def test_the_export_uses_the_organizations_calendar(org):
    """22:30 UTC on the 30th is already the 1st in Kyiv."""
    admin, emp, cat, _ = org
    r = approved(admin, emp, cat)
    ok(spend(emp, r["id"], 60_00))
    body = {"kind": "REFUND", "amount_minor": 10_00, "currency": "UAH", "reason": "returned"}
    ok(admin.post(f"finance/requests/{r['id']}/adjustments", body))
    late = datetime(2026, 11, 30, 22, 30, tzinfo=UTC)
    with get_engine().begin() as c:
        c.exec_driver_sql("UPDATE finance.expense_adjustments SET created_at = %s", (late,))
    q = {"from": "2026-12-01", "to": "2026-12-02"}
    text = admin.get("finance/reports/export.csv", params=q).text
    assert [(x["entry_type"], x["date"]) for x in csv.DictReader(io.StringIO(text))][-1] == (
        "REFUND",
        "2026-12-01",
    )
