import { expect, test } from "@playwright/test";
import { browserAs, daysFromNow, items, Org } from "../lib/world";

test("O: keyboard selection on the office map books a desk and refreshes availability", async ({ browser }) => {
  const org = await Org.create("Map");
  const desk = await org.owner.post("resources", { resource_type: "WORKSTATION", name: "Window desk", capacity: 1 });
  const { context, page } = await browserAs(browser, org.owner);
  try {
    await page.goto("/resources");
    await page.getByRole("tab", { name: "Office map" }).click();
    await page.getByLabel("Date").fill(daysFromNow(5, 10).toISOString().slice(0, 10));
    await page.getByLabel(/^From/).fill("10:00");
    await page.getByLabel("To", { exact: true }).fill("11:00");
    const node = page.getByRole("button", { name: /Window desk/ });
    await node.press("Enter");
    await expect(node).toHaveAttribute("aria-pressed", "true");
    await page.getByRole("button", { name: "Book", exact: true }).click();
    await page.getByRole("button", { name: "Confirm booking" }).click();
    await expect(page.getByRole("dialog")).toBeHidden();
    await expect(node).toHaveAccessibleName(/busy|unavailable/i);
    const bookings = items(await org.owner.get("bookings", { mine: "true" }));
    expect(bookings.filter((b: any) => b.resource_id === desk.id && b.status === "CONFIRMED")).toHaveLength(1);
  } finally {
    await context.close();
  }
});
