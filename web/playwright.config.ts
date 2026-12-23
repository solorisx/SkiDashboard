import { randomUUID } from "node:crypto";
import { defineConfig } from "@playwright/test";
import { E2E_NOW } from "./scripts/e2e-fixture";

process.env.DEMO_PASSWORD ??= randomUUID();

export default defineConfig({
  testDir: "e2e",
  outputDir: "e2e-results/tests",
  forbidOnly: !!process.env.CI,
  retries: 1,
  workers: 2,
  reporter: [["list"], ["json", { outputFile: "e2e-results/report.json" }]],
  use: {
    baseURL: "http://localhost:8001",
    locale: "en-GB",
    timezoneId: "Europe/Zurich",
    serviceWorkers: "block",
    reducedMotion: "reduce",
    // No subpixel text: its coloured fringe beside a line of text is painted in some runs and not in others
    launchOptions: { args: ["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost", "--disable-lcd-antialiasing"] },
    trace: "off",
  },
  projects: [
    { name: "sign-in", testDir: "scripts", testMatch: "e2e-sign-in.ts" },
    { name: "phone", dependencies: ["sign-in"], use: { viewport: { width: 360, height: 740 }, hasTouch: true, isMobile: true } },
    { name: "desktop", dependencies: ["sign-in"], use: { viewport: { width: 1280, height: 800 } } },
  ],
  webServer: {
    command: "bash scripts/e2e-server.sh",
    env: { E2E_NOW },
    url: "http://localhost:8001/accounts/login/",
    timeout: 120_000,
    stdout: "ignore",
    gracefulShutdown: { signal: "SIGTERM", timeout: 5000 },
  },
});
