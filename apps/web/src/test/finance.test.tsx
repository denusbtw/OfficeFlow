import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { FinanceRequest } from "../api/types";
import { parseAmount, parseNonNegative, parseSigned, toInput } from "../pages/finance/amount";
import { formatMoney } from "../i18n";
import { ADMIN, EMPLOYEE, OTHER_ID, USER_ID, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error, mockServer } from "./server";

const request = (over: Partial<FinanceRequest> = {}) => ({
  id: "q1", requester_user_id: USER_ID, department_id: null, category_id: "c1", event_id: null, kind: "PURCHASE",
  title: "Projector", description: "", currency: "UAH", estimated_amount_minor: 100000, approved_amount_minor: null,
  actual_amount_minor: 0, expected_on: "2027-01-10", status: "DRAFT", status_reason: null, policy_id: null,
  approval_round: 1, submitted_at: null, decided_at: null, version: 3, created_at: "2026-12-01T10:00:00Z", steps: [], ...over,
}) as FinanceRequest;
const FINANCE = [...ADMIN, "finance.manage_policies"];
const categories = [{ id: "c1", name: "Hardware", archived: false }];

describe("finance", () => {
  it("parses signed adjustment amounts", () => {
    expect(parseSigned("-12,50", "UAH")).toBe(-1250);
    expect(parseSigned("3", "UAH")).toBe(300);
    expect(parseSigned("-0", "UAH")).toBeNull();
  });

  it("counts minor units by currency", () => {
    expect([parseAmount("1000", "JPY"), parseAmount("10.5", "JPY"), parseAmount("1.234", "KWD")]).toEqual([1000, null, 1234]);
    expect([toInput(1000, "JPY"), toInput(1234, "KWD"), toInput(1234, "UAH")]).toEqual(["1000", "1.234", "12.34"]);
    expect(formatMoney(1000, "JPY", "en")).toBe("JP¥1,000");
  });

  it("offers a payout only for what is still owed", async () => {
    const open = (over: Partial<FinanceRequest>) => signedIn(mockServer(), FINANCE)
      .on("GET /finance/requests/q1", request({ requester_user_id: OTHER_ID, status: "APPROVED", kind: "REIMBURSEMENT", ...over }))
      .on("GET /finance/requests/q1/expenses", []).on("GET /finance/requests/q1/adjustments", []).on("GET /finance/tax-rules", []);
    open({ payout_status: "PAID", actual_amount_minor: 7500, paid_out_minor: 6000, owed_minor: 1500 });
    const { unmount } = renderApp("/finance/q1");
    expect(await screen.findByText("Still owed")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Mark paid" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reconcile" })).toBeNull();
    unmount();
    open({ payout_status: "PAID", actual_amount_minor: 7500, paid_out_minor: 7500, owed_minor: 0 });
    renderApp("/finance/q1");
    expect(await screen.findByRole("button", { name: "Reconcile" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Mark paid" })).toBeNull();
  });

  it("enters an invoice for an approved purchase in that purchase's currency", async () => {
    const page = (items: object[]) => ({ items, total: items.length, limit: 20, offset: 0 });
    const server = signedIn(mockServer(), FINANCE)
      .on("GET /finance/cost-centers", []).on("GET /finance/projects", []).on("GET /finance/exchange-rates", page([]))
      .on("GET /finance/invoices", page([]))
      .on("GET /finance/requests", page([request({ status: "APPROVED", currency: "JPY" })]))
      .on("POST /finance/invoices", { id: "i1" });
    renderApp("/finance?tab=ops");
    await screen.findByRole("option", { name: "Projector" });
    await userEvent.selectOptions(screen.getByLabelText("For request"), "Projector");
    await userEvent.type(screen.getByLabelText("Invoice #"), "7");
    await userEvent.type(screen.getByLabelText("Vendor"), "Vendor");
    await userEvent.type(screen.getByLabelText("Amount (JPY)"), "1000");
    await userEvent.click(screen.getByRole("button", { name: /new invoice|add invoice/i }));
    await waitFor(() => expect(server.called("POST", "/finance/invoices")[0]?.body)
      .toMatchObject({ request_id: "q1", currency: "JPY", amount_minor: 1000 }));
  });

  it("preserves exact decimal minor units and rejects unsafe amounts", () => {
    expect(parseAmount("1 250,50", "UAH")).toBe(125050);
    expect(parseAmount("90071992547409.91", "UAH")).toBe(Number.MAX_SAFE_INTEGER);
    expect(parseAmount("90071992547409.92", "UAH")).toBeNull();
    expect(parseSigned("-90071992547409.92", "UAH")).toBeNull();
    expect(parseNonNegative("9".repeat(400), "UAH")).toBeNull();
  });

  it("edits a draft with If-Match and recovers from a concurrent change", async () => {
    let version = 3;
    const server = signedIn(mockServer())
      .on("GET /finance/requests/q1", () => request({ version }))
      .on("GET /finance/categories", categories)
      .on("PATCH /finance/requests/q1", error(412, "precondition_failed"));
    renderApp("/finance/q1");
    await userEvent.click(await screen.findByRole("button", { name: "Edit draft" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByText(/updated elsewhere/)).toBeInTheDocument();
    expect(server.called("PATCH", "/finance/requests/q1")[0].headers["If-Match"]).toBe('"3"');
    version = 4;
    server.on("PATCH /finance/requests/q1", request({ version: 5 }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Reload latest data" }));
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Save" })).toBeEnabled());
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(server.called("PATCH", "/finance/requests/q1")[1]?.headers["If-Match"]).toBe('"4"'));
  });

  it("opens the tab named in the URL", async () => {
    const server = signedIn(mockServer(), ADMIN).on("GET /finance/requests", { items: [], total: 0, limit: 20, offset: 0 });
    renderApp("/finance?tab=all");
    expect(await screen.findByRole("tab", { name: "All requests" })).toHaveAttribute("aria-selected", "true");
    await waitFor(() => expect(server.called("GET", "/finance/requests")[0].query.get("awaiting_my_approval")).toBeNull());
  });

  it("warns that a calculation from an unverified tax rule is only an estimate", async () => {
    const server = signedIn(mockServer(), EMPLOYEE)
      .on("GET /finance/tax-rules", [{ id: "t1", country_code: "UA", regime: "VAT", name: "VAT", version: 1, effective_from: "2026-01-01", effective_to: null, rate_percent: "20", fixed_fee_minor: 0, currency: "UAH", is_verified_legal: false, legal_source: null, active: true, created_at: "2026-01-01T00:00:00Z" }])
      .on("POST /finance/tax/calculate", { rule_id: "t1", version: 1, country_code: "UA", regime: "VAT", effective_from: "2026-01-01", effective_to: null, rate_percent: "20", fixed_fee_minor: 0, taxable_minor: 10000, tax_minor: 2000, total_minor: 12000, currency: "UAH", is_verified_legal: false, unverified_warning: "x" });
    renderApp("/finance?tab=tax");
    await userEvent.type(await screen.findByLabelText(/^Amount/), "100");
    await userEvent.click(screen.getByRole("button", { name: "Calculate" }));
    expect(await screen.findByText(/internal planning estimates only/)).toBeInTheDocument();
    expect(server.called("POST", "/finance/tax/calculate")[0].body).toMatchObject({ country_code: "UA", amount_minor: 10000, currency: "UAH" });
  });

  it("records a refund with a positive amount and a reason", async () => {
    const server = signedIn(mockServer(), [...ADMIN, "finance.manage_policies"])
      .on("GET /finance/requests/q1", request({ requester_user_id: "someone-else", status: "COMPLETED", approved_amount_minor: 100000, actual_amount_minor: 90000 }))
      .on("GET /finance/requests/q1/expenses", [])
      .on("GET /finance/requests/q1/adjustments", [])
      .on("POST /finance/requests/q1/adjustments", { status: 201, body: {} });
    renderApp("/finance/q1");
    await userEvent.click(await screen.findByRole("button", { name: "Record adjustment / refund" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.selectOptions(within(dialog).getByLabelText("Kind"), "REFUND");
    await userEvent.type(within(dialog).getByLabelText(/^Amount/), "50");
    await userEvent.type(within(dialog).getByLabelText(/^Reason/), "Returned a cable");
    await userEvent.click(within(dialog).getByRole("button", { name: "Record" }));
    await waitFor(() => expect(server.called("POST", "/finance/requests/q1/adjustments")[0]?.body).toEqual({ kind: "REFUND", amount_minor: 5000, currency: "UAH", reason: "Returned a cable" }));
  });
});
