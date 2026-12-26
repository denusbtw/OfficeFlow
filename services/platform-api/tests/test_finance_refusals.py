"""What finance refuses, and what department-scoped readers see of the reports."""

import uuid
from datetime import date, timedelta

import pytest

from tests.conftest import add_member, create_department, create_org, signup_login
from tests.test_finance_money_trail import DAY, TODAY, approved, draft, invoice, move, ok, spend

NOBODY = str(uuid.uuid4())
YEAR = {"period_start": f"{TODAY.year}-01-01", "period_end": f"{TODAY.year + 1}-01-01"}


@pytest.fixture
def org(admin):
    dept = create_department(admin, "Office")
    emp = add_member(admin, department_id=dept, name="Requester")
    cat = ok(admin.post("finance/categories", {"name": "Supplies"}))["id"]
    return admin, emp, cat, dept


def refused(r, status, code=None):
    assert r.status_code == status, r.text
    if code:
        assert r.json()["error"]["code"] == code, r.text


def rate(**changes):
    return {
        "base_currency": "USD",
        "quote_currency": "UAH",
        "rate": "41.5",
        "effective_date": "2026-01-10",
        "source": "NBU",
        **changes,
    }


def test_exchange_rates_are_dated_unique_and_never_guessed(org):
    admin, emp, *_ = org
    ok(admin.post("finance/exchange-rates", rate()))
    ok(admin.post("finance/exchange-rates", rate(effective_date="2026-02-10", rate="42")))
    ok(admin.post("finance/exchange-rates", rate(base_currency="EUR", rate="45")))
    refused(admin.post("finance/exchange-rates", rate()), 409, "exchange_rate_exists")
    refused(emp.post("finance/exchange-rates", rate(rate="1")), 403)

    def listed(**params):
        return ok(admin.get("finance/exchange-rates", params=params))["total"]

    assert listed(base_currency="usd") == 2
    assert listed(quote_currency="uah") == 3
    assert listed(base_currency="GBP") == 0

    def convert(amount, on, source="USD", target="UAH"):
        body = {"amount_minor": amount, "from_currency": source, "to_currency": target}
        return admin.post("finance/exchange-rates/convert", {**body, "on_date": on})

    assert ok(convert(100_00, "2026-02-09"))["converted_minor"] == 4150_00
    assert ok(convert(100_00, "2026-02-10"))["converted_minor"] == 4200_00
    same = ok(convert(7, "2020-01-01", target="USD"))
    assert (same["converted_minor"], same["source"]) == (7, "IDENTITY")
    refused(convert(100_00, "2026-01-09"), 404)
    refused(convert(100_00, "2026-02-10", source="UAH", target="USD"), 404)


def test_references_of_another_organization_or_nobody_are_refused(app, org):
    admin, emp, cat, dept = org
    other = signup_login(app)
    create_org(other)
    foreign_cat = ok(other.post("finance/categories", {"name": "Theirs"}))["id"]
    foreign_dept = create_department(other, "Theirs")
    base = {"title": "x", "estimated_amount_minor": 1, "expected_on": DAY}
    for category in (NOBODY, foreign_cat):
        refused(emp.post("finance/requests", {**base, "category_id": category}), 422)
    budget = {"name": "B", "currency": "UAH", "limit_minor": 100, **YEAR}
    for extra in (
        {"department_id": foreign_dept},
        {"category_id": foreign_cat},
        {"cost_center_id": NOBODY},
        {"project_id": NOBODY},
    ):
        r = admin.post("finance/budgets", {**budget, **extra})
        assert r.json()["error"]["code"] != "validation_error", r.text
        assert r.status_code in (404, 422), r.text
    assert ok(admin.get("finance/budgets")) == []


def test_configuration_changes_are_validated(org):
    admin, emp, cat, _ = org
    second = ok(admin.post("finance/categories", {"name": "Travel"}))["id"]
    refused(admin.post("finance/categories", {"name": "Travel"}), 409, "category_exists")
    rename = f"finance/categories/{second}"
    refused(admin.patch(rename, {"name": "Supplies"}), 409, "category_exists")
    refused(admin.patch(rename, {"name": None}), 422)
    ok(admin.patch(rename, {"archived": True}))
    assert [c["name"] for c in ok(admin.get("finance/categories"))] == ["Supplies"]
    base = {"title": "x", "estimated_amount_minor": 1, "expected_on": DAY}
    refused(emp.post("finance/requests", {**base, "category_id": second}), 422, "unknown_category")

    policy = {"name": "P", "priority": 5, "currency": "UAH", "steps": [{"role": "org_admin"}]}
    ok(admin.post("finance/policies", policy))
    refused(admin.post("finance/policies", {**policy, "name": "Q"}), 409, "priority_taken")
    member = {**policy, "priority": 6, "steps": [{"role": "employee"}]}
    refused(admin.post("finance/policies", member), 422, "role_cannot_approve")
    refused(admin.patch(f"finance/policies/{NOBODY}", {"active": False}), 404)

    budget = {"name": "B", "currency": "UAH", "limit_minor": 100_00, **YEAR}
    b = ok(admin.post("finance/budgets", budget))
    refused(admin.post("finance/budgets", budget), 409, "budget_exists")
    refused(admin.patch(f"finance/budgets/{b['id']}", {"limit_minor": None}), 422)
    refused(admin.patch(f"finance/budgets/{b['id']}", {"period_end": "2000-01-01"}), 422)
    refused(admin.patch(f"finance/budgets/{NOBODY}", {"limit_minor": 1}), 404)
    refused(emp.get("finance/budgets"), 403)


