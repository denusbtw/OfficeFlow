import { expect, test } from "@playwright/test";
import { Org, browserAs, daysFromNow, iso } from "../lib/world";

// L: an organizer moves a published event from its page.
test("L: a published event is rescheduled from the product", async ({ browser }) => {
  const org = await Org.create("L");
  const ev = await org.owner.post("events", { title: "Offsite", category: "meeting", starts_at: iso(daysFromNow(5, 8)), ends_at: iso(daysFromNow(5, 10)) });
  await org.owner.post(`events/${ev.id}/publish`);

  const { page } = await browserAs(browser, org.owner);
  await page.goto(`/events/${ev.id}`);
  await page.getByRole("button", { name: "Reschedule" }).click();
  const dialog = page.getByRole("dialog");
  const day = daysFromNow(9, 8).toISOString().slice(0, 10);
  await dialog.getByLabel("New start").fill(`${day}T14:00`);
  await dialog.getByLabel("New end").fill(`${day}T16:00`);
  await dialog.getByRole("button", { name: "Reschedule" }).click();
  await expect(page.getByText("Event rescheduled.")).toBeVisible();

  const after = await org.owner.get(`events/${ev.id}`);
  expect(after.starts_at.slice(0, 10)).toBe(day);
  expect(after.status).toBe("SCHEDULED");
});
