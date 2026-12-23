import { defineConfig } from "@playwright/test";

// The stack must already run (see README.md): web on E2E_BASE_URL with /api/v1 proxied to the
// platform and /api/v1/ai, /api/v1/knowledge to the AI service, plus the outbox worker.
// Every test creates its own organization, so tests do not depend on each other or on the seed.
export default defineConfig({
  testDir: "specs",
  timeout: 120_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: Number(process.env.E2E_WORKERS ?? 2),
  retries: 0,
  // In CI the "github" reporter puts each failure on the run page, next to the code.
  reporter: [["list"], ["html", { open: "never" }], ...(process.env.CI ? [["github"] as const] : [])],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:5173",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    launchOptions: process.env.CHROME ? { executablePath: process.env.CHROME } : {},
  },
});
