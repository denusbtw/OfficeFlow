// Scenario E (spec 28.4): a two-stage approval is rejected at the first stage. Nothing downstream
// may proceed: the second approver never gets the step, no spending can be recorded, the budget is
// not consumed, and only the requester can take it back to draft and resubmit.
import { expect, test } from "@playwright/test";
import { Org, browserAs, daysFromNow } from "../lib/world";

test("E: finance rejection stops the workflow", async ({ browser }) => {
  const org = await Org.create("Finance");
  const eng = await org.department("Engineering");
  const mgr = await org.add("mgr", "Dmytro Manager", [{ role: "department_manager", department_id: eng }], "Engineering");
  const fin = await org.add("fin", "Fedir Finance", [{ role: "finance_approver" }], "Engineering");
  const dev = await org.add("dev", "Yuliia Dev", [], "Engineering");
  const peer = await org.add("peer", "Oleh Peer", [], "Engineering");
  const cat = await fin.post("finance/categories", { name: "Equipment" });
  await fin.post("finance/policies", {
    name: "Manager then finance", priority: 10, currency: "UAH", min_amount_minor: 0,
    steps: [{ role: "department_manager", scope: "REQUEST_DEPARTMENT" }, { role: "finance_approver", scope: "ORGANIZATION" }],
  });
  const today = new Date().toISOString().slice(0, 10);
  const quarterEnd = new Date(Date.UTC(new Date().getUTCFullYear(), 11, 31)).toISOString().slice(0, 10);
  const budget = await fin.post("finance/budgets", { name: "Engineering budget", department_id: eng, currency: "UAH", period_start: today, period_end: quarterEnd, limit_minor: 10_000_000 });

  const req = await dev.post("finance/requests", {
    title: "Ergonomic chairs", category_id: cat.id, department_id: eng, estimated_amount_minor: 1_800_000,
    currency: "UAH", expected_on: daysFromNow(14, 10).toISOString().slice(0, 10),
  });
  await dev.post(`finance/requests/${req.id}/submit`);

  // Unauthorized decisions are refused by the API.
  expect((await dev.call("POST", `finance/requests/${req.id}/approve`, {})).status).toBe(403); // own request
  // not an approver and not allowed to see it: 404, so the request's existence is not revealed
  expect((await peer.call("POST", `finance/requests/${req.id}/approve`, {})).status).toBe(404);
  expect((await fin.call("POST", `finance/requests/${req.id}/approve`, {})).status).toBe(403); // not their step yet

  // Positive control for the inbox check below: it is in the manager's inbox now.
  expect((await mgr.get("finance/requests", { awaiting_my_approval: "true" })).items.map((x: any) => x.id)).toContain(req.id);

  // The department manager rejects in the UI; a comment is mandatory.
  const { page } = await browserAs(browser, mgr);
  await page.goto(`/finance/${req.id}`);
  await page.getByRole("button", { name: "Reject" }).click();
  const dlg = page.getByRole("dialog");
  await expect(dlg.getByRole("button", { name: "Reject" })).toBeDisabled();
  await dlg.getByRole("textbox").fill("Not in this quarter's plan");
  await dlg.getByRole("button", { name: "Reject" }).click();
  await expect(page.locator(".page-head .badge").first()).toHaveText(/rejected/i);

  const r = await dev.get(`finance/requests/${req.id}`);
  expect(r.status).toBe("REJECTED");
  const round1 = r.steps.filter((s: any) => s.round === 1);
  expect(round1[0]).toMatchObject({ status: "REJECTED", comment: "Not in this quarter's plan" });
  expect(round1.slice(1).every((s: any) => s.status !== "PENDING" && s.status !== "APPROVED")).toBe(true);

  // Nothing downstream proceeds.
  expect((await fin.call("POST", `finance/requests/${req.id}/approve`, {})).status).toBe(409);
  const spend = await dev.call("POST", `finance/requests/${req.id}/expenses`, { amount_minor: 1_800_000, currency: "UAH", incurred_on: today });
  expect(spend.status).toBe(409);
  const util = (await fin.get("finance/reports/budgets", { on: today })).find((b: any) => b.id === budget.id || b.budget_id === budget.id || b.name === "Engineering budget");
  expect(util.used_minor).toBe(0);
  // The finance approver's inbox does not contain it.
  const inbox = await fin.get("finance/requests", { awaiting_my_approval: "true" });
  expect(inbox.items.map((x: any) => x.id)).not.toContain(req.id);

  // Only the requester can take it back; resubmission starts a fresh round at stage one.
  expect((await mgr.call("POST", `finance/requests/${req.id}/revise`)).status).toBe(403);
  await dev.post(`finance/requests/${req.id}/revise`);
  const again = await dev.post(`finance/requests/${req.id}/submit`);
  expect(again.status).toBe("PENDING_APPROVAL");
  expect(again.approval_round).toBe(2);
  expect(again.steps.filter((s: any) => s.round === 2 && s.status === "PENDING").map((s: any) => s.role)).toEqual(["department_manager"]);
});
