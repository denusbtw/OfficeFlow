import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { FinanceRequest } from "../api/types";
import { checkContract, contractServer, page, uuid } from "./contract";
import { ADMIN, EMPLOYEE, OTHER_ID, USER_ID, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error, type Call } from "./server";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  checkContract();
});

const FINANCE = [...ADMIN, "finance.manage_policies"];
const HARDWARE = uuid(1);
const SALES = uuid(2);
const Q = uuid(3);
const STEP = { round: 1, position: 1, role: "finance_approver", scope: "ORGANIZATION", status: "PENDING", comment: null, decided_at: null };
const request = (over: object = {}) => ({
  id: Q, requester_user_id: OTHER_ID, department_id: null, category_id: HARDWARE, event_id: null, kind: "PURCHASE",
  title: "Projector", description: "", currency: "UAH", estimated_amount_minor: 100000, approved_amount_minor: null,
  actual_amount_minor: 0, owed_minor: 0, expected_on: "2027-01-10", status: "PENDING_APPROVAL", status_reason: null, policy_id: null,
  approval_round: 1, submitted_at: "2026-12-01T10:00:00Z", decided_at: null, version: 3, created_at: "2026-12-01T10:00:00Z",
  steps: [{ ...STEP, id: uuid(30) }], ...over,
}) as unknown as FinanceRequest;
const members = page([
  { membership_id: uuid(40), user_id: USER_ID, full_name: "Olena", email: "o@acme.test", department_id: null, status: "ACTIVE", roles: [] },
  { membership_id: uuid(41), user_id: OTHER_ID, full_name: "Taras", email: "t@acme.test", department_id: null, status: "ACTIVE", roles: [] },
], 200);

const start = (perms = FINANCE) => signedIn(contractServer(), perms)
  .on("GET /finance/categories", [{ id: HARDWARE, name: "Hardware", archived: false }])
  .on("GET /departments", [{ id: SALES, name: "Sales", parent_id: null }])
  .on("GET /organizations/current/members", members).on("GET /finance/tax-rules", []);
const awaiting = (...items: FinanceRequest[]) => (c: Call) => page(c.query.get("awaiting_my_approval") ? items : [], 200);
const dialog = async () => within(await screen.findByRole("dialog"));

