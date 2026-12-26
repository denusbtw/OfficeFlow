import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { isoToZoned } from "../app/time";
import { checkContract, contractServer, page, uuid } from "./contract";
import { ADMIN, EMPLOYEE, OTHER_ID, USER_ID, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error } from "./server";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  checkContract();
});

const S = uuid(1);
const PIZZA = uuid(2);
const SUSHI = uuid(3);
const MARGHERITA = uuid(4);
const SALES = uuid(5);
const GROUP = uuid(6);
const CATEGORY = uuid(7);
const hours = (n: number) => new Date(Date.now() + n * 3600_000).toISOString();
const session = (over: object = {}) => ({
  id: S, organizer_user_id: USER_ID, title: "Friday lunch", vendor_ids: [PIZZA], vendor_policy: "SINGLE", funding: "EMPLOYEE", status: "OPEN",
  status_reason: null, company_allowance_minor: null, threshold_percent: null, currency: "UAH", deadline_at: hours(5), delivery_at: null,
  audience: "ORGANIZATION", department_id: null, event_id: null, finance_request_id: null, ...over,
});
const vendor = (id: string, name: string) => ({
  id, name, kind: "RESTAURANT", currency: "UAH", min_order_minor: 0, delivery_fee_minor: 5000, integration: "MANUAL", status: "ACTIVE",
});
const dish = {
  id: MARGHERITA, vendor_id: PIZZA, name: "Margherita", category: "Pizza", description: "", price_minor: 20000, dietary_labels: [], allergens: [], available: true,
};
const summary = (total: number, status = "PENDING", sessionStatus = "OPEN") => ({
  session: session({ status: sessionStatus }), participants_total: 1, total_minor: total, company_total_minor: 0, employee_total_minor: total,
  groups: [{
    id: GROUP, vendor_id: PIZZA, vendor_name: "Pizza Place", status, subtotal_minor: total, delivery_fee_minor: 5000, refund_minor: 0,
    delivered_amount_minor: null, external_ref: null, ineligible_reasons: [],
    lines: [{ menu_item_id: MARGHERITA, name: "Margherita", quantity: 1, unit_price_minor: 20000, total_minor: total, notes: [] }],
  }],
  participants: [{ user_id: OTHER_ID, total_minor: total, company_pays_minor: 0, employee_pays_minor: total }],
});
const order = { session_id: S, lines: [], shared: [] };
const members = page([
  { membership_id: uuid(40), user_id: USER_ID, full_name: "Olena", email: "o@acme.test", department_id: null, status: "ACTIVE", roles: [] },
  { membership_id: uuid(41), user_id: OTHER_ID, full_name: "Taras", email: "t@acme.test", department_id: null, status: "ACTIVE", roles: [] },
], 200);

const start = (perms = ADMIN) => signedIn(contractServer(), perms).on("GET /food/sessions", [session()])
  .on("GET /food/vendors", [vendor(PIZZA, "Pizza Place"), vendor(SUSHI, "Sushi Bar")]).on("GET /departments", [{ id: SALES, name: "Sales", parent_id: null }])
  .on("GET /finance/categories", [{ id: CATEGORY, name: "Meals", archived: false }]).on("GET /organizations/current/members", members)
  .on(`GET /food/sessions/${S}`, session()).on(`GET /food/vendors/${PIZZA}/menu`, [dish]).on(`GET /food/sessions/${S}/my-order`, order)
  .on(`GET /food/sessions/${S}/summary`, summary(20000));
