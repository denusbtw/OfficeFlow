// Release criterion "the employee interface is responsive" (spec 35, Frontend): an employee on a
// phone-sized screen finds an invitation, answers it and orders lunch without horizontal scrolling.
import { type Page, expect, test } from "@playwright/test";
import { Org, PASSWORD, daysFromNow } from "../lib/world";

const PHONE = { width: 390, height: 844 };

async function noHorizontalScroll(page: Page, where: string) {
  const { scroll, width } = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, width: window.innerWidth }));
  expect(scroll, `horizontal overflow on ${where}`).toBeLessThanOrEqual(width);
}

test("K: employee on a phone answers an invitation and orders lunch", async ({ browser }) => {
  const org = await Org.create("Mobile");
  const dept = await org.department("Support");
  const om = await org.add("om", "Oleh Office", [{ role: "office_manager" }], "Support");
  const emp = await org.add("emp", "Ivanna Support", [], "Support");

  const ev = await org.owner.post("events", { title: "Support team retro", category: "meeting", capabilities: ["rsvp"], starts_at: daysFromNow(5, 10).toISOString(), ends_at: daysFromNow(5, 11).toISOString(), visibility: "ORGANIZATION" });
  await org.owner.post(`events/${ev.id}/invitations`, { department_ids: [dept] });
  await org.owner.post(`events/${ev.id}/publish`);
  const vendor = await om.post("food/vendors", { name: "Pizza Corner", kind: "RESTAURANT", currency: "UAH", min_order_minor: 0, delivery_fee_minor: 0 });
  await om.post(`food/vendors/${vendor.id}/menu`, { name: "Margherita", category: "Pizza", price_minor: 22_000, dietary_labels: [] });
  const session = await om.post("food/sessions", { title: "Friday lunch", vendor_ids: [vendor.id], vendor_policy: "SINGLE", funding: "COMPANY", deadline_at: daysFromNow(2, 9).toISOString() });
  expect(session.status).toBe("OPEN");

  const context = await browser.newContext({ viewport: PHONE, isMobile: true, hasTouch: true });
  const login = await context.request.post("/api/v1/auth/login", { data: { email: emp.email, password: PASSWORD } });
  expect(login.status()).toBe(200);
  await context.addInitScript((o) => window.localStorage.setItem("officeflow.org", o), org.id);
  const page = await context.newPage();

  await page.goto("/");
  await expect(page.locator("#main")).toBeVisible();
  await noHorizontalScroll(page, "dashboard");
  // Navigation collapses into a menu button on a narrow screen.
  const menu = page.getByRole("button", { name: /^Menu: / });
  await expect(menu).toHaveAttribute("aria-expanded", "false");
  await menu.tap();
  await expect(menu).toHaveAttribute("aria-expanded", "true");
  await page.getByRole("link", { name: "Events", exact: true }).tap();
  await expect(page).toHaveURL(/\/events$/);
  await page.getByRole("link", { name: "Support team retro" }).click();
  await expect(page.getByRole("heading", { name: "Support team retro" })).toBeVisible();
  await noHorizontalScroll(page, "event detail");
  const going = page.getByRole("group", { name: "RSVP" }).getByRole("button", { name: "Going", exact: true });
  await going.tap();
  await expect(going).toHaveAttribute("aria-pressed", "true");

  await page.goto(`/food/${session.id}`);
  await expect(page.getByRole("heading", { name: "Friday lunch" })).toBeVisible();
  await page.getByLabel("Quantity of Margherita").fill("1");
  await page.getByRole("button", { name: "Save" }).tap();
  await expect(page.getByText("1 × Margherita")).toBeVisible();
  await noHorizontalScroll(page, "food session");

  const parts = await org.owner.get(`events/${ev.id}/participants`);
  expect(parts.items.find((p: { user_id: string }) => p.user_id === emp.userId).rsvp_status).toBe("ACCEPTED");
  // Voice users must be able to target the visible localized label as well.
  await page.evaluate(() => localStorage.setItem("officeflow.locale", "uk"));
  await page.reload();
  const ukMenu = page.getByRole("button", { name: /^Меню: / });
  await expect(ukMenu).toHaveText("Меню");
  await ukMenu.tap();
  await expect(ukMenu).toHaveAttribute("aria-expanded", "true");
  await context.close();
});
