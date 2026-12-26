import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { FoodSession } from "../api/types";
import { groupActions } from "../pages/food/Summary";
import { EMPLOYEE, OTHER_ID, USER_ID, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { mockServer } from "./server";

const session = (over: Partial<FoodSession> = {}) => ({
  id: "f1", organizer_user_id: OTHER_ID, title: "Friday pizza", event_id: null, audience: "ORGANIZATION", department_id: null,
  currency: "UAH", deadline_at: new Date(Date.now() + 86400000).toISOString(), delivery_at: null, vendor_policy: "SINGLE",
  funding: "EMPLOYEE", company_allowance_minor: null, threshold_percent: null, finance_category_id: null, finance_request_id: null,
  status: "OPEN", status_reason: null, vendor_ids: ["v1"], ...over,
}) as FoodSession;
const vendor = { id: "v1", name: "Pizza Place", kind: "RESTAURANT", currency: "UAH", min_order_minor: 0, delivery_fee_minor: 0, integration: "MANUAL", status: "ACTIVE" };
const item = { id: "m1", vendor_id: "v1", category: "pizza", name: "Margherita", description: "", price_minor: 25000, dietary_labels: [], allergens: ["gluten", "milk"], available: true };
const line = (id: string, name: string) => ({ menu_item_id: id, vendor_id: "v1", name, quantity: 1, unit_price_minor: 25000, total_minor: 25000, note: "" });

function setup(lines: unknown[] = [], fs = session(), perms = EMPLOYEE) {
  return signedIn(mockServer(), perms)
    .on("GET /food/sessions/f1", fs)
    .on("GET /food/vendors", [vendor])
    .on("GET /food/vendors/v1/menu", [item])
    .on("GET /food/sessions/f1/my-order", { session_id: "f1", currency: "UAH", lines, shared: [], items_minor: 0, note: "" });
}

describe("food ordering", () => {
  it("shows allergens and can hide dishes that contain one", async () => {
    setup();
    renderApp("/food/f1");
    expect(await screen.findByText(/Allergens: gluten, milk/)).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Exclude allergen"), "milk");
    expect(screen.queryByText("Margherita")).toBeNull();
  });

  it("drops a saved dish that is no longer available instead of resending it", async () => {
    const server = setup([line("m1", "Margherita"), line("gone", "Old soup")])
      .on("PUT /food/sessions/f1/my-order", { session_id: "f1", currency: "UAH", lines: [line("m1", "Margherita")], shared: [], items_minor: 25000, note: "" });
    renderApp("/food/f1");
    expect(await screen.findByText(/No longer available: Old soup/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(server.called("PUT", "/food/sessions/f1/my-order")[0]?.body).toEqual({ lines: [{ menu_item_id: "m1", quantity: 1 }] }));
  });

  it("keeps showing a closed order in full after its dish left the menu", async () => {
    setup([line("m1", "Margherita"), line("gone", "Old soup")], session({ status: "COMPLETED" }));
    renderApp("/food/f1");
    expect(await screen.findByText(/1 × Old soup/)).toBeInTheDocument();
    expect(screen.getByText("Items").closest("p")).toHaveTextContent(/500/);
  });

  it("shows dietary notes to the organizer and sends a refund with a retry key", async () => {
    const fs = session({ organizer_user_id: USER_ID, status: "COMPLETED" });
    const dish = { menu_item_id: "m1", name: "Margherita", quantity: 2, unit_price_minor: 25000, total_minor: 50000, notes: ["1 x no nuts"] };
    const group = { id: "g1", vendor_id: "v1", vendor_name: "Pizza Place", status: "DELIVERED", ineligible_reasons: [], participants: 1, subtotal_minor: 50000, delivery_fee_minor: 0, total_minor: 50000, delivered_amount_minor: 50000, refund_minor: 0, adjustments: [], external_ref: null, lines: [dish] };
    const server = setup([], fs)
      .on("GET /food/sessions/f1/summary", { session: fs, participants_total: 1, groups: [group], participants: [], total_minor: 50000, company_total_minor: 0, employee_total_minor: 50000 })
      .on("POST /food/groups/g1/refund", { status: 204 });
    renderApp("/food/f1");
    expect(await screen.findByText("1 x no nuts")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Record refund" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText(/Refund amount/), "100");
    await userEvent.click(within(dialog).getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(server.called("POST", "/food/groups/g1/refund")[0]?.headers["Idempotency-Key"]).toMatch(/^food-refund-/));
  });

  it("offers only the group actions the server accepts", () => {
    expect(groupActions("LOCKED", "PENDING")).toEqual(["drop"]);
    expect(groupActions("READY_FOR_SUBMISSION", "PENDING")).toEqual(["submit"]);
    expect(groupActions("SUBMITTED", "CONFIRMED")).toContain("partial-deliver");
    expect(groupActions("COMPLETED", "DELIVERED")).toEqual(["refund"]);
    expect(groupActions("COMPLETED", "REFUNDED")).toEqual([]);
  });

  it("records a partial delivery in minor units", async () => {
    const fs = session({ organizer_user_id: USER_ID, status: "SUBMITTED" });
    const group = { id: "g1", vendor_id: "v1", vendor_name: "Pizza Place", status: "CONFIRMED", ineligible_reasons: [], participants: 1, subtotal_minor: 25000, delivery_fee_minor: 0, total_minor: 25000, delivered_amount_minor: null, refund_minor: 0, adjustments: [], external_ref: null, lines: [] };
    const server = setup([], fs)
      .on("GET /food/sessions/f1/summary", { session: fs, participants_total: 1, groups: [group], participants: [], total_minor: 25000, company_total_minor: 0, employee_total_minor: 25000 })
      .on("POST /food/groups/g1/partial-deliver", { status: 204 });
    renderApp("/food/f1");
    await userEvent.click(await screen.findByRole("button", { name: "Partial delivery" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText(/Delivered amount/), "300");
    expect(within(dialog).getByRole("button", { name: "Confirm" })).toBeDisabled();
    await userEvent.clear(within(dialog).getByLabelText(/Delivered amount/));
    await userEvent.type(within(dialog).getByLabelText(/Delivered amount/), "200");
    await userEvent.click(within(dialog).getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(server.called("POST", "/food/groups/g1/partial-deliver")[0]?.body).toEqual({ note: null, delivered_amount_minor: 20000 }));
  });

  it("guards vendor administration and lets a coordinator add a dish", async () => {
    signedIn(mockServer()).on("GET /food/vendors", [vendor]);
    const first = renderApp("/food/vendors");
    expect(await screen.findByText(/do not have access|permission/i)).toBeInTheDocument();
    first.unmount();
    const server = setup([], session(), [...EMPLOYEE, "food.manage_vendors"])
      .on("POST /food/vendors/v1/menu", { status: 201, body: item });
    renderApp("/food/vendors");
    await userEvent.click(await screen.findByRole("button", { name: "Menu" }));
    await userEvent.click(screen.getByRole("button", { name: "Add menu item" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText(/^Name/), "Calzone");
    await userEvent.type(within(dialog).getByLabelText(/^Price/), "150,50");
    await userEvent.type(within(dialog).getByLabelText(/^Allergens/), "gluten, egg");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(server.called("POST", "/food/vendors/v1/menu")[0]?.body).toMatchObject({ name: "Calzone", price_minor: 15050, allergens: ["gluten", "egg"] }));
  });
});
