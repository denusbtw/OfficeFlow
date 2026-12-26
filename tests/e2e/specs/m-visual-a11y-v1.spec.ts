import { AxeBuilder } from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import { browserAs, daysFromNow, iso, Org } from "../lib/world";

const EVIDENCE_DIR = path.resolve(process.cwd(), "../../ci-evidence/accessibility");
const SHOTS_DIR = path.join(EVIDENCE_DIR, "screenshots");

test("v1.0 visual inspection, WCAG 2.2 AA accessibility audit, and end-to-end v1 workflows", async ({ browser }) => {
  fs.mkdirSync(SHOTS_DIR, { recursive: true });

  const org = await Org.create("V1Visual");
  const deptId = await org.department("Engineering");
  const emp = await org.add("emp", "Ihor Employee", [{ role: "employee" }], "Engineering");

  // Seed representative real data via authoritative Platform API
  const start = new Date(Date.now() + 10 * 60_000);
  const end = new Date(start.getTime() + 2 * 3_600_000);
  const ev = await org.owner.post("events", {
    title: "Q4 Townhall & Architecture Review",
    category: "townhall",
    visibility: "ORGANIZATION",
    location_mode: "ONSITE",
    location_text: "Kyiv Main Hall",
    starts_at: iso(start),
    ends_at: iso(end),
    timezone: "Europe/Kyiv",
    capabilities: ["rsvp", "booking", "food", "finance"],
    requires_approval: false,
  });
  await org.owner.post(`events/${ev.id}/publish`, {});

  const room = await org.owner.post("resources", {
    resource_type: "ROOM",
    name: "Dnipro Boardroom",
    location: "Kyiv HQ",
    floor: "3",
    zone: "North",
    capacity: 12,
    requires_approval: true,
    min_priority: 0,
  });
  await org.owner.post("bookings", {
    resource_id: room.id,
    starts_at: iso(daysFromNow(3, 10)),
    ends_at: iso(daysFromNow(3, 11)),
    purpose: "Design sync",
  });

  const vendor = await org.owner.post("food/vendors", {
    name: "Kyiv Canteen",
    kind: "CORPORATE_CANTEEN",
    currency: "UAH",
  });
  await org.owner.post(`food/vendors/${vendor.id}/menu`, {
    name: "Borscht & Pampushky",
    category: "Lunch",
    price_minor: 18500,
    allergens: ["gluten"],
    dietary_labels: ["vegetarian"],
  });
  await org.owner.post("food/sessions", {
    title: "Friday Team Lunch",
    vendor_ids: [vendor.id],
    vendor_policy: "SINGLE",
    funding: "COMPANY",
    deadline_at: iso(daysFromNow(1, 12)),
  });

  const cat = await org.owner.post("finance/categories", { name: "Office Equipment" });
  await org.owner.post("finance/budgets", {
    name: "Q4 Engineering",
    department_id: deptId,
    category_id: cat.id,
    currency: "UAH",
    period_start: "2026-01-01",
    period_end: "2027-12-31",
    limit_minor: 5000000,
  });
  const finReq = await org.owner.post("finance/requests", {
    title: "Conference Audio Kit",
    category_id: cat.id,
    kind: "PURCHASE",
    currency: "UAH",
    estimated_amount_minor: 450000,
    expected_on: "2027-01-15",
  });
  await org.owner.post("finance/cost-centers", { code: "CC-ENG", name: "Engineering Ops" });
  await org.owner.post("finance/invoices", {
    invoice_number: "INV-2026-001",
    vendor_name: "ProAudio UA",
    issue_date: "2026-12-20",
    amount_minor: 450000,
    currency: "UAH",
  });
  await org.owner.post("finance/exchange-rates", {
    base_currency: "USD",
    quote_currency: "UAH",
    rate: "41.5000",
    effective_date: "2026-12-20",
    source: "NBU",
  });
  await org.owner.post("organizations/current/org-units", {
    unit_type: "OFFICE",
    name: "Kyiv Central Office",
    code: "KYV-01",
    location: "Khreshchatyk 1",
  });

  const { context, page } = await browserAs(browser, org.owner);
  const a11yResults: Array<{
    view: string;
    viewport: string;
    theme: string;
    locale: string;
    violations: number;
    critical_or_serious: number;
    horizontal_overflow: boolean;
    violation_ids: string[];
  }> = [];

  const views: Array<{ name: string; path: string; shot?: string }> = [
    { name: "dashboard", path: "/", shot: "01-dashboard-desktop-light.png" },
    { name: "events", path: "/events", shot: "02-events-desktop-light.png" },
    { name: "event_detail", path: `/events/${ev.id}`, shot: "03-event-detail-desktop-light.png" },
    { name: "resources", path: "/resources", shot: "04-resources-desktop-light.png" },
    { name: "food", path: "/food", shot: "05-food-desktop-light.png" },
    { name: "finance", path: "/finance", shot: "06-finance-desktop-light.png" },
    { name: "finance_request", path: `/finance/${finReq.id}` },
    { name: "assistant", path: "/assistant", shot: "07-assistant-desktop-light.png" },
    { name: "admin", path: "/admin", shot: "08-admin-desktop-light.png" },
  ];

  async function auditView(name: string, targetPath: string, viewportLabel: string, theme: string, locale: string, shotName?: string) {
    await page.goto(targetPath, { waitUntil: "networkidle" });
    expect(new URL(page.url()).pathname).toBe(targetPath);
    await expect(page.locator("#main")).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("lang", locale);
    if (targetPath === "/") await expect(page.locator("#main .notice.bad")).toHaveCount(0);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 2);
    const axe = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
      .analyze();
    const critOrSer = axe.violations.filter((v) => v.impact === "critical" || v.impact === "serious");
    a11yResults.push({
      view: name,
      viewport: viewportLabel,
      theme,
      locale,
      violations: axe.violations.length,
      critical_or_serious: critOrSer.length,
      horizontal_overflow: overflow,
      violation_ids: axe.violations.map((v) => `${v.id}(${v.impact ?? "unknown"}):${v.nodes.length}`),
    });
    if (shotName) {
      await page.screenshot({ path: path.join(SHOTS_DIR, shotName), fullPage: true });
    }
    expect(overflow, `Horizontal overflow on ${name} (${viewportLabel})`).toBe(false);
    expect(critOrSer, `WCAG 2.2 AA critical/serious violations on ${name}: ${JSON.stringify(critOrSer.map((v) => ({ id: v.id, help: v.help, nodes: v.nodes.length })))}`).toHaveLength(0);
  }

  // 1. Desktop (1440x900) Light EN across all core screens
  await page.setViewportSize({ width: 1440, height: 900 });
  for (const v of views) {
    await auditView(v.name, v.path, "1440x900", "light", "en", v.shot);
  }

  // Exercise Interactive Office Map & Accessible List View toggle
  await page.goto("/resources", { waitUntil: "networkidle" });
  await page.getByRole("tab", { name: /Office map|Мапа/i }).click();
  await page.waitForTimeout(300);
  await page.screenshot({ path: path.join(SHOTS_DIR, "09-office-map-desktop-light.png"), fullPage: true });
  await page.getByRole("button", { name: /Accessible list|Доступний список/i }).click();
  await expect(page.getByText("Dnipro Boardroom")).toBeVisible();

  // Exercise Finance Invoices & FX tab
  await page.goto("/finance?tab=ops", { waitUntil: "networkidle" });
  await expect(page.getByText("INV-2026-001")).toBeVisible();
  await page.screenshot({ path: path.join(SHOTS_DIR, "10-finance-ops-desktop-light.png"), fullPage: true });

  // Exercise Admin Org Units tab
  await page.goto("/admin", { waitUntil: "networkidle" });
  await page.getByRole("tab", { name: /Org units|Оргпідрозділи/i }).click();
  await expect(page.getByText("Kyiv Central Office")).toBeVisible();

  // 2. Dark theme (1440x900)
  await page.evaluate(() => {
    window.localStorage.setItem("officeflow.theme", "dark");
    document.documentElement.dataset.theme = "dark";
  });
  await auditView("dashboard_dark", "/", "1440x900", "dark", "en", "11-dashboard-desktop-dark.png");
  await auditView("finance_dark", "/finance", "1440x900", "dark", "en", "12-finance-desktop-dark.png");

  // 3. Ukrainian locale (1440x900 light)
  await page.evaluate(() => {
    window.localStorage.setItem("officeflow.theme", "light");
    document.documentElement.dataset.theme = "light";
    window.localStorage.setItem("officeflow.locale", "uk");
  });
  await page.reload({ waitUntil: "networkidle" });
  await auditView("dashboard_uk", "/", "1440x900", "light", "uk", "13-dashboard-desktop-uk.png");

  // 4. Tablet (768x1024) & Mobile (390x844)
  await page.evaluate(() => window.localStorage.setItem("officeflow.locale", "en"));
  await page.setViewportSize({ width: 768, height: 1024 });
  await auditView("dashboard_tablet", "/", "768x1024", "light", "en", "14-dashboard-tablet.png");

  await page.setViewportSize({ width: 390, height: 844 });
  await auditView("dashboard_mobile", "/", "390x844", "light", "en", "15-dashboard-mobile.png");
  await auditView("events_mobile", "/events", "390x844", "light", "en", "16-events-mobile.png");

  // Verify QR check-in flow via API for employee
  const issued = await org.owner.post(`events/${ev.id}/check-in-code`, { ttl_minutes: 60 });
  const qrResp = await emp.post(`events/${ev.id}/check-in/qr`, { token: issued.token });
  expect(qrResp.method).toBe("QR_CODE");

  const summary = {
    generated_at: new Date().toISOString(),
    standard: "WCAG 2.2 AA (axe-core: wcag2a, wcag2aa, wcag21a, wcag21aa, wcag22aa)",
    total_views_audited: a11yResults.length,
    total_critical_or_serious_violations: a11yResults.reduce((acc, r) => acc + r.critical_or_serious, 0),
    total_all_violations: a11yResults.reduce((acc, r) => acc + r.violations, 0),
    horizontal_overflow_count: a11yResults.filter((r) => r.horizontal_overflow).length,
    overall_status: a11yResults.every((r) => r.critical_or_serious === 0 && !r.horizontal_overflow) ? "PASS" : "FAIL",
    views: a11yResults,
  };
  fs.writeFileSync(path.join(EVIDENCE_DIR, "results.json"), JSON.stringify(summary, null, 2) + "\n", "utf8");

  await context.close();
});
