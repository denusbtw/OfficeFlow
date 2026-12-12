// Scenario A (spec 28.4) / Demo 1: universal corporate event from the builder through approval,
// budget approval, room reservation, publication, invitations, RSVP and completion.
import { expect, test } from "@playwright/test";
import { Org, browserAs, daysFromNow } from "../lib/world";

test("A: corporate event - builder, approvals, room, invitations, RSVP, completion", async ({ browser }) => {
  // Arrange (API): an organization with HR, a finance approver, employees, a hall, a budget category
  // and a policy that routes every request to finance.
  const org = await Org.create("Corporate");
  await org.department("People");
  const hr = await org.add("hr", "Hanna HR", [{ role: "event_organizer" }], "People");
  const fin = await org.add("fin", "Fedir Finance", [{ role: "finance_approver" }], "People");
  const emp1 = await org.add("emp1", "Ivan Employee", [], "People");
  const emp2 = await org.add("emp2", "Maria Employee", [], "People");
  const hall = await org.owner.post("resources", { resource_type: "ROOM", name: "Conference hall", capacity: 40 });
  const category = await fin.post("finance/categories", { name: "Team events" });
  await fin.post("finance/policies", {
    name: "Finance signs everything", priority: 10, currency: "UAH", min_amount_minor: 0,
    steps: [{ role: "finance_approver", scope: "ORGANIZATION" }],
  });

  // Act 1 (UI, HR): build the event with the universal builder.
  const { page } = await browserAs(browser, hr);
  await page.goto("/events/new");
  await page.getByRole("radio", { name: /Corporate party/ }).check();
  const next = () => page.getByRole("button", { name: "Next" }).click();
  await next();
  await page.getByLabel(/^Title/).fill("Winter corporate party");
  await page.getByLabel("Capacity").fill("20");
  await next();
  const start = daysFromNow(10, 15);
  // datetime-local in the organization zone (Europe/Kyiv = UTC+2 in winter, +3 in summer)
  const startInput = page.getByLabel(/^Starts/);
  const local = new Date(start.getTime() + 2 * 3600_000).toISOString().slice(0, 16);
  await startInput.fill(local);
  await next();
  await page.getByRole("radio", { name: /Conference hall/ }).check();
  await next();
  await next(); // no food session for this one (food is optional; Demo 3 covers food)
  await page.getByRole("checkbox", { name: "Prepare an expense request" }).check();
  await page.getByLabel("Category").selectOption({ label: "Team events" });
  await page.getByLabel(/^Estimated amount/).fill("30000");
  await next();
  await page.getByRole("checkbox", { name: "People" }).check();
  await next();
  await expect(page.getByText("1 department(s), 0 person(s)")).toBeVisible();
  await page.getByRole("button", { name: "Save and submit for approval" }).click();
  await expect(page.getByRole("heading", { name: "Event builder" })).toBeVisible();
  await expect(page.locator(".error-text")).toHaveCount(0);
  await page.getByRole("button", { name: "Open event" }).click();
  await expect(page.getByRole("heading", { name: "Winter corporate party" })).toBeVisible();
  const eventId = page.url().split("/").pop()!;

  // Assert (API): one event, pending approval, with its room booking and a pending expense request.
  const ev = await hr.get(`events/${eventId}`);
  expect(ev.status).toBe("PENDING_APPROVAL");
  expect(ev.capacity).toBe(20);
  const bookings = (await hr.get("bookings", { mine: "true" })).items.filter((b: any) => b.event_id === eventId);
  expect(bookings).toHaveLength(1);
  expect(bookings[0].resource_id).toBe(hall.id);
  const reqs = (await hr.get("finance/requests", { mine: "true" })).items.filter((r: any) => r.event_id === eventId);
  expect(reqs).toHaveLength(1);
  expect(reqs[0]).toMatchObject({ status: "PENDING_APPROVAL", estimated_amount_minor: 3_000_000, category_id: category.id });

  // The organizer cannot approve their own event.
  await expect(page.getByRole("button", { name: "Approve" })).toHaveCount(0);

  // Act 2 (UI, admin): approve the event.
  const admin = await browserAs(browser, org.owner);
  await admin.page.goto(`/events/${eventId}`);
  await admin.page.getByRole("button", { name: "Approve" }).click();
  await expect(admin.page.locator(".page-head .badge").first()).toHaveText(/approved/i);

  // Act 3 (UI, finance): approve the budget from the request page.
  const f = await browserAs(browser, fin);
  await f.page.goto(`/finance/${reqs[0].id}`);
  await f.page.getByRole("button", { name: "Approve" }).click();
  await expect(f.page.locator(".page-head .badge").first()).toHaveText(/approved/i);
  expect((await fin.get(`finance/requests/${reqs[0].id}`)).approved_amount_minor).toBe(3_000_000);

  // Act 4 (UI, HR): publish -> invitations become visible to the department.
  await page.reload();
  await page.getByRole("button", { name: "Publish" }).click();
  await expect(page.locator(".page-head .badge").first()).toHaveText(/scheduled/i);

  // Act 5 (UI, employee): RSVP.
  const e1 = await browserAs(browser, emp1);
  await e1.page.goto(`/events/${eventId}`);
  await e1.page.getByRole("group", { name: "RSVP" }).getByRole("button", { name: "Going", exact: true }).click();
  await expect(e1.page.getByRole("button", { name: "Going", exact: true })).toHaveAttribute("aria-pressed", "true");
  await emp2.post(`events/${eventId}/rsvp`, { status: "DECLINED" });

  const parts = await hr.get(`events/${eventId}/participants`);
  const byUser = Object.fromEntries(parts.items.map((p: any) => [p.user_id, p.rsvp_status]));
  expect(byUser[emp1.userId]).toBe("ACCEPTED");
  expect(byUser[emp2.userId]).toBe("DECLINED");
  expect(byUser[fin.userId]).toBe("INVITED"); // invited through the department, not answered

  // Act 6 (UI, HR): run the event to completion.
  await page.reload();
  await page.getByRole("button", { name: "Start" }).click();
  await expect(page.locator(".page-head .badge").first()).toHaveText(/active/i);
  await page.getByRole("button", { name: "Complete" }).click();
  await expect(page.locator(".page-head .badge").first()).toHaveText(/completed/i);
  expect((await hr.get(`events/${eventId}`)).status).toBe("COMPLETED");
});
