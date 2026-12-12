// Usage: BASE=http://localhost:5173 node scripts/live-smoke.mjs  (platform :8000 and AI :8100 running;
// CHROME=/path/to/chrome to use a system browser instead of Playwright's own).
// Live smoke of the built UI against the real platform API and AI service (via the Vite proxy).
import { chromium } from "@playwright/test";
const BASE = process.env.BASE ?? "http://localhost:5173";
const stamp = Date.now().toString(36);
const email = `admin-${stamp}@example.com`;
const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {});
const page = await browser.newPage();
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
const step = (s) => console.log("ok  ", s);

await page.goto(BASE + "/signup");
await page.getByLabel("Full name").fill("Ada Admin");
await page.getByLabel("Work e-mail").fill(email);
await page.getByLabel("Password").fill("correct horse battery staple");
await page.getByRole("button", { name: "Create account" }).click();
await page.getByText("Set up your organization").waitFor();
step("signup -> organization setup");
await page.getByLabel("Organization name").fill("Live Check " + stamp);
await page.getByLabel("Short name (URL)").fill("live-" + stamp);
await page.getByRole("button", { name: /create/i }).first().click();
await page.getByRole("navigation", { name: "Main" }).waitFor();
step("organization created, shell visible");
const navText = await page.getByRole("navigation", { name: "Main" }).innerText();
console.log("     nav:", navText.replace(/\n/g, " | "));
await page.getByRole("heading", { name: "Dashboard" }).waitFor();
step("dashboard");
await page.screenshot({ path: "test-results/dashboard.png", fullPage: true });

// Admin: add a department and a room.
await page.getByRole("link", { name: "Administration" }).click();
await page.getByRole("tab", { name: "Departments" }).click();
await page.getByLabel("New department").fill("Engineering");
await page.getByRole("button", { name: "Add" }).click();
await page.locator(".list li", { hasText: "Engineering" }).waitFor();
step("department added");
await page.getByRole("link", { name: "Resources" }).click();
await page.getByRole("tab", { name: "Catalog" }).click();
await page.getByRole("button", { name: "Add resource" }).click();
await page.getByLabel("Name").fill("Blue room");
await page.getByLabel("Capacity").fill("8");
await page.getByRole("dialog").getByRole("button", { name: "Add" }).click();
await page.getByRole("cell", { name: "Blue room" }).waitFor();
step("room added");

// Book it, then try the same slot again -> conflict message.
await page.getByRole("tab", { name: "Find and book" }).click();
const d = new Date(Date.now() + 3 * 86400000).toISOString().slice(0, 10);
await page.getByLabel("Date").fill(d);
await page.getByRole("button", { name: "Book" }).first().click();
await page.getByRole("button", { name: "Confirm booking" }).click();
await page.getByText("Booked").first().waitFor();
step("room booked");
await page.getByRole("tab", { name: "My bookings" }).click();
await page.getByRole("cell", { name: "Blue room" }).waitFor();
step("booking listed in my bookings");

// Event: builder -> publish (no template => no approval).
await page.getByRole("link", { name: "Events" }).click();
await page.getByRole("link", { name: "New event" }).click();
await page.getByRole("heading", { name: "Event builder" }).waitFor();
const next = () => page.getByRole("button", { name: "Next" }).click();
await next();
await page.getByLabel(/^Title/).fill("Live demo meetup");
await next(); await next(); await next();
await page.getByRole("button", { name: /Save and (publish|submit)/ }).click();
await page.getByText(/Live demo meetup/).first().waitFor();
await page.screenshot({ path: "test-results/builder-result.png", fullPage: true });
step("event created through the builder");
await page.getByRole("link", { name: "Events" }).click();
await page.getByRole("link", { name: "Live demo meetup" }).click();
await page.getByRole("heading", { name: "Live demo meetup" }).waitFor();
const status = await page.locator(".page-head .badge").first().innerText();
console.log("     event status:", status);
step("event detail");

// Finance: needs a category; finance admin can create via API? Use the UI request form if categories exist.
await page.getByRole("link", { name: "Finance" }).click();
await page.getByRole("heading", { name: "Finance" }).waitFor();
step("finance page");

// AI assistant: create a conversation and ask a question.
await page.getByRole("link", { name: "AI assistant" }).click();
await page.getByText(/Test mode/).waitFor();
step("AI status shows test mode");
await page.getByRole("button", { name: "New conversation" }).click();
await page.getByRole("textbox", { name: "Message" }).fill("Do team building events need approval?");
await page.getByRole("button", { name: "Send" }).click();
await page.locator(".msg-assistant .citations, .msg-assistant .run").first().waitFor({ timeout: 60000 }).catch(() => undefined);
await page.locator(".msg-assistant:not(:has(.spinner))").first().waitFor();
console.log("     assistant:", (await page.locator(".msg-assistant:not(:has(.spinner))").first().innerText()).slice(0, 160).replace(/\n/g, " "));
await page.screenshot({ path: "test-results/assistant.png", fullPage: true });
step("AI answered through the proxy with the session cookie");

await page.getByRole("link", { name: "Integration status" }).click();
await page.getByRole("tab", { name: "Background jobs" }).click();
await page.locator("main table, main .state").first().waitFor();
console.log("     jobs:", (await page.locator("main .card").first().innerText()).slice(0, 120).replace(/\n/g, " "));
step("integration status / jobs");
await page.getByRole("link", { name: "My activity" }).click();
await page.getByRole("heading", { name: "My activity" }).waitFor();
step("activity");
await page.getByRole("link", { name: "Account" }).click();
await page.getByRole("heading", { name: "Account" }).waitFor();
step("account");

// Sign out -> login.
await page.getByRole("button", { name: "Sign out" }).click();
await page.getByRole("button", { name: "Sign in" }).waitFor();
step("sign out");
await page.goto(BASE + "/mini.html");
await page.getByRole("alert").waitFor();
console.log("     mini outside Telegram:", await page.getByRole("alert").innerText());
step("mini app outside Telegram explains itself");

const real = errors.filter((e) => !/401|Failed to load resource|telegram\.org/.test(e));
console.log("console errors:", real.length ? real : "none");
await browser.close();
process.exit(real.length ? 1 : 0);