describe("who decides on a request", () => {
  it("offers no decision to an approver whose turn it is not", async () => {
    start(ADMIN).on(`GET /finance/requests/${Q}`, request()).on("GET /finance/requests", awaiting());
    renderApp(`/finance/${Q}`);
    expect(await screen.findByRole("button", { name: "Reassign approval" })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument());
    expect(screen.queryByLabelText(/^Comment/)).not.toBeInTheDocument();
  });

  it("lets a delegate without the approval role find and decide a request", async () => {
    const delegation = {
      id: uuid(50), delegator_user_id: OTHER_ID, delegate_user_id: USER_ID, revoked_at: null,
      starts_at: new Date(Date.now() - 3600_000).toISOString(), ends_at: new Date(Date.now() + 3600_000).toISOString(),
    };
    const mine = request({ requester_user_id: uuid(99) });
    const server = start(EMPLOYEE).on("GET /finance/delegations", [delegation]).on("GET /finance/requests", awaiting(mine))
      .on(`GET /finance/requests/${Q}`, mine).on(`POST /finance/requests/${Q}/reject`, request({ status: "REJECTED" }));
    renderApp("/finance?tab=inbox");
    await userEvent.click(await screen.findByRole("link", { name: "Projector" }));
    await userEvent.click(await screen.findByRole("button", { name: "Reject" }));
    const d = await dialog();
    expect(d.getByRole("button", { name: "Reject" })).toBeDisabled();
    await userEvent.type(d.getByLabelText(/reason/i), "Too expensive");
    await userEvent.click(d.getByRole("button", { name: "Reject" }));
    await waitFor(() => expect(server.called("POST", `/finance/requests/${Q}/reject`)[0]?.body).toEqual({ comment: "Too expensive" }));
  });

  it("has no inbox for a person whose delegation has ended", async () => {
    start(EMPLOYEE).on("GET /finance/requests", page([])).on("GET /finance/delegations", [{
      id: uuid(50), delegator_user_id: OTHER_ID, delegate_user_id: USER_ID, revoked_at: null, starts_at: "2026-01-01T00:00:00Z", ends_at: "2026-01-02T00:00:00Z",
    }]);
    renderApp("/finance");
    expect(await screen.findByRole("tab", { name: "My requests" })).toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "Approval inbox" })).not.toBeInTheDocument();
  });

  it("asks for the approved amount only at the last step", async () => {
    const steps = [{ ...STEP, id: uuid(30) }, { ...STEP, id: uuid(31), position: 2, role: "org_admin", status: "WAITING" }];
    let now = request({ steps });
    const server = start().on(`GET /finance/requests/${Q}`, () => now).on("GET /finance/requests", () => awaiting(now)({ query: new URLSearchParams("awaiting_my_approval=true") } as Call))
      .on(`POST /finance/requests/${Q}/approve`, () => {
        now = request({ status: "PARTIALLY_APPROVED", steps: [{ ...steps[0], status: "APPROVED" }, { ...steps[1], status: "PENDING" }] });
        return now;
      });
    renderApp(`/finance/${Q}`);
    expect(await screen.findByLabelText(/^Comment/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/^Approved amount/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    const amount = await screen.findByLabelText(/^Approved amount/);
    await userEvent.type(amount, "2000");
    expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled(); // more than was asked for
    await userEvent.clear(amount);
    await userEvent.type(amount, "900,50");
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(server.called("POST", /approve$/)[1]?.body).toEqual({ approved_amount_minor: 90050 }));
  });

  it("removes a decided request from the list of approvals", async () => {
    let open = [request()];
    start().on("GET /finance/requests", () => page(open, 10)).on(`GET /finance/requests/${Q}`, () => request())
      .on(`POST /finance/requests/${Q}/approve`, () => { open = []; return request({ status: "APPROVED", steps: [] }); })
      .on("GET /finance/requests/:id/expenses", []).on("GET /finance/requests/:id/adjustments", []);
    renderApp("/");
    await userEvent.click(await screen.findByRole("link", { name: "Projector" }));
    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument());
    await userEvent.click(screen.getByRole("link", { name: "Dashboard" }));
    expect(await screen.findByRole("heading", { name: "Expense approvals waiting for you" })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("link", { name: "Projector" })).not.toBeInTheDocument());
  });

  it("updates the budgets after a request was approved", async () => {
    const spent = (committed: number) => [{
      id: uuid(60), name: "Marketing", department_id: null, category_id: null, currency: "UAH", period_start: "2026-01-01", period_end: "2027-01-01",
      limit_minor: 1000000, committed_minor: committed, actual_minor: 0, pending_minor: 0, remaining_minor: 1000000 - committed, status: "OK", utilization_percent: 1,
    }];
    const server = start().on("GET /finance/reports/budgets", spent(0)).on("GET /finance/requests", awaiting(request()))
      .on(`GET /finance/requests/${Q}`, request());
    server.on(`POST /finance/requests/${Q}/approve`, () => {
      server.on("GET /finance/reports/budgets", spent(100000));
      return request({ status: "APPROVED", steps: [] });
    }).on("GET /finance/requests/:id/expenses", []).on("GET /finance/requests/:id/adjustments", []);
    renderApp("/finance?tab=budgets");
    await screen.findByText("Marketing");
    await userEvent.click(screen.getByRole("tab", { name: "Approval inbox" }));
    await userEvent.click(await screen.findByRole("link", { name: "Projector" }));
    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument());
    const before = server.called("GET", "/finance/reports/budgets").length;
    await userEvent.click(screen.getAllByRole("link", { name: "Finance" })[0]);
    await userEvent.click(await screen.findByRole("tab", { name: "Budgets" }));
    await waitFor(() => expect(server.called("GET", "/finance/reports/budgets").length).toBeGreaterThan(before));
  });

  it("reassigns to a department manager only in the department of the request", async () => {
    const server = start().on(`GET /finance/requests/${Q}`, request()).on("GET /finance/requests", awaiting())
      .on(`POST /finance/requests/${Q}/reassign`, request());
    renderApp(`/finance/${Q}`);
    await userEvent.click(await screen.findByRole("button", { name: "Reassign approval" }));
    const d = await dialog();
    await userEvent.selectOptions(d.getByLabelText("Approver role"), "department_manager");
    expect(d.getByLabelText("Scope")).toBeDisabled();
    await userEvent.type(d.getByLabelText(/^Reason/), "On leave");
    await userEvent.click(d.getByRole("button", { name: "Reassign approval" }));
    await waitFor(() => expect(server.called("POST", /reassign$/)[0]?.body)
      .toEqual({ role: "department_manager", scope: "REQUEST_DEPARTMENT", reason: "On leave" }));
  });
});

