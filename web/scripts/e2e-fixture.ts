import { AxeBuilder } from "@axe-core/playwright";
import { test as base, expect, type Page } from "@playwright/test";

export const E2E_NOW = "2026-03-20 12:00:00";
export const STATE = "e2e-results/state.json";
export { expect };

// One pixel in the land colour of the OSM tiles, scaled up to every tile
const TILE = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP49P4lAAWhAstl7N0JAAAAAElFTkSuQmCC", "base64");

export type Theme = "light" | "dark";
type Fixtures = { theme: Theme; checkScreen: (name: string) => Promise<void>; guard: void; policy: void };

export const test = base.extend<Fixtures>({
  storageState: STATE,
  theme: ["light", { option: true }],
  // Nothing leaves the machine: tiles are plain, any other host fails the test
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
  // The server enforces its policy here (e2e-server.sh). Apart from `guard`, which some tests replace
  policy: [
    async ({ context }, provide) => {
      const refused: string[] = [];
      context.on("console", (message) => {
        if (/Content Security Policy/i.test(message.text())) refused.push(message.text());
      });
      await provide();
      expect(refused, "refused by the Content-Security-Policy").toEqual([]);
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

/** A tile that nothing else on the map looks like. */
export const PINK_TILE = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z/AfAAQAAf8iCjrwAAAAAElFTkSuQmCC", "base64");

/**
 * The shares of the map that show `PINK_TILE` and something else: the canvas alone, without signs, buttons and the strip
 * the sheet lies over. A refused worker leaves tiles without lines, a refused tile host lines without tiles.
 */
export async function mapShares(page: Page) {
  const picture = await page.locator("[data-ready] canvas").screenshot({
    style: ".maplibregl-marker, .maplibregl-control-container { visibility: hidden !important }",
  });
  return page.evaluate(async (png) => {
    const bytes = Uint8Array.from(atob(png), (character) => character.charCodeAt(0));
    const image = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
    const context = new OffscreenCanvas(image.width, image.height).getContext("2d")!;
    context.drawImage(image, 0, 0);
    const { data } = context.getImageData(4, 4, image.width - 8, image.height - 32);
    let tiles = 0;
    for (let i = 0; i < data.length; i += 4) {
      const [red = 0, green = 0, blue = 0] = data.subarray(i, i + 3);
      if (red - green > 40 && blue - green > 40) tiles++;
    }
    const share = tiles / (data.length / 4);
    return { tiles: share, other: 1 - share };
  }, picture.toString("base64"));
}

async function checkAccessibility(page: Page) {
  const { violations } = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  const serious = violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(serious.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
}