const press = async (name: string | RegExp) => userEvent.click(await screen.findByRole("button", { name }));
const fill = (label: string | RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const dialog = async () => within(await screen.findByRole("dialog"));

describe("food orders", () => {
  it("filters by status and opens a new order with a future deadline", async () => {
    const server = start().on("POST /food/sessions", session());
    renderApp("/food");
    expect(await screen.findByRole("link", { name: "Friday lunch" })).toHaveAttribute("href", `/food/${S}`);
    await userEvent.selectOptions(screen.getByLabelText("Status"), "");
    await waitFor(() => expect(server.called("GET", "/food/sessions").at(-1)?.query.get("status")).toBeNull());
    await press("New food order");
    fill(/^Title/, "Team dinner");
    await userEvent.click(await screen.findByRole("checkbox", { name: /Pizza Place/ }));
    await userEvent.click(screen.getByRole("checkbox", { name: /Sushi Bar/ }));
    await userEvent.selectOptions(screen.getByLabelText("Who pays"), "MIXED");
    fill(/^Allowance/, "100");
    await userEvent.selectOptions(await screen.findByLabelText("Expense category"), await screen.findByRole("option", { name: "Meals" }));
    await userEvent.selectOptions(screen.getByLabelText("Who can order"), await screen.findByRole("option", { name: "Sales" }));
    const create = (await dialog()).getByRole("button", { name: "Open for orders" });
    fill(/^Orders close/, isoToZoned(hours(-2), "Europe/Kyiv"));
    expect(create).toBeDisabled();
    expect(screen.getByText("Orders must close in the future.")).toBeInTheDocument();
    fill(/^Orders close/, "2099-01-10T12:00");
    fill(/^Delivery time/, "2099-01-10T11:00");
    expect(create).toBeDisabled();
    fill(/^Delivery time/, "2099-01-10T13:00");
    fill("Minimum participation, %", "50");
    await userEvent.click(create);
    expect(await screen.findByText("Food order opened")).toBeInTheDocument();
    const call = server.called("POST", "/food/sessions")[0];
    expect(call.headers["Idempotency-Key"]).toMatch(/^food-/);
    expect(call.body).toEqual({
      title: "Team dinner", vendor_ids: [PIZZA, SUSHI], vendor_policy: "MULTIPLE", funding: "MIXED", company_allowance_minor: 10000,
      deadline_at: "2099-01-10T10:00:00.000Z", delivery_at: "2099-01-10T11:00:00.000Z", threshold_percent: 50, audience: "DEPARTMENT",
      department_id: SALES, finance_category_id: CATEGORY,
    });
  });

  it("takes no quantity before the saved order is loaded, so that a save cannot drop it", async () => {
    let load!: () => void;
    const loaded = new Promise<void>((resolve) => { load = resolve; });
    const line = { menu_item_id: MARGHERITA, name: "Margherita", quantity: 3, unit_price_minor: 20000, total_minor: 60000 };
    start().on(`GET /food/sessions/${S}/my-order`, async () => { await loaded; return { ...order, lines: [line] }; });
    renderApp(`/food/${S}`);
    const quantity = await screen.findByLabelText("Quantity of Margherita");
    expect(quantity).toBeDisabled();
    load();
    await waitFor(() => expect(quantity).toBeEnabled());
    expect(quantity).toHaveValue(3);
  });

  it("updates the organizer's totals after the own order was saved", async () => {
    const server = start().on(`PUT /food/sessions/${S}/my-order`, () => {
      server.on(`GET /food/sessions/${S}/summary`, summary(40000));
      return { ...order, lines: [{ menu_item_id: MARGHERITA, name: "Margherita", quantity: 2, unit_price_minor: 20000, total_minor: 40000 }] };
    });
    renderApp(`/food/${S}`);
    expect(await screen.findByRole("cell", { name: "Taras" })).toBeInTheDocument();
    fireEvent.change(await screen.findByLabelText("Quantity of Margherita"), { target: { value: "2" } });
    await press("Save");
    expect(await screen.findByText("Order saved")).toBeInTheDocument();
    expect(server.called("PUT", /my-order/)[0].body).toEqual({ lines: [{ menu_item_id: MARGHERITA, quantity: 2 }] });
    const card = screen.getByRole("heading", { name: "Organizer summary" }).closest("section")!;
    await waitFor(() => expect(within(card).getAllByText(/400\.00/).length).toBeGreaterThan(0));
  });

  it("shares a dish with a colleague and removes it for everyone", async () => {
    const shared = { ...order, shared: [{ shared_item_id: uuid(50), menu_item_id: MARGHERITA, name: "Margherita", quantity: 1, weight: 1, my_share_minor: 10000 }] };
    const server = start().on(`POST /food/sessions/${S}/shared-items`, () => {
      server.on(`GET /food/sessions/${S}/my-order`, shared);
      return shared;
    }).on(`DELETE /food/shared-items/${uuid(50)}`, { status: 204 });
    renderApp(`/food/${S}`);
    await press("Share Margherita");
    const d = await dialog();
    expect(d.getByRole("button", { name: "Share" })).toBeDisabled();
    await userEvent.click(await d.findByLabelText("Taras"));
    const before = server.called("GET", `/food/sessions/${S}/summary`).length;
    await userEvent.click(d.getByRole("button", { name: "Share" }));
    expect(await screen.findByText("Shared item added")).toBeInTheDocument();
    await waitFor(() => expect(server.called("GET", `/food/sessions/${S}/summary`).length).toBeGreaterThan(before));
    expect(server.called("POST", /shared-items/)[0].body).toEqual({
      menu_item_id: MARGHERITA, quantity: 1, shares: [{ user_id: USER_ID, weight: 1 }, { user_id: OTHER_ID, weight: 1 }],
    });
    await press("Remove");
    await userEvent.click((await dialog()).getByRole("button", { name: "Remove" }));
    expect(await screen.findByText("Shared item removed")).toBeInTheDocument();
  });

  it("closes, finalizes and cancels as the server allows", async () => {
    const server = start().on(`POST /food/sessions/${S}/close`, session({ status: "LOCKED" }))
      .on(`POST /food/sessions/${S}/finalize`, error(409, "no_orders", "x"));
    renderApp(`/food/${S}`);
    await press("Close ordering");
    server.on(`GET /food/sessions/${S}`, session({ status: "LOCKED" }));
    await userEvent.click((await dialog()).getByRole("button", { name: "Close ordering" }));
    await press("Finalize");
    await waitFor(() => expect(server.called("POST", /finalize/)).toHaveLength(1));
    server.on(`POST /food/sessions/${S}/cancel`, session({ status: "CANCELLED" })).on(`GET /food/sessions/${S}`, session({ status: "CANCELLED" }));
    await press("Cancel order");
    await userEvent.click((await dialog()).getByRole("button", { name: "Cancel order" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: /Finalize|Cancel order/ })).not.toBeInTheDocument());
  });

  it("replaces a dish of a submitted vendor order", async () => {
    const server = start().on(`GET /food/sessions/${S}`, session({ status: "SUBMITTED" })).on(`GET /food/sessions/${S}/summary`, summary(20000, "SUBMITTED", "SUBMITTED"))
      .on(`POST /food/groups/${GROUP}/substitute`, {}).on(`POST /food/groups/${GROUP}/confirm`, {});
    renderApp(`/food/${S}`);
    await press("Substitute");
    const d = await dialog();
    expect(d.getByRole("button", { name: "Confirm" })).toBeDisabled();
    fill(/^Replacement/, "Funghi");
    fill(/^Price difference/, "-15.50");
    await userEvent.click(d.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByText("Updated")).toBeInTheDocument();
    expect(server.called("POST", /substitute/)[0].body).toEqual({
      original_menu_item_id: MARGHERITA, substitute_name: "Funghi", price_delta_minor: -1550, note: null,
    });
    await press("Record vendor confirmation");
    fill("Vendor reference", "A-17");
    await userEvent.click((await dialog()).getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(server.called("POST", /confirm/)[0]?.body).toEqual({ external_ref: "A-17", note: null }));
  });

  it("gives a participant no organizer controls", async () => {
    const server = start(EMPLOYEE).on(`GET /food/sessions/${S}`, session({ organizer_user_id: OTHER_ID }));
    renderApp(`/food/${S}`);
    expect(await screen.findByLabelText("Quantity of Margherita")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Close ordering" })).not.toBeInTheDocument();
    expect(server.called("GET", /summary/)).toHaveLength(0);
  });
});

describe("vendors", () => {
  it("adds a vendor, changes it and imports nothing by itself", async () => {
    const server = start([...ADMIN, "food.manage_vendors"]).on("POST /food/vendors", vendor(uuid(60), "Cafe")).on(`PATCH /food/vendors/${PIZZA}`, vendor(PIZZA, "Pizza"));
    renderApp("/food/vendors");
    await press("Add vendor");
    fill(/^Name/, "Cafe");
    fill(/^Minimum order/, "abc");
    const save = (await dialog()).getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    fill(/^Minimum order/, "250");
    await userEvent.click(save);
    await waitFor(() => expect(server.called("POST", "/food/vendors")[0]?.body).toEqual({
      name: "Cafe", kind: "RESTAURANT", integration: "MANUAL", currency: "UAH", min_order_minor: 25000, delivery_fee_minor: 0,
    }));
    const row = await screen.findByRole("row", { name: /Pizza Place/ });
    await userEvent.click(within(row).getByRole("button", { name: "Edit" }));
    fill(/^Delivery fee/, "75");
    await userEvent.click((await dialog()).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(server.called("PATCH", `/food/vendors/${PIZZA}`)[0]?.body).toEqual({ name: "Pizza Place", min_order_minor: 0, delivery_fee_minor: 7500 }));
  });
});