describe("requests", () => {
  it("creates and submits a request, and says why it could not be submitted", async () => {
    const server = start(EMPLOYEE).on("GET /finance/requests", page([])).on("POST /finance/requests", request({ requester_user_id: USER_ID, status: "DRAFT", steps: [] }))
      .on(`GET /finance/requests/${Q}`, request({ requester_user_id: USER_ID, status: "DRAFT", steps: [] }))
      .on(`POST /finance/requests/${Q}/submit`, error(409, "no_matching_policy", "No policy"));
    renderApp("/finance");
    await userEvent.click(await screen.findByRole("button", { name: "New request" }));
    const d = await dialog();
    await userEvent.type(d.getByLabelText(/^Title/), "Projector");
    await userEvent.selectOptions(await d.findByLabelText(/^Category/), HARDWARE);
    await userEvent.type(d.getByLabelText(/^Amount/), "1 000");
    await userEvent.click(d.getByRole("button", { name: "Create and submit" }));
    expect(await screen.findByText(/saved as a draft|could not be submitted|not submitted/i)).toBeInTheDocument();
    const create = server.called("POST", "/finance/requests")[0];
    expect(create.body).toMatchObject({ title: "Projector", kind: "PURCHASE", category_id: HARDWARE, estimated_amount_minor: 100000, currency: "UAH" });
    expect(create.headers["Idempotency-Key"]).toMatch(/^fin-/);
    expect(await screen.findByRole("button", { name: "Edit draft" })).toBeInTheDocument();
  });

  it("records an expense, reconciles it and completes the request", async () => {
    const expense = { id: uuid(60), amount_minor: 5000, currency: "UAH", incurred_on: "2026-12-02", note: "Cable", created_at: "2026-12-02T10:00:00Z", reconciliation_status: "UNRECONCILED" };
    const approved = request({ status: "APPROVED", approved_amount_minor: 100000, actual_amount_minor: 5000, payout_status: "UNPAID", owed_minor: 5000 });
    const server = start().on(`GET /finance/requests/${Q}`, approved).on(`GET /finance/requests/${Q}/expenses`, [expense]).on(`GET /finance/requests/${Q}/adjustments`, [])
      .on(`POST /finance/requests/${Q}/expenses`, expense).on(`POST /finance/expenses/${expense.id}/reconcile`, expense)
      .on(`POST /finance/requests/${Q}/payout`, approved).on(`POST /finance/requests/${Q}/complete`, { ...approved, status: "COMPLETED" });
    renderApp(`/finance/${Q}`);
    await userEvent.click(await screen.findByRole("button", { name: "Record expense" }));
    const d = await dialog();
    await userEvent.type(d.getByLabelText(/^Amount/), "50");
    await userEvent.clear(d.getByLabelText(/^Incurred on/));
    expect(d.getByRole("button", { name: "Record" })).toBeDisabled();
    await userEvent.type(d.getByLabelText(/^Incurred on/), "2026-12-02");
    await userEvent.click(d.getByRole("button", { name: "Record" }));
    await waitFor(() => expect(server.called("POST", `/finance/requests/${Q}/expenses`)[0]?.body)
      .toEqual({ amount_minor: 5000, currency: "UAH", incurred_on: "2026-12-02", note: "" }));

    await userEvent.type(await screen.findByLabelText(/reference/i), "BANK-1");
    await userEvent.click(screen.getByRole("button", { name: "Reconcile" }));
    await waitFor(() => expect(server.called("POST", `/finance/expenses/${expense.id}/reconcile`)[0]?.body)
      .toEqual({ status: "RECONCILED", reconciliation_ref: "BANK-1" }));
    await userEvent.click(screen.getByRole("button", { name: "Mark paid" }));
    await waitFor(() => expect(server.called("POST", `/finance/requests/${Q}/payout`)[0]?.body).toEqual({ payout_status: "PAID" }));
    await userEvent.click(screen.getByRole("button", { name: /^Complete/ }));
    await userEvent.click((await dialog()).getByRole("button", { name: /Confirm|Complete/ }));
    await waitFor(() => expect(server.called("POST", `/finance/requests/${Q}/complete`)).toHaveLength(1));
  });

  it("applies the tax rule that is valid on the expected day", async () => {
    const rule = (n: number, over: object) => ({
      id: uuid(n), country_code: "UA", regime: "VAT", name: `Rule ${n}`, version: 1, effective_from: "2026-01-01", effective_to: null, rate_percent: "20",
      fixed_fee_minor: 0, currency: "UAH", is_verified_legal: false, legal_source: null, active: true, created_at: "2026-01-01T00:00:00Z", ...over,
    });
    const server = start().on(`GET /finance/requests/${Q}`, request()).on("GET /finance/requests", awaiting())
      .on("GET /finance/tax-rules", [rule(71, {}), rule(72, { effective_to: "2026-12-31" })])
      .on(`POST /finance/requests/${Q}/apply-tax`, request({ tax_rule_id: uuid(71), tax_amount_minor: 20000, tax_is_verified_legal: false }));
    renderApp(`/finance/${Q}`);
    const select = await screen.findByLabelText("Tax calculator");
    expect(within(select).queryByText(/Rule 72/)).not.toBeInTheDocument();
    await userEvent.selectOptions(select, uuid(71));
    await userEvent.click(screen.getByRole("button", { name: "Calculate & save tax" }));
    expect(await screen.findByText(/UAH.200\.00/)).toBeInTheDocument();
    expect(server.called("POST", /apply-tax$/)[0].body).toEqual({ country_code: "UA", regime: "VAT", on_date: "2027-01-10", official_filing: false });
  });
});

