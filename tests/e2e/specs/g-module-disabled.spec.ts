// Scenario G (spec 28.4): the administrator turns Food Orders off. The interface hides it and the
// API refuses it (the server decides; hiding a menu item is not authorization). Turning it back on
// restores access to the data, which was never deleted.
import { expect, test } from "@playwright/test";
import { Org, browserAs, daysFromNow, items } from "../lib/world";

test("G: disabling Food Orders closes UI and API", async ({ browser }) => {
  const org = await Org.create("Modules");
  const om = await org.add("om", "Marta Office", [{ role: "office_manager" }]);
  const emp = await org.add("emp", "Ivan Employee", []);
  const v = await om.post("food/vendors", { name: "Canteen", kind: "CAFETERIA", currency: "UAH", min_order_minor: 0, delivery_fee_minor: 0 });
  await om.post(`food/vendors/${v.id}/menu`, { name: "Borscht", category: "Soup", price_minor: 9_000, dietary_labels: [] });
  const fs = await om.post("food/sessions", { title: "Tuesday lunch", vendor_ids: [v.id], vendor_policy: "SINGLE", funding: "EMPLOYEE", deadline_at: daysFromNow(2, 9).toISOString() });

  // Administrator switches the module off in the UI.
  const admin = await browserAs(browser, org.owner);
  await admin.page.goto("/admin");
  await admin.page.getByRole("tab", { name: "Modules" }).click();
  const foodRow = admin.page.locator("li", { has: admin.page.getByText("Food", { exact: true }) });
  await foodRow.getByRole("switch").click(); // controlled switch: state follows the server response
  await admin.page.getByRole("dialog").getByRole("button", { name: "Turn off" }).click();
  await expect(foodRow.getByRole("switch")).not.toBeChecked();

  // Employee: no menu entry, a direct link explains the module is off.
  const e = await browserAs(browser, emp);
  await e.page.goto("/");
  await expect(e.page.getByRole("navigation", { name: "Main" })).toBeVisible();
  await expect(e.page.getByRole("link", { name: "Food orders" })).toHaveCount(0);
  await e.page.goto(`/food/${fs.id}`);
  await expect(e.page.getByRole("alert")).toContainText("This module is turned off for your organization.");

  // The event builder drops the Food step for a template that normally has it.
  const o = await browserAs(browser, om);
  await o.page.goto("/events/new");
  await o.page.getByRole("radio", { name: /Corporate party/ }).check();
  await expect(o.page.getByRole("list", { name: "Steps" })).not.toContainText("Food");

  // API: every food endpoint is refused with an explicit code, also for the office manager.
  for (const [who, method, path, body] of [
    [emp, "GET", "food/sessions", undefined],
    [emp, "PUT", `food/sessions/${fs.id}/my-order`, { lines: [] }],
    [om, "POST", "food/sessions", { title: "x", vendor_ids: [v.id], vendor_policy: "SINGLE", funding: "EMPLOYEE", deadline_at: daysFromNow(3, 9).toISOString() }],
    [om, "GET", "food/vendors", undefined],
  ] as const) {
    const r = await who.call(method, path, body);
    expect(r.status, `${method} ${path}`).toBe(403);
    expect(r.body.error.code).toBe("module_disabled");
  }
  // Other modules keep working.
  expect((await emp.call("GET", "events")).status).toBe(200);

  // Back on: the existing session is still there.
  await foodRow.getByRole("switch").click();
  await expect(foodRow.getByRole("switch")).toBeChecked();
  expect(items(await emp.get("food/sessions")).map((s: any) => s.id)).toContain(fs.id);
});
