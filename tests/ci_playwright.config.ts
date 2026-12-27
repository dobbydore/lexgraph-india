import { defineConfig } from "@playwright/test";
import baseline from "../playwright.config";

const fixture = process.env.LEXGRAPH_FIXTURE;
const baseURL = process.env.LEXGRAPH_BASE_URL;
if (fixture !== "pilot" && fixture !== "seed") {
  throw new Error("Set LEXGRAPH_FIXTURE to pilot or seed (use scripts/ci_fixture.py)");
}
if (!baseURL || !/^http:\/\/127\.0\.0\.1:[1-9][0-9]{0,4}$/.test(baseURL)) {
  throw new Error("CI Playwright requires an explicit loopback LEXGRAPH_BASE_URL");
}
const output = process.env.LEXGRAPH_BROWSER_ARTIFACTS;
if (!output) throw new Error("Set LEXGRAPH_BROWSER_ARTIFACTS to the fixture's artifact directory");

export default defineConfig({
  ...baseline,
  testDir: ".",
  outputDir: `${output}/test-results`,
  reporter: [
    ["list"],
    ["html", { outputFolder: `${output}/playwright-report`, open: "never" }],
    ["json", { outputFile: `${output}/playwright.json` }],
  ],
  use: {
    ...baseline.use,
    baseURL,
    // CI and normal local runs use the lockfile-selected Playwright Chromium.
    launchOptions: process.env.LEXGRAPH_SYSTEM_CHROMIUM === "1" ? baseline.use?.launchOptions : {},
  },
  // The runner starts/owns a single explicit fixture server. Never fall back
  // to the default port or reuse someone else's developer instance.
  webServer: undefined,
});
