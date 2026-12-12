// Scenario H (spec 28.4): an employee of organization A tries to reach organization B's data by
// switching the organization header, by guessing B's ids under A, through the UI and through the
// AI knowledge base. Every path is refused without revealing that the object exists.
import { expect, test } from "@playwright/test";
import { Org, browserAs, daysFromNow, items } from "../lib/world";

test("H: cross-tenant access is denied everywhere", async ({ browser }) => {
  const a = await Org.create("Tenant A");
  const b = await Org.create("Tenant B");
  const mallory = await a.add("mallory", "Mallory A", []);

  // Organization B data.
  const room = await b.owner.post("resources", { resource_type: "ROOM", name: "B secret room", capacity: 8 });
  const ev = await b.owner.post("events", { title: "B board meeting", category: "board", starts_at: daysFromNow(4, 9).toISOString(), ends_at: daysFromNow(4, 10).toISOString(), visibility: "ORGANIZATION" });
  const booking = await b.owner.post("bookings", { resource_id: room.id, starts_at: daysFromNow(4, 9).toISOString(), ends_at: daysFromNow(4, 10).toISOString(), purpose: "board" });
  const cat = await b.owner.post("finance/categories", { name: "Legal" });
  const fr = await b.owner.post("finance/requests", { title: "B legal fees", category_id: cat.id, estimated_amount_minor: 100_000, currency: "UAH", expected_on: daysFromNow(9, 9).toISOString().slice(0, 10) });
  const up = await b.owner.api.post("knowledge/documents", {
    headers: b.owner.headers(),
    multipart: { title: "B salary bands", kind: "POLICY", visibility: "ORGANIZATION", approved: "true",
      file: { name: "salaries.md", mimeType: "text/markdown", buffer: Buffer.from("# B salary bands\n\nSenior engineers earn 9999 per month.\n") } },
  });
  expect(up.status(), await up.text()).toBe(201);
  const doc = await up.json();

  // 1. Switching the organization header to B: not a member. The platform answers 404 (it does
  //    not confirm that organization B exists); the AI service relies on the platform's verdict.
  mallory.org = b.id;
  for (const path of ["events", "resources", "bookings", "finance/requests", "organizations/current/members", "knowledge/documents"]) {
    const r = await mallory.call("GET", path);
    expect([403, 404], `${path}: ${r.status}`).toContain(r.status);
    expect(JSON.stringify(r.body)).not.toContain("B secret room");
  }

  // 2. Own organization header, B's ids: 404, exactly like a non-existent id.
  mallory.org = a.id;
  for (const path of [`events/${ev.id}`, `resources/${room.id}`, `bookings/${booking.id}`, `finance/requests/${fr.id}`, `knowledge/documents/${doc.id}`]) {
    expect((await mallory.call("GET", path)).status, path).toBe(404);
  }
  expect((await mallory.call("POST", `events/${ev.id}/rsvp`, { status: "ACCEPTED" })).status).toBe(404);
  expect((await mallory.call("POST", "bookings", { resource_id: room.id, starts_at: daysFromNow(5, 9).toISOString(), ends_at: daysFromNow(5, 10).toISOString(), purpose: "x" })).status).toBe(404);

  // 3. Lists under A never contain B's rows.
  expect(items(await mallory.get("events")).map((x: any) => x.id)).not.toContain(ev.id);
  expect(items(await mallory.get("resources")).map((x: any) => x.id)).not.toContain(room.id);

  // 4. AI: knowledge search in A does not see B's document.
  const conv = await mallory.post("ai/conversations", {});
  const out = await mallory.post(`ai/conversations/${conv.id}/messages`, { content: "How much do senior engineers earn per month?" });
  expect(JSON.stringify(out)).not.toContain("9999");
  expect(JSON.stringify(out)).not.toContain("B salary bands");

  // Positive control: inside B the same question does find the document.
  const convB = await b.owner.post("ai/conversations", {});
  const outB = await b.owner.post(`ai/conversations/${convB.id}/messages`, { content: "How much do senior engineers earn per month?" });
  expect(JSON.stringify(outB)).toContain("B salary bands");

  // 5. UI: a direct link to B's event shows "not found", not B's data.
  const { page } = await browserAs(browser, mallory);
  await page.goto(`/events/${ev.id}`);
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page.getByText("B board meeting")).toHaveCount(0);
});
