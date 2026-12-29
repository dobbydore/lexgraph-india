import { defineConfig } from "@playwright/test";
import { existsSync } from "node:fs";

const executablePath = process.env.LEXGRAPH_CHROMIUM_PATH ??
  (existsSync("/usr/bin/chromium") && existsSync("/usr/lib/chromium/chromium") ? "/usr/bin/chromium" : undefined);

export default defineConfig({
  testDir: "./tests",
  testMatch: /e2e\.spec\.ts/,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [["list"], ["html", { outputFolder: "playwright-report", open: "never" }]],
  use: {
    baseURL: process.env.LEXGRAPH_BASE_URL ?? "http://127.0.0.1:4321",
    trace: "retain-on-failure",
    launchOptions: executablePath ? { executablePath } : undefined,
    viewport: { width: 1440, height: 900 },
  },
  projects: [
    {
      name: "desktop-chromium",
      use: { viewport: { width: 1440, height: 900 } },
    },
    {
      name: "mobile-chromium",
      use: {
        viewport: { width: 390, height: 844 },
        hasTouch: true,
        isMobile: true,
      },
    },
  ],
  webServer: {
    command: "npm run dev -- --host 127.0.0.1 --port 4321",
    url: "http://127.0.0.1:4321/api/health",
    reuseExistingServer: true,
    timeout: 120_000,
  },
});