def test_only_the_requester_edits_a_draft_and_no_field_becomes_empty(org):
    admin, emp, cat, dept = org
    r = draft(emp, cat)
    url = f"finance/requests/{r['id']}"

    def patch(api, body, version):
        return api.patch(url, body, headers={"If-Match": f'"{version}"'})

    refused(patch(admin, {"title": "Mine"}, r["version"]), 403)
    refused(patch(emp, {"title": "Old"}, r["version"] + 5), 412)
    for field in ("title", "category_id", "expected_on"):
        refused(patch(emp, {field: None}, r["version"]), 422)
    for field in ("cost_center_id", "project_id"):
        assert patch(emp, {field: NOBODY}, r["version"]).status_code in (404, 422)
    changed = ok(patch(emp, {"title": "Better", "cost_center_id": None}, r["version"]))
    assert changed["title"] == "Better"
    ok(emp.post(f"{url}/submit"))
    refused(patch(emp, {"title": "Late"}, ok(emp.get(url))["version"]), 409)


def test_adjustments_need_finance_the_same_currency_and_a_known_expense(org):
    admin, emp, cat, _ = org
    r = approved(admin, emp, cat)
    url = f"finance/requests/{r['id']}/adjustments"
    body = {"kind": "REFUND", "amount_minor": 10_00, "currency": "UAH", "reason": "returned"}
    refused(admin.post(url, body), 422, "negative_actual_amount")
    ok(spend(admin, r["id"], 60_00))
    refused(emp.post(url, body), 403)
    refused(admin.post(url, {**body, "currency": "USD"}), 422, "currency_mismatch")
    refused(admin.post(url, {**body, "expense_record_id": NOBODY}), 422)
    ok(admin.post(url, {**body, "external_ref": "CN-1"}))
    refused(admin.post(url, {**body, "external_ref": "CN-1"}), 409, "duplicate_adjustment")
    pending = draft(emp, cat)
    refused(admin.post(f"finance/requests/{pending['id']}/adjustments", body), 409)


def test_completion_needs_an_expense_and_an_approval(org):
    admin, emp, cat, _ = org
    r = approved(admin, emp, cat)
    url = f"finance/requests/{r['id']}/complete"
    refused(admin.post(url), 409, "no_expenses_recorded")
    refused(emp.post(f"finance/requests/{draft(emp, cat)['id']}/complete"), 409)
    ok(spend(admin, r["id"], 10_00))
    assert ok(admin.post(url))["status"] == "COMPLETED"
    refused(admin.post(url), 409)


def test_an_invoice_fits_its_request_and_moves_only_forward(org):
    admin, emp, cat, _ = org
    r = approved(admin, emp, cat)
    waiting = draft(emp, cat)
    refused(invoice(emp, 1, request_id=r["id"]), 403)
    refused(invoice(admin, 1, request_id=waiting["id"]), 409)
    refused(invoice(admin, 1, request_id=r["id"], currency="USD"), 422, "currency_mismatch")
    claim = ok(
        emp.post(
            "finance/requests",
            {
                "title": "Taxi",
                "kind": "REIMBURSEMENT",
                "category_id": cat,
                "estimated_amount_minor": 1,
                "expected_on": DAY,
            },
        )
    )
    refused(invoice(admin, 1, request_id=claim["id"]), 422, "invoice_not_applicable")
    inv = ok(invoice(admin, 50_00, "INV-7", request_id=r["id"]))
    refused(invoice(admin, 50_00, "inv-7"), 409, "invoice_duplicate")
    refused(admin.post(f"finance/invoices/{inv['id']}/reconcile"), 409, "invoice_not_paid")
    refused(move(admin, inv, "PAID"), 409, "invalid_invoice_transition")
    refused(move(admin, {"id": NOBODY}, "APPROVED"), 404)
    ok(move(admin, inv, "APPROVED"))
    ok(move(admin, inv, "PAID"))
    first = ok(admin.post(f"finance/invoices/{inv['id']}/reconcile"))
    again = ok(admin.post(f"finance/invoices/{inv['id']}/reconcile"))
    assert first["reconciled_at"] == again["reconciled_at"]
    listed = ok(admin.get("finance/invoices", params={"status": "PAID", "request_id": r["id"]}))
    assert [i["id"] for i in listed["items"]] == [inv["id"]]
    refused(emp.get("finance/invoices"), 403)


