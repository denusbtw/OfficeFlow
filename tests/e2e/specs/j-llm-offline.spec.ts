// Scenario J (spec 28.10): the language model is unreachable. The AI service must say so plainly
// (no invented answer, no silent fallback to the test model) while the rest of OfficeFlow keeps
// working: events, bookings and the knowledge list do not depend on the model.
// Needs a second AI service instance configured with an unreachable LLM endpoint, e.g.
//   LLM_PROVIDER=ollama LLM_BASE_URL=http://127.0.0.1:9 LLM_TIMEOUT=3 uvicorn app.main:app --port 8101
// The browser's /api/v1/ai and /api/v1/knowledge calls are routed to it; the test is skipped when
// that instance is not running.
import { expect, request, test } from "@playwright/test";
import { Org, browserAs, daysFromNow, items } from "../lib/world";

const OFFLINE = process.env.E2E_AI_OFFLINE_URL ?? "http://localhost:8101";

test("J: LLM offline, platform keeps working", async ({ browser }) => {
  const probe = await request.newContext();
  const llmz = await probe.get(`${OFFLINE}/llmz`).catch(() => null);
  test.skip(!llmz, `offline AI instance not reachable at ${OFFLINE}`);
  expect(llmz!.status(), "the offline instance must report the model as down").toBe(503);
  expect((await llmz!.json()).llm).toBe("down");
  // Readiness is about the service's own database, so the instance stays in rotation.
  expect((await probe.get(`${OFFLINE}/readyz`)).status()).toBe(200);

  const org = await Org.create("Offline");
  const hr = await org.add("hr", "Hanna HR", [{ role: "event_organizer" }]);
  const room = await org.owner.post("resources", { resource_type: "ROOM", name: "Meeting room", capacity: 10 });
  const up = await org.owner.api.fetch(`${OFFLINE}/api/v1/knowledge/documents`, {
    method: "POST",
    headers: org.owner.headers(),
    multipart: { title: "Travel policy", kind: "POLICY", visibility: "ORGANIZATION", approved: "true",
      file: { name: "travel.md", mimeType: "text/markdown", buffer: Buffer.from("# Travel policy\n\nBook economy class.\n") } },
  });
  expect(up.status(), "ingestion uses embeddings, not the LLM: " + (await up.text())).toBe(201);

  // API: a chat turn fails with an explicit service error, and nothing is stored as an answer.
  const ai = (method: string, path: string, data?: unknown) =>
    hr.api.fetch(`${OFFLINE}/api/v1/ai/${path}`, { method, data, headers: hr.headers() });
  const conv = await ai("POST", "conversations", { title: "Offline" });
  expect(conv.status()).toBe(201);
  const convId = (await conv.json()).id;
  const turn = await ai("POST", `conversations/${convId}/messages`, { content: "Book a room for 5 people tomorrow at 10" });
  expect(turn.status()).toBe(201);
  const t = await turn.json();
  // The failure is recorded (audit trail), typed, and carries no plan and no invented answer.
  expect(t.run.status).toBe("FAILED");
  expect(t.run.error_code).toBe("llm_error");
  expect(t.run.action).toBeNull();
  expect(t.run.model.test_implementation).toBe(false);
  expect(t.message.content).toMatch(/Language model call failed/);

  // UI: route the assistant to the offline instance.
  const { page } = await browserAs(browser, hr);
  await page.route(/\/api\/v1\/(ai|knowledge)\//, async (route) => {
    const u = new URL(route.request().url());
    const response = await route.fetch({ url: `${OFFLINE}${u.pathname}${u.search}` });
    await route.fulfill({ response });
  });
  await page.goto("/assistant");
  await expect(page.getByText(/Model: ollama/)).toBeVisible();
  await expect(page.getByText(/Test mode/)).toHaveCount(0);
  await page.getByRole("button", { name: "New conversation" }).click();
  await expect(page.getByRole("list", { name: "Conversations" }).getByRole("button", { name: "New conversation" })).toHaveAttribute("aria-current", "true");
  const composer = page.getByRole("textbox", { name: "Message" });
  await composer.fill("Organize a meeting for 5 people tomorrow");
  await expect(composer).toHaveValue("Organize a meeting for 5 people tomorrow");
  await expect(page.getByRole("button", { name: "Send" })).toBeEnabled();
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText(/language model is not reachable/).first()).toBeVisible();
  await expect(page.getByRole("region", { name: /review/i }).or(page.locator("section.proposal"))).toHaveCount(0);

  // Knowledge base still lists documents (no model involved).
  const docs = await hr.api.fetch(`${OFFLINE}/api/v1/knowledge/documents`, { headers: hr.headers() });
  expect(docs.status()).toBe(200);
  expect(items(await docs.json()).map((d: { title: string }) => d.title)).toContain("Travel policy");

  // Platform operations are unaffected.
  const ev = await hr.post("events", { title: "Planning without AI", category: "meeting", starts_at: daysFromNow(3, 9).toISOString(), ends_at: daysFromNow(3, 10).toISOString(), visibility: "ORGANIZATION" });
  expect(ev.id).toBeTruthy();
  const bk = await hr.post("bookings", { resource_id: room.id, starts_at: daysFromNow(3, 9).toISOString(), ends_at: daysFromNow(3, 10).toISOString(), purpose: "offline check" });
  expect(bk.status).toBe("CONFIRMED");
  await page.goto("/events");
  await expect(page.getByText("Planning without AI")).toBeVisible();
});
