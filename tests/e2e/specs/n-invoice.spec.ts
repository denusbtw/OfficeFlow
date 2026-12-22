import { expect, test } from "@playwright/test";
import { browserAs, Org } from "../lib/world";

test("N: an invoice can be reconciled only after approval and payment", async ({ browser }) => {
  const org = await Org.create("Invoices");
  const invoice = await org.owner.post("finance/invoices", {
    invoice_number: "INV-TEST-1",
    vendor_name: "Example supplier",
    issue_date: new Date().toISOString().slice(0, 10),
    amount_minor: 12500,
    currency: "UAH",
  });
  const { context, page } = await browserAs(browser, org.owner);
  try {
    await page.goto("/finance?tab=ops");
    const row = page.getByRole("row", { name: /INV-TEST-1/ });
    await expect(row).toBeVisible();
    const reconcile = row.getByRole("button", { name: "Reconcile", exact: true });
    await expect(reconcile).toHaveCount(0);
    await row.getByRole("button", { name: "Approve", exact: true }).click();
    const pay = row.getByRole("button", { name: "Mark paid" });
    await expect(pay).toBeVisible();
    await expect(reconcile).toHaveCount(0);
    await pay.click();
    await reconcile.click();
    await expect(reconcile).toHaveCount(0);
    await page.reload();
    await expect(row).toBeVisible();
    await expect(reconcile).toHaveCount(0);
    const invoices = await org.owner.get("finance/invoices");
    const saved = invoices.items.find((item: { id: string }) => item.id === invoice.id);
    expect(saved.status).toBe("PAID");
    expect(saved.reconciled_at).toBeTruthy();
  } finally {
    await context.close();
  }
});
