// Scenario C (spec 28.4) / Demo 3: a group lunch with no event. Two vendors (vendor policy
// MULTIPLE), several items, a shared item split between two people, a company allowance, the
// deadline enforced when ordering closes, consolidation per vendor and the organizer summary.
import { expect, test } from "@playwright/test";
import { Org, browserAs, daysFromNow, items } from "../lib/world";

test("C: independent group lunch with shared item, deadline and per-vendor summary", async ({ browser }) => {
  const org = await Org.create("Lunch");
  const om = await org.add("om", "Marta Office", [{ role: "office_manager" }]);
  const emp1 = await org.add("emp1", "Ivan Eater", []);
  const emp2 = await org.add("emp2", "Olha Eater", []);
  const pizza = await om.post("food/vendors", { name: "Pizza Napoli", kind: "RESTAURANT", currency: "UAH", min_order_minor: 0, delivery_fee_minor: 10_000 });
  const sushi = await om.post("food/vendors", { name: "Sushi Bar", kind: "RESTAURANT", currency: "UAH", min_order_minor: 0, delivery_fee_minor: 6_000 });
  const margherita = await om.post(`food/vendors/${pizza.id}/menu`, { name: "Margherita", category: "Pizza", price_minor: 30_000, dietary_labels: ["vegetarian"] });
  const cola = await om.post(`food/vendors/${pizza.id}/menu`, { name: "Cola 1L", category: "Drinks", price_minor: 5_000, dietary_labels: [] });
  const set = await om.post(`food/vendors/${sushi.id}/menu`, { name: "Salmon set", category: "Sushi", price_minor: 40_000, dietary_labels: [] });

  // Organizer opens the session in the UI.
  const { page } = await browserAs(browser, om);
  await page.goto("/food");
  await page.getByRole("button", { name: "New food order" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Title").fill("Friday lunch");
  await dialog.getByRole("checkbox", { name: /Pizza Napoli/ }).check();
  await dialog.getByRole("checkbox", { name: /Sushi Bar/ }).check();
  await dialog.getByLabel("Who pays").selectOption("MIXED");
  await dialog.getByLabel(/^Allowance per person/).fill("250");
  const deadline = new Date(daysFromNow(2, 9).getTime() + 2 * 3600_000).toISOString().slice(0, 16);
  await dialog.getByLabel(/^Orders close/).fill(deadline);
  await dialog.getByRole("button", { name: "Open for orders" }).click();
  await page.getByRole("link", { name: "Friday lunch" }).click();
  const sessionId = page.url().split("/").pop()!;
  const fs = await om.get(`food/sessions/${sessionId}`);
  expect(fs).toMatchObject({ status: "OPEN", event_id: null, vendor_policy: "MULTIPLE", funding: "MIXED", company_allowance_minor: 25_000 });

  // Employee 1 orders two pizzas and shares two colas with employee 2, in the UI.
  const e1 = await browserAs(browser, emp1);
  await e1.page.goto(`/food/${sessionId}`);
  await e1.page.getByLabel("Quantity of Margherita").fill("2");
  await e1.page.getByRole("button", { name: "Save" }).click();
  await expect(e1.page.getByText("2 × Margherita")).toBeVisible();
  await e1.page.locator("li", { hasText: "Cola 1L" }).getByRole("button", { name: "Share" }).click();
  const share = e1.page.getByRole("dialog");
  await share.getByLabel("Quantity").fill("2");
  await share.getByRole("checkbox", { name: "Olha Eater" }).check();
  await share.getByRole("button", { name: "Share" }).click();
  await expect(e1.page.getByText("Shared: 2 × Cola 1L")).toBeVisible();

  // Employee 2 orders from the other vendor (API).
  await emp2.ok("PUT", `food/sessions/${sessionId}/my-order`, { lines: [{ menu_item_id: set.id, quantity: 1 }] });
  const o2 = await emp2.get(`food/sessions/${sessionId}/my-order`);
  expect(o2.shared.map((s: any) => [s.name, s.my_share_minor])).toEqual([["Cola 1L", 5_000]]);

  // Deadline: once ordering is closed, changes are refused by the API, not only hidden in the UI.
  await page.reload();
  await page.getByRole("button", { name: "Close ordering" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Close ordering" }).click();
  await expect(page.locator(".page-head .badge").first()).toHaveText(/locked/i);
  const late = await emp2.call("PUT", `food/sessions/${sessionId}/my-order`, { lines: [{ menu_item_id: margherita.id, quantity: 1 }] });
  expect(late.status).toBe(409);

  // Consolidation: finalize -> one fulfilment group per vendor with correct totals.
  await page.getByRole("button", { name: "Finalize" }).click();
  const sm = await om.get(`food/sessions/${sessionId}/summary`);
  const groups = Object.fromEntries(sm.groups.map((g: any) => [g.vendor_name, g]));
  expect(Object.keys(groups).sort()).toEqual(["Pizza Napoli", "Sushi Bar"]);
  // items: 2*300 + 2*50 (shared) + 400 = 1100 UAH; delivery 100 + 60
  expect(sm.total_minor).toBe(110_000 + 16_000);
  expect(sm.company_total_minor + sm.employee_total_minor).toBe(sm.total_minor);
  expect(sm.company_total_minor).toBeLessThanOrEqual(2 * 25_000); // allowance caps the company share
  expect(sm.participants_total).toBe(2);
  await expect(page.getByRole("heading", { name: "Organizer summary", exact: true })).toBeVisible();
  await expect(page.locator(".subcard", { hasText: "Pizza Napoli" })).toBeVisible();
  await expect(page.locator(".subcard", { hasText: "Sushi Bar" })).toBeVisible();

  // The session is independent: it is not linked to any event and no event was created.
  expect(items(await om.get("events")).length).toBe(0);
});
