// Scenario I (spec 28.4): the corporate calendar (mock provider, ADR-0014) is down while someone
// books a room synced to it. The booking is never reported as confirmed while the provider has not
// accepted it, the slot stays held, the rest of the platform keeps working, and once the provider
// is back the outbox retry confirms it without anyone re-entering data.
import { expect, test } from "@playwright/test";
import { Org, browserAs, daysFromNow, eventually, items } from "../lib/world";

const CAL = "rooms/boardroom@calendar.example.com";

test("I: calendar outage keeps business state consistent and recovers", async ({ browser }) => {
  test.setTimeout(180_000);
  const org = await Org.create("Calendar");
  const emp = await org.add("emp", "Kateryna Booker", []);
  const conn = await org.owner.post("calendar-connections", { name: "Mock corporate calendar", provider: "MOCK" });
  const room = await org.owner.post("resources", { resource_type: "ROOM", name: "Boardroom", capacity: 10 });
  await org.owner.ok("PUT", `resources/${room.id}/calendar`, { mode: "EXTERNAL", connection_id: conn.id, external_calendar_id: CAL });

  // The provider is unavailable for the next 20 seconds.
  await org.owner.ok("POST", `calendar-connections/${conn.id}/mock/outage`, { calendar_id: CAL, until: new Date(Date.now() + 20_000).toISOString() });

  // The employee books through the UI.
  const { page } = await browserAs(browser, emp);
  await page.goto("/resources");
  const day = daysFromNow(7, 10).toISOString().slice(0, 10);
  await page.getByLabel("Date").fill(day);
  await page.getByLabel(/^From/).fill("10:00");
  await page.getByLabel("To").fill("11:00");
  const boardroom = page.getByRole("list", { name: "Find and book" })
    .getByRole("listitem").filter({ has: page.getByText("Boardroom", { exact: true }) });
  await expect(boardroom).toHaveCount(1);
  await boardroom.getByRole("button", { name: "Book", exact: true }).click();
  await page.getByRole("button", { name: "Confirm booking" }).click();
  await expect(page.getByRole("dialog")).toBeHidden();

  const [b] = items(await emp.get("bookings", { mine: "true" }));
  expect(b).toMatchObject({ status: "PENDING_EXTERNAL", external_sync: "PENDING" });

  // During the outage: the worker has tried and failed, the booking is still not "confirmed".
  await page.waitForTimeout(6_000); // at least one dispatcher cycle (2 s poll) inside the outage window
  const during = await emp.get(`bookings/${b.id}`);
  expect(during.status).toBe("PENDING_EXTERNAL");
  expect(during.external_event_id ?? null).toBeNull();
  // The slot is held locally, so nobody can double-book it meanwhile.
  const clash = await org.owner.call("POST", "bookings", { resource_id: room.id, starts_at: b.starts_at, ends_at: b.ends_at, purpose: "clash" });
  expect(clash.status).toBe(409);
  // Unrelated work continues.
  const ev = await org.owner.post("events", { title: "All-hands", category: "meeting", starts_at: daysFromNow(8, 9).toISOString(), ends_at: daysFromNow(8, 10).toISOString(), visibility: "ORGANIZATION" });
  expect(ev.status).toBe("DRAFT");
  await page.getByRole("tab", { name: "My bookings" }).click();
  await expect(page.getByRole("row", { name: /Boardroom/ })).toContainText(/pending/i);

  // Provider back: the outbox retry (10 s, then 20 s backoff) confirms without user action.
  const done = await eventually(() => emp.get(`bookings/${b.id}`), (x) => x.status === "CONFIRMED", 90_000, "calendar confirmation");
  expect(done.external_sync).toBe("SYNCED");
  const ext = await org.owner.get(`calendar-connections/${conn.id}/mock/events`, { calendar_id: CAL });
  expect(JSON.stringify(ext)).toContain(done.external_event_id);
  await page.reload();
  await page.getByRole("tab", { name: "My bookings" }).click();
  await expect(page.getByRole("row", { name: /Boardroom/ })).toContainText(/confirmed/i);
});