describe("budgets, reports and tax rules", () => {
  const budget = {
    id: uuid(80), name: "Marketing", department_id: null, category_id: null, currency: "UAH", period_start: "2026-01-01", period_end: "2027-01-01",
    limit_minor: 1000000, pending_minor: 0, reserved_pending_minor: 0, outstanding_minor: 0, committed_minor: 0, actual_minor: 0, used_minor: 0, remaining_minor: 1000000, utilization_percent: 0,
  };

  it("creates a budget and says that the last day is not included", async () => {
    const server = start().on("GET /finance/reports/budgets", []).on("POST /finance/budgets", budget);
    renderApp("/finance?tab=budgets");
    await userEvent.click(await screen.findByRole("button", { name: "New budget" }));
    const d = await dialog();
    await userEvent.type(d.getByLabelText(/^Name/), "Marketing");
    await userEvent.selectOptions(d.getByLabelText("Department"), SALES);
    await userEvent.type(d.getByLabelText(/^Starts/), "2026-01-01");
    const end = d.getByLabelText(/^Ends \(not including\)/);
    await userEvent.type(end, "2026-01-01");
    await userEvent.type(d.getByLabelText(/^Limit/), "10000");
    expect(d.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.clear(end);
    await userEvent.type(end, "2027-01-01");
    await userEvent.click(d.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(server.called("POST", "/finance/budgets")[0]?.body).toEqual({
      name: "Marketing", department_id: SALES, category_id: null, currency: "UAH", period_start: "2026-01-01", period_end: "2027-01-01", limit_minor: 1000000,
    }));
  });

  it("changes a limit and keeps the budget when it cannot be deleted", async () => {
    const server = start().on("GET /finance/reports/budgets", [budget]).on("PATCH /finance/budgets/:id", budget)
      .on("DELETE /finance/budgets/:id", error(500, "internal_error"));
    renderApp("/finance?tab=budgets");
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const d = await dialog();
    await userEvent.clear(d.getByLabelText(/^Limit/));
    await userEvent.type(d.getByLabelText(/^Limit/), "12000.50");
    await userEvent.click(d.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(server.called("PATCH", `/finance/budgets/${budget.id}`)[0]?.body).toEqual({ name: "Marketing", limit_minor: 1200050, period_end: "2027-01-01" }));
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    await userEvent.click((await dialog()).getByRole("button", { name: /Confirm|Delete/ }));
    await waitFor(() => expect(server.called("DELETE", `/finance/budgets/${budget.id}`)).toHaveLength(1));
    expect(screen.getByText("Marketing")).toBeInTheDocument();
  });

  it("filters the reports by period and exports the same period", async () => {
    const server = start().on("GET /finance/reports/variance", [{
      request_id: Q, title: "Projector", status: "COMPLETED", currency: "UAH", estimated_minor: 100000, approved_minor: 100000, actual_minor: 110000, variance_minor: 10000, variance_percent: 10,
    }]).on("GET /finance/reports/approvals", { pending: 1, approved: 4, rejected: 0, cancelled: 0, avg_hours_to_decision: 2.25 })
      .on("GET /finance/reports/export.csv", error(403, "permission_denied"));
    renderApp("/finance?tab=reports");
    expect(await screen.findByText(/\(10%\)/)).toBeInTheDocument();
    expect(await screen.findByText("2.3")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("From"), "2026-01-01");
    await waitFor(() => expect(server.called("GET", "/finance/reports/variance").at(-1)!.query.get("from")).toBe("2026-01-01"));
    await userEvent.click(screen.getByRole("button", { name: "Export CSV" }));
    await waitFor(() => expect(server.called("GET", "/finance/reports/export.csv")[0]?.query.get("from")).toBe("2026-01-01"));
    await waitFor(() => expect(screen.getByRole("button", { name: "Export CSV" })).toBeEnabled());
  });

  it("adds a tax rule and wants a source for a verified one", async () => {
    const server = start().on("POST /finance/tax-rules", {});
    renderApp("/finance?tab=tax");
    await userEvent.click(await screen.findByRole("button", { name: "New tax rule" }));
    const d = await dialog();
    await userEvent.type(d.getByLabelText(/^Name/), "VAT");
    await userEvent.type(d.getByLabelText(/^Regime/), "VAT");
    await userEvent.type(d.getByLabelText(/^Rate/), "20,5");
    await userEvent.click(d.getByRole("checkbox"));
    expect(d.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.type(d.getByLabelText(/^Legal source/), "Tax code, art. 193");
    await userEvent.click(d.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(server.called("POST", "/finance/tax-rules")[0]?.body).toMatchObject({
      country_code: "UA", regime: "VAT", rate_percent: "20.5", fixed_fee_minor: 0, effective_to: null, is_verified_legal: true, legal_source: "Tax code, art. 193",
    }));
  });
});

describe("invoices, projects and rates", () => {
  const invoice = (n: number, status: string) => ({
    id: uuid(n), invoice_number: `INV-${n}`, vendor_name: "Vendor", amount_minor: 5000, currency: "UAH", issue_date: "2026-12-01", due_date: "2026-12-20",
    status, reconciled_at: null, request_id: null,
  });
  const ops = (...invoices: object[]) => start().on("GET /finance/cost-centers", []).on("GET /finance/projects", [])
    .on("GET /finance/invoices", page(invoices, 20)).on("GET /finance/exchange-rates", page([], 20)).on("GET /finance/requests", page([]));
  const row = async (n: number) => within(await screen.findByRole("row", { name: new RegExp(`INV-${n}`) }));

  it("enters an invoice with its due date", async () => {
    const server = ops(invoice(90, "RECEIVED")).on("POST /finance/invoices", invoice(91, "RECEIVED"));
    renderApp("/finance?tab=ops");
    expect((await row(90)).getByText("20 Dec 2026")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Invoice #"), "INV-91");
    await userEvent.type(screen.getByLabelText("Vendor"), "Vendor");
    await userEvent.type(screen.getByLabelText("Amount (UAH)"), "50");
    await userEvent.clear(screen.getByLabelText("Issued"));
    expect(screen.getByRole("button", { name: "New invoice" })).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Issued"), "2026-12-01");
    await userEvent.type(screen.getByLabelText("Due"), "2026-11-01");
    expect(screen.getByRole("button", { name: "New invoice" })).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("Due"));
    await userEvent.type(screen.getByLabelText("Due"), "2026-12-31");
    await userEvent.click(screen.getByRole("button", { name: "New invoice" }));
    await waitFor(() => expect(server.called("POST", "/finance/invoices")[0]?.body).toEqual({
      invoice_number: "INV-91", vendor_name: "Vendor", amount_minor: 5000, currency: "UAH", issue_date: "2026-12-01", due_date: "2026-12-31", request_id: null,
    }));
  });

  it("offers every step of an invoice, also the way out of a wrong one", async () => {
    const server = ops(invoice(91, "RECEIVED"), invoice(92, "APPROVED"), invoice(93, "DISPUTED"), invoice(94, "PAID"))
      .on("POST /finance/invoices/:id/transition", {}).on("POST /finance/invoices/:id/reconcile", {});
    renderApp("/finance?tab=ops");
    await userEvent.click((await row(92)).getByRole("button", { name: "Mark paid" }));
    await waitFor(() => expect(server.called("POST", `/finance/invoices/${uuid(92)}/transition`)[0]?.body).toEqual({ status: "PAID" }));
    await userEvent.click((await row(93)).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(server.called("POST", `/finance/invoices/${uuid(93)}/transition`)[0]?.body).toEqual({ status: "APPROVED" }));
    await userEvent.click((await row(91)).getByRole("button", { name: "Void" }));
    await userEvent.click((await dialog()).getByRole("button", { name: /Confirm|Void/ }));
    await waitFor(() => expect(server.called("POST", `/finance/invoices/${uuid(91)}/transition`)[0]?.body).toEqual({ status: "VOID" }));
    expect((await row(94)).queryByRole("button", { name: "Void" })).not.toBeInTheDocument();
    await userEvent.click((await row(94)).getByRole("button", { name: "Reconcile" }));
    await waitFor(() => expect(server.called("POST", `/finance/invoices/${uuid(94)}/reconcile`)).toHaveLength(1));
  });

  it("adds a cost center, a project and an exchange rate", async () => {
    const server = ops().on("POST /finance/cost-centers", error(409, "cost_center_exists", "Exists")).on("POST /finance/projects", {}).on("POST /finance/exchange-rates", {});
    renderApp("/finance?tab=ops");
    const [ccCode, projectCode] = await screen.findAllByLabelText("Code");
    const [ccName, projectName] = screen.getAllByLabelText("Name");
    await userEvent.type(ccCode, "CC1");
    await userEvent.type(ccName, "Office");
    await userEvent.click(screen.getByRole("button", { name: "New cost center" }));
    await waitFor(() => expect(server.called("POST", "/finance/cost-centers")[0]?.body).toEqual({ code: "CC1", name: "Office" }));
    expect(ccCode).toHaveValue("CC1"); // refused, so nothing is lost
    await userEvent.type(projectCode, "P1");
    await userEvent.type(projectName, "Move");
    await userEvent.click(screen.getByRole("button", { name: "New project" }));
    await waitFor(() => expect(projectCode).toHaveValue(""));
    await userEvent.type(screen.getByLabelText("From"), "usd");
    await userEvent.type(screen.getByLabelText("Rate"), "41,25");
    await userEvent.click(screen.getByRole("button", { name: "Add rate" }));
    await waitFor(() => expect(server.called("POST", "/finance/exchange-rates")[0]?.body).toMatchObject({ base_currency: "USD", quote_currency: "UAH", rate: "41.25" }));
  });
});

describe("finance settings", () => {
  it("creates a policy that somebody can approve", async () => {
    const server = start().on("GET /finance/policies", []).on("GET /finance/delegations", []).on("POST /finance/policies", {});
    renderApp("/finance?tab=settings");
    await userEvent.click(await screen.findByRole("button", { name: "New policy" }));
    const d = await dialog();
    await userEvent.type(d.getByLabelText(/^Name/), "Small purchases");
    await userEvent.type(d.getByLabelText(/^Up to/), "5000");
    await userEvent.selectOptions(d.getByLabelText("Approver role"), "department_manager");
    expect(d.getByLabelText("Scope")).toBeDisabled();
    await userEvent.click(d.getByRole("button", { name: "Add step" }));
    await userEvent.click(d.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(server.called("POST", "/finance/policies")[0]?.body).toEqual({
      name: "Small purchases", priority: 100, currency: "UAH", min_amount_minor: 0, max_amount_minor: 500000, category_id: null, department_id: null,
      steps: [{ role: "department_manager", scope: "REQUEST_DEPARTMENT" }, { role: "org_admin", scope: "ORGANIZATION" }],
    }));
  });

  it("archives a category, deactivates a policy and revokes a delegation", async () => {
    const policy = { id: uuid(95), name: "Small", priority: 1, currency: "UAH", min_amount_minor: 0, max_amount_minor: 100, active: true, steps: [{ role: "org_admin", scope: "ORGANIZATION" }] };
    const delegation = { id: uuid(96), delegator_user_id: USER_ID, delegate_user_id: OTHER_ID, starts_at: "2026-12-01T00:00:00Z", ends_at: "2027-12-01T00:00:00Z", revoked_at: null };
    const server = start().on("GET /finance/policies", [policy]).on("GET /finance/delegations", [delegation])
      .on("PATCH /finance/categories/:id", {}).on("POST /finance/categories", error(409, "category_exists")).on("PATCH /finance/policies/:id", {})
      .on("POST /finance/delegations/:id/revoke", {}).on("POST /finance/delegations", {});
    renderApp("/finance?tab=settings");
    await userEvent.type(await screen.findByLabelText("New category"), "Hardware");
    await userEvent.click(screen.getAllByRole("button", { name: "Add" })[0]);
    await waitFor(() => expect(server.called("POST", "/finance/categories")[0]?.body).toEqual({ name: "Hardware" }));
    expect(screen.getByLabelText("New category")).toHaveValue("Hardware");
    await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
    await waitFor(() => expect(server.called("PATCH", `/finance/categories/${HARDWARE}`)[0]?.body).toEqual({ archived: true }));
    await userEvent.click(await screen.findByRole("button", { name: "Deactivate" }));
    await userEvent.click((await dialog()).getByRole("button", { name: /Confirm|Deactivate/ }));
    await waitFor(() => expect(server.called("PATCH", `/finance/policies/${policy.id}`)[0]?.body).toEqual({ active: false }));
    await userEvent.click(await screen.findByRole("button", { name: "Revoke" }));
    await userEvent.click((await dialog()).getByRole("button", { name: /Confirm|Revoke/ }));
    await waitFor(() => expect(server.called("POST", `/finance/delegations/${delegation.id}/revoke`)).toHaveLength(1));

    await userEvent.selectOptions(screen.getByLabelText("Delegate to"), OTHER_ID);
    await userEvent.type(screen.getByLabelText(/^Starts/), "2026-12-24T09:00");
    await userEvent.type(screen.getByLabelText(/^Ends/), "2026-12-31T18:00");
    await userEvent.click(screen.getByRole("button", { name: "Delegate" }));
    await waitFor(() => expect(server.called("POST", "/finance/delegations")[0]?.body)
      .toEqual({ delegate_user_id: OTHER_ID, starts_at: "2026-12-24T07:00:00.000Z", ends_at: "2026-12-31T16:00:00.000Z" }));
  });
});
