/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { resolve } from "node:path";
import { defineConfig } from "vite";

// One origin for the browser: the dev server proxies the platform API and the AI
// service, exactly as the production reverse proxy does, so the HttpOnly session
// cookie and the CSRF cookie work unchanged.
const PLATFORM = process.env.OFFICEFLOW_API_URL ?? "http://127.0.0.1:8000";
const AI = process.env.OFFICEFLOW_AI_URL ?? "http://127.0.0.1:8100";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api/v1/ai": { target: AI, changeOrigin: false },
      "/api/v1/knowledge": { target: AI, changeOrigin: false },
      "/api/v1": { target: PLATFORM, changeOrigin: false },
    },
  },
  build: {
    rollupOptions: {
      input: { main: resolve(import.meta.dirname, "index.html"), mini: resolve(import.meta.dirname, "mini.html") },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    coverage: {
      include: ["src/**/*.{ts,tsx}"],
      exclude: ["src/test/**", "src/**/*.d.ts"],
      reporter: ["text", "json-summary"],
    },
  },
});
