import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { FinanceRequest } from "../api/types";
import { parseAmount, parseNonNegative, parseSigned } from "../pages/finance/amount";
import { ADMIN, EMPLOYEE, USER_ID, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error, mockServer } from "./server";

const request = (over: Partial<FinanceRequest> = {}) => ({
  id: "q1", requester_user_id: USER_ID, department_id: null, category_id: "c1", event_id: null, kind: "PURCHASE",
  title: "Projector", description: "", currency: "UAH", estimated_amount_minor: 100000, approved_amount_minor: null,
  actual_amount_minor: 0, expected_on: "2027-01-10", status: "DRAFT", status_reason: null, policy_id: null,
  approval_round: 1, submitted_at: null, decided_at: null, version: 3, created_at: "2026-12-01T10:00:00Z", steps: [], ...over,
}) as FinanceRequest;
const categories = [{ id: "c1", name: "Hardware", archived: false }];

describe("finance", () => {
  it("parses signed adjustment amounts", () => {
    expect(parseSigned("-12,50")).toBe(-1250);
    expect(parseSigned("3")).toBe(300);
    expect(parseSigned("-0")).toBeNull();
  });

  it("preserves exact decimal minor units and rejects unsafe amounts", () => {
    expect(parseAmount("1 250,50")).toBe(125050);
    expect(parseAmount("90071992547409.91")).toBe(Number.MAX_SAFE_INTEGER);
    expect(parseAmount("90071992547409.92")).toBeNull();
    expect(parseSigned("-90071992547409.92")).toBeNull();
    expect(parseNonNegative("9".repeat(400))).toBeNull();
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
