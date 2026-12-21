// Scenario F (spec 28.4) / Demo 4: the AI agent interprets the request, retrieves an authorized
// policy, looks up rooms, drafts a plan and waits. Nothing exists on the platform until a human
// confirms; then the platform (not the model) executes it with the user's own permissions.
// The AI service runs with LLM_PROVIDER=fake: the labelled deterministic test model (ADR-0017).
import { expect, test } from "@playwright/test";
import { Org, browserAs, items } from "../lib/world";

const PROMPT = "Organize a team-building event for 15 colleagues next Friday, find a suitable room, check company policies, and prepare an estimated budget.";

test("F: AI drafts an event, human confirms, platform executes", async ({ browser }) => {
  const org = await Org.create("AI");
  const hr = await org.add("hr", "Hanna HR", [{ role: "event_organizer" }]);
  await org.owner.post("resources", { resource_type: "ROOM", name: "Small room", capacity: 6 });
  const big = await org.owner.post("resources", { resource_type: "ROOM", name: "Big hall", capacity: 30 });
  await org.owner.post("finance/categories", { name: "Team events" });
  const policy = "# Team building policy\n\n## Budget\nTeam-building events need HR approval. The company covers up to 800 UAH per person.\n";
  const up = await org.owner.api.post("../api/v1/knowledge/documents".replace("../api/v1/", ""), {
    headers: org.owner.headers(),
    multipart: { title: "Team building policy", kind: "POLICY", visibility: "ORGANIZATION", approved: "true",
      file: { name: "policy.md", mimeType: "text/markdown", buffer: Buffer.from(policy) } },
  });
  expect(up.status(), await up.text()).toBe(201);

  const { page } = await browserAs(browser, hr);
  await page.goto("/assistant");
  await expect(page.getByText(/Test mode/)).toBeVisible();
  await page.getByRole("button", { name: "New conversation" }).click();
  const box = page.getByRole("textbox", { name: "Message" });
  await box.fill(PROMPT);
  await page.getByRole("button", { name: "Send" }).click();

  const review = page.getByRole("region", { name: /review/i }).or(page.locator("section.proposal"));
  // The request names no time and no amount: the agent asks instead of inventing them.
  const log = page.getByLabel("Messages");
  await expect(log).toContainText("At what time should it start?");
  await expect(log).toContainText("What total budget should I request");
  await expect(review).toHaveCount(0);
  await box.fill("at 15:00, budget 12000 UAH");
  await page.getByRole("button", { name: "Send" }).click();
  await review.first().waitFor({ timeout: 30_000 });
  const proposal = review.first();
  await expect(proposal).toContainText(/Big hall/);
  await expect(proposal).toContainText(/15/);
  await expect(log).toContainText("12000");

  // Human review: nothing has been created yet.
  expect(items(await hr.get("events", { mine: "true" }))).toHaveLength(0);

  // The answer that went with the plan cites the authorized policy document.
  await expect(log).toContainText("Team building policy");

  await proposal.getByRole("button", { name: "Confirm" }).click();
  await expect(log).toContainText("Done. Verified platform state", { timeout: 30_000 });

  // The platform executed the plan under HR's own permissions; approval rules still apply.
  const evs = items(await hr.get("events", { mine: "true" }));
  expect(evs).toHaveLength(1);
  expect(evs[0].status).toBe("PENDING_APPROVAL"); // team building needs approval; the AI cannot approve
  const bookings = items(await hr.get("bookings", { event_id: evs[0].id }));
  expect(bookings.map((b: any) => b.resource_id)).toEqual([big.id]);
  const reqs = items(await hr.get("finance/requests", { event_id: evs[0].id }));
  expect(reqs).toHaveLength(1);
  expect(reqs[0]).toMatchObject({ status: "PENDING_APPROVAL", estimated_amount_minor: 1_200_000 });

  // The AI never approves: the organizer (and so the agent acting for them) is refused.
  expect((await hr.call("POST", `events/${evs[0].id}/approve`)).status).toBe(403);
});
