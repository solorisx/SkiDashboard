import { AxeBuilder } from "@axe-core/playwright";
import { test as base, expect, type Page } from "@playwright/test";

export const E2E_NOW = "2026-03-20 12:00:00";
export const STATE = "e2e-results/state.json";
export { expect };

const TILE = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mPM+A8AAgoBhoNZhfwAAAAASUVORK5CYII=",
  "base64",
);

export type Theme = "light" | "dark";
type Fixtures = { theme: Theme; checkScreen: (name: string) => Promise<void>; guard: void };

export const test = base.extend<Fixtures>({
  storageState: STATE,
  theme: ["light", { option: true }],
  // Nothing leaves the machine: tiles are grey, any other host fails the test
  guard: [
    async ({ context, baseURL, theme }, provide) => {
      const own = new URL(baseURL!).origin;
      const blocked: string[] = [];
      const foreign = (address: string) => {
        const { protocol, host, hostname } = new URL(address);
        if (/^(https?|wss?):$/.test(protocol) && host !== new URL(own).host && hostname !== "tiles.invalid") blocked.push(host);
      };
      // Events, not the route handler: it doesn't see redirects or web sockets
      context.on("request", (request) => foreign(request.url()));
      context.on("page", (page) => page.on("websocket", (socket) => foreign(socket.url())));
      await context.route("**/*", async (route) => {
        const url = new URL(route.request().url());
        if (url.origin === own) return route.fallback();
        if (url.hostname === "tiles.invalid") return route.fulfill({ contentType: "image/png", body: TILE });
        return route.abort();
      });
      if (theme === "dark") {
        await context.route("**/api/v1/me", async (route) => {
          // Playwright's error would print the request headers, the session cookie among them
          const response = await route.fetch().catch(() => {
            throw new Error("could not fetch /api/v1/me");
          });
          await route.fulfill({ response, json: { ...(await response.json()), theme } });
        });
      }
      await context.clock.setFixedTime(`${E2E_NOW.replace(" ", "T")}Z`);
      await provide();
      expect(blocked, "requests to other hosts").toEqual([]);
    },
    { auto: true },
  ],
  checkScreen: async ({ page, theme }, provide, info) => {
    await provide(async (name) => {
      await expect(page.locator("html")).toHaveClass(theme === "dark" ? /dark/ : /^(?!.*dark)/);
      await page.evaluate(() => document.fonts.ready);
      await page.screenshot({
        path: `e2e-results/screens/${name}-${info.project.name}-${theme}.png`,
        fullPage: true,
        animations: "disabled",
      });
      await checkAccessibility(page);
    });
  },
});

async function checkAccessibility(page: Page) {
  const { violations } = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  const serious = violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(serious.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
}