def test_a_department_manager_reads_the_reports_of_the_department_only(org):
    admin, emp, cat, dept = org
    elsewhere = create_department(admin, "Sales")
    seller = add_member(admin, department_id=elsewhere, name="Seller")
    manager = add_member(
        admin,
        roles=[{"role": "department_manager", "department_id": dept}],
        department_id=dept,
        name="Manager",
    )
    ours, theirs = approved(admin, emp, cat), approved(admin, seller, cat, 900_00)
    for r in (ours, theirs):
        ok(spend(admin, r["id"], 50_00))
    body = {"kind": "REFUND", "amount_minor": 5_00, "currency": "UAH", "reason": "returned"}
    for r in (ours, theirs):
        ok(admin.post(f"finance/requests/{r['id']}/adjustments", body))
    ok(invoice(admin, 1_00, "A-1", request_id=ours["id"]))
    ok(invoice(admin, 1_00, "A-2", request_id=theirs["id"]))
    period = {"from": TODAY.isoformat(), "to": (date.fromisoformat(DAY) + timedelta(1)).isoformat()}

    for api, n, estimated in ((manager, 1, 100_00), (admin, 2, 1000_00)):
        [row] = ok(api.get("finance/reports/summary", params={"group_by": "category", **period}))
        assert (row["requests"], row["estimated_minor"]) == (n, estimated)
        assert row["actual_minor"] == n * 45_00
        assert ok(api.get("finance/reports/approvals", params=period))["approved"] == n
        rows = ok(api.get("finance/reports/variance", params=period))
        assert len(rows) == n
        assert rows[0]["variance_minor"] == rows[0]["actual_minor"] - rows[0]["approved_minor"]
        text = api.get("finance/reports/export.csv", params=period).text
        assert len(text.strip().splitlines()) == 1 + 2 * n
        assert ok(api.get("finance/invoices"))["total"] == n
    for report in ("summary", "approvals", "variance", "export.csv"):
        refused(emp.get(f"finance/reports/{report}", params={"group_by": "category"}), 403)
    before = {"from": "2000-01-01", "to": "2000-02-01"}
    assert ok(admin.get("finance/reports/variance", params=before)) == []


def test_tax_follows_the_dates_of_its_rule(org):
    admin, emp, cat, _ = org
    rule = {
        "country_code": "UA",
        "regime": "vat",
        "name": "VAT",
        "currency": "UAH",
        "rate_percent": "20",
        "effective_from": "2026-01-01",
        "effective_to": (TODAY + timedelta(days=30)).isoformat(),
    }
    ok(admin.post("finance/tax-rules", rule))
    assert len(ok(admin.get("finance/tax-rules", params={"country_code": "ua"}))) == 1
    assert ok(admin.get("finance/tax-rules", params={"regime": "other"})) == []
    ask = {"country_code": "UA", "regime": "vat", "currency": "UAH", "amount_minor": 100_00}
    refused(admin.post("finance/tax/calculate", {**ask, "on_date": "2025-12-31"}), 404)
    filing = {**ask, "on_date": DAY, "official_filing": True}
    refused(admin.post("finance/tax/calculate", filing), 403, "unverified_tax_rule")

    r = draft(emp, cat)
    url = f"finance/requests/{r['id']}"
    apply = {"country_code": "UA", "regime": "vat"}
    refused(add_member(admin, name="Colleague").post(f"{url}/apply-tax", apply), 404)
    taxed = ok(emp.post(f"{url}/apply-tax", apply))
    assert taxed["tax_amount_minor"] == 20_00

    def patch(**body):
        version = ok(emp.get(url))["version"]
        return ok(emp.patch(url, body, headers={"If-Match": f'"{version}"'}))

    assert patch(estimated_amount_minor=200_00)["tax_amount_minor"] == 40_00
    later = (TODAY + timedelta(days=60)).isoformat()
    assert patch(expected_on=later)["tax_amount_minor"] is None
    ok(emp.post(f"{url}/submit"))
    refused(emp.post(f"{url}/apply-tax", {**apply, "on_date": DAY}), 409)


@pytest.mark.parametrize("change", [{"name": None}, {"archived": None}])
@pytest.mark.parametrize("path", ["cost-centers", "projects"])
def test_a_required_dimension_field_cannot_be_cleared(org, path, change):
    admin = org[0]
    row = ok(admin.post(f"finance/{path}", {"code": "A", "name": "A"}))
    refused(admin.patch(f"finance/{path}/{row['id']}", change), 422)


def test_a_dimension_points_only_at_the_organizations_own_rows(org):
    admin, _, _, dept = org
    cc = ok(admin.post("finance/cost-centers", {"code": "A", "name": "A"}))
    url = f"finance/cost-centers/{cc['id']}"
    assert ok(admin.patch(url, {"department_id": dept}))["department_id"] == dept
    refused(admin.patch(url, {"department_id": NOBODY}), 404)
    assert ok(admin.patch(url, {"department_id": None}))["department_id"] is None
    project = ok(admin.post("finance/projects", {"code": "A", "name": "A"}))
    refused(admin.patch(f"finance/projects/{project['id']}", {"status": None}), 422)
