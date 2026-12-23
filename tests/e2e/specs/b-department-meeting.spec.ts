// Scenario B (spec 28.4) / Demo 2: an ordinary department meeting. The template has no food and no
// finance capability, so the builder never asks for them and nothing is created in those modules.
import { expect, test } from "@playwright/test";
import { Org, browserAs, daysFromNow, items } from "../lib/world";

test("B: department meeting without food or finance", async ({ browser }) => {
  const org = await Org.create("Meeting");
  const eng = await org.department("Engineering");
  await org.department("Sales");
  const lead = await org.add("lead", "Dmytro Lead", [{ role: "department_manager", department_id: eng }], "Engineering");
  const dev = await org.add("dev", "Sofiia Dev", [], "Engineering");
  const sales = await org.add("sales", "Roman Sales", [], "Sales");

  const { page } = await browserAs(browser, lead);
  await page.goto("/events/new");
  await page.getByRole("radio", { name: /Department meeting/ }).check();
  // The step list is derived from the template's capabilities: no Food, no Budget.
  const steps = page.getByRole("list", { name: "Steps" });
  await expect(steps).not.toContainText("Food");
  await expect(steps).not.toContainText("Budget");
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByLabel(/^Title/).fill("Sprint planning");
  await page.getByLabel("Visibility").selectOption("DEPARTMENT");
  await page.getByLabel("Department").selectOption({ label: "Engineering" });
  await page.getByLabel("Location type").selectOption("ONLINE");
  await page.getByLabel("Meeting link").fill("https://meet.example.com/sprint-planning");
  await page.getByRole("button", { name: "Next" }).click();
  const local = new Date(daysFromNow(3, 8).getTime() + 2 * 3600_000).toISOString().slice(0, 16);
  await page.getByLabel(/^Starts/).fill(local);
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("radio", { name: "No room" }).check();
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("checkbox", { name: "Engineering" }).check();
  await page.getByRole("button", { name: "Next" }).click();
  // A template without food or budget shows neither in the review.
  await expect(page.locator("dl.review")).not.toContainText("Food");
  await expect(page.locator("dl.review")).not.toContainText("Budget");
  await expect(page.locator("dl.review")).toContainText("None");
  // No approval for this template: the organizer publishes directly.
  await expect(page.getByRole("button", { name: "Save and submit for approval" })).toHaveCount(0);
  await page.getByRole("button", { name: "Save and publish" }).click();
  await expect(page.locator(".error-text")).toHaveCount(0);
  await page.getByRole("button", { name: "Open event" }).click();
  await expect(page.locator(".page-head .badge").first()).toHaveText(/scheduled/i);
  const id = page.url().split("/").pop()!;

  const ev = await lead.get(`events/${id}`);
  expect(ev).toMatchObject({ status: "SCHEDULED", visibility: "DEPARTMENT", department_id: eng, requires_approval: false, location_mode: "ONLINE" });
  expect(ev.capabilities).not.toContain("food");
  expect(ev.capabilities).not.toContain("finance");
  // Nothing was created in the modules the meeting does not use.
  expect(items(await org.owner.get("food/sessions")).filter((s: any) => s.event_id === id)).toHaveLength(0);
  expect(items(await org.owner.get("finance/requests")).filter((r: any) => r.event_id === id)).toHaveLength(0);
  // The department is invited; another department neither is invited nor can read it.
  const parts = (await lead.get(`events/${id}/participants`)).items.map((p: any) => p.user_id);
  expect(parts).toContain(dev.userId);
  expect(parts).not.toContain(sales.userId);
  expect((await sales.call("GET", `events/${id}`)).status).toBe(404);
  expect((await dev.call("GET", `events/${id}`)).status).toBe(200);
});
