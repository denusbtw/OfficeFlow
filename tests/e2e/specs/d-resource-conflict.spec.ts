// Scenario D (spec 28.4): two people try to book the same room for the same time. Both see it as
// free; the database exclusion constraint lets exactly one win and the other gets a clear message.
import { expect, test } from "@playwright/test";
import { Org, browserAs, daysFromNow, items } from "../lib/world";

test("D: two users book the same room - one wins, one gets a conflict", async ({ browser }) => {
  const org = await Org.create("Rooms");
  const anna = await org.add("anna", "Anna Booker", []);
  const petro = await org.add("petro", "Petro Booker", []);
  const room = await org.owner.post("resources", { resource_type: "ROOM", name: "Focus room", capacity: 4 });
  const day = daysFromNow(5, 10).toISOString().slice(0, 10);

  // Both open the booking dialog while the room is still free.
  const a = await browserAs(browser, anna);
  const p = await browserAs(browser, petro);
  for (const { page } of [a, p]) {
    await page.goto("/resources");
    await page.getByLabel("Date").fill(day);
    await page.getByLabel(/^From/).fill("10:00");
    await page.getByLabel("To").fill("11:00");
    await page.getByRole("listitem").filter({ hasText: "Focus room" }).getByRole("button", { name: "Book", exact: true }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
  }
  // Anna confirms first, then Petro.
  await a.page.getByRole("button", { name: "Confirm booking" }).click();
  await expect(a.page.getByRole("dialog")).toBeHidden();
  await p.page.getByRole("button", { name: "Confirm booking" }).click();
  await expect(p.page.getByText("Someone has already booked this resource for an overlapping time.")).toBeVisible();

  const mineA = items(await anna.get("bookings", { mine: "true" }));
  const mineP = items(await petro.get("bookings", { mine: "true" }));
  expect(mineA.filter((b: any) => b.resource_id === room.id && b.status === "CONFIRMED")).toHaveLength(1);
  expect(mineP).toHaveLength(0);

  // Truly concurrent attempts on another slot: exactly one succeeds, the rest are 409.
  const start = daysFromNow(6, 12).toISOString();
  const end = daysFromNow(6, 13).toISOString();
  const tries = await Promise.all(
    [anna, petro, anna, petro, anna, petro].map((who, i) =>
      who.call("POST", "bookings", { resource_id: room.id, starts_at: start, ends_at: end, purpose: `race ${i}` })),
  );
  const codes = tries.map((t) => t.status).sort();
  expect(codes.filter((c) => c === 201)).toHaveLength(1);
  expect(codes.filter((c) => c === 409)).toHaveLength(5);
  expect(tries.find((t) => t.status === 409)!.body.error.code).toBe("booking_conflict");
});
