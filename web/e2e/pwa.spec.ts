import { expect, test } from "../scripts/e2e-fixture";
import type { Page } from "@playwright/test";

test.use({ serviceWorkers: "allow" });

/** Resolves once the client's worker, with its files stored, controls the page. */
const controlled = (page: Page) =>
  page.waitForFunction(() => navigator.serviceWorker.controller?.scriptURL.endsWith("/app/sw.js"));

/** Every address the browser's caches hold, by cache. */
const stored = (page: Page) =>
  page.evaluate(async () => {
    const all: Record<string, string[]> = {};
    for (const name of await caches.keys()) {
      const requests = await (await caches.open(name)).keys();
      all[name] = requests.map((request) => new URL(request.url).pathname);
    }
    return all;
  });

const marksDrawn = (page: Page) =>
  expect
    .poll(() => page.locator('img[src^="/static/brand/mark"]:visible').evaluate((img: HTMLImageElement) => img.naturalWidth))
    .toBeGreaterThan(0);

test("after one visit the app starts without a signal, and only program files are stored", async ({ page, context }, info) => {
  // The current app's worker first, on the whole site, registered as its pages do it
  await page.goto("/app/more");
  await page.evaluate(async () => {
    await navigator.serviceWorker.register("/sw.js", { scope: "/" });
  });
  await page.goto("/app/");
  await controlled(page);
  // Screens with personal data, through the worker
  for (const path of ["/app/areas", "/app/passes", "/app/more", "/app/"]) {
    await page.goto(path);
    await expect(page.locator("main h1")).toBeVisible();
  }

  const caches = await stored(page);
  const names = Object.keys(caches).toSorted();
  expect(names).toEqual([expect.stringMatching(/^slopelog-app-[0-9a-f]{16}$/), "slopelog-shell-v3"]);
  const [app, shell] = names.map((name) => caches[name]!);
  for (const address of app!) expect(address).toMatch(/^\/static\/(app\/assets\/[^/]+\.(js|mjs|css)|brand\/mark(-dark)?\.svg)$/);
  for (const address of shell!) expect(address).toMatch(/^\/static\/pwa\/[^/]+\.(html|png)$/);

  // The parts that are loaded when needed are stored with the rest, opened or not
  for (const part of ["areaScreens", "NextPage", "screens", "FeedbackPage", "ImportPage", "FixPage"]) {
    expect(app).toContainEqual(expect.stringContaining(`/assets/${part}-`));
  }

  await context.setOffline(true);
  for (const path of ["/app/", "/app/areas", "/app/next"]) {
    await page.goto(path);
    await expect(page.getByRole("navigation")).toBeVisible();
    await expect(page.getByRole("alert")).toContainText("Check your connection");
    await expect(page.locator("main h1")).toBeVisible();
    // The phone has the mark on the page, the desktop in the rail
    await marksDrawn(page);
  }
  await page.screenshot({ path: `e2e-results/screens/offline-${info.project.name}.png` });
  await page.getByRole("navigation").getByRole("link", { name: "Days" }).click();
  // Inside the worker's scope, so that a reload starts offline too
  await expect(page).toHaveURL(/\/app\/$/);
  await page.reload();
  await expect(page.getByRole("navigation")).toBeVisible();
});

// The sign-in page asks other hosts for files: still refused here, but not a failure of this test
const signIn = test.extend({
  guard: async ({ context, baseURL }, provide) => {
    await context.route((url) => url.origin !== baseURL, (route) => route.abort());
    await provide();
  },
});

signIn("with a signal the server still decides: a session that has ended goes to sign-in", async ({ page, context }) => {
  await page.goto("/app/");
  await controlled(page);
  await context.clearCookies();
  await page.goto("/app/areas");
  await expect(page).toHaveURL(/\/accounts\/login\/\?next=\/app\/areas$/);
});

for (const theme of ["light", "dark"] as const) {
  test.describe(theme, () => {
    test.use({ theme });

    test("another build: the prompt covers nothing, and Reload brings it", async ({ page, checkScreen }, info) => {
      // The first page is that of an older build: every script has another name than the worker knows, and imports
      // the others under their old names. So the old app, with the parts it loads later, runs once
      let entry = "";
      await page.route("**/app/more", async (route) => {
        const response = await route.fetch();
        const html = await response.text();
        entry = /src="\/static\/app\/assets\/(index-[^"]+\.js)"/.exec(html)![1]!;
        await route.fulfill({ response, body: html.replace(entry, "index-old.js") });
      });
      await page.route(/\/assets\/(index-old|old-[^/]+)\.js$/, async (route) => {
        const name = new URL(route.request().url()).pathname.split("/").at(-1)!;
        const now = name === "index-old.js" ? entry : name.slice("old-".length);
        const response = await route.fetch({ url: new URL(now, route.request().url()).href });
        const body = (await response.text()).replace(/(\.\/|assets\/)([\w-]+\.js)/g, (_, folder: string, file: string) =>
          file === entry ? `${folder}index-old.js` : `${folder}old-${file}`,
        );
        await route.fulfill({ response, body });
      });
      const early = ["old-areaScreens-", "old-NextPage-"].map((part) => page.waitForResponse((r) => r.url().includes(part)));
      await page.goto("/app/more");
      await Promise.all(early);

      const prompt = page.locator("[aria-live]").filter({ hasText: "A new version is ready." });
      await expect(prompt).toBeVisible();
      for (const button of await prompt.getByRole("button").all()) {
        const box = (await button.boundingBox())!;
        expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(44);
      }
      await checkScreen("new-version");
      await page.screenshot({ path: `e2e-results/screens/new-version-window-${info.project.name}-${theme}.png` });

      // With text at 200 %: clear of the tabs, and the end of the page can be scrolled clear of the prompt
      await page.evaluate(() => (document.documentElement.style.fontSize = "200%"));
      await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
      const card = (await prompt.locator("> *").boundingBox())!;
      const last = (await page.locator("main").boundingBox())!;
      expect(last.y + last.height).toBeLessThanOrEqual(card.y + 1);
      const nav = (await page.getByRole("navigation").boundingBox())!;
      if (info.project.name === "phone") expect(card.y + card.height).toBeLessThanOrEqual(nav.y - 7);
      else expect(card.x).toBeGreaterThanOrEqual(nav.x + nav.width);
      await page.evaluate(() => window.scrollTo(0, 0));
      const top = (await prompt.locator("> *").boundingBox())!;
      if (info.project.name === "phone") expect(top.y + top.height).toBeLessThanOrEqual(nav.y - 7);
      await page.screenshot({ path: `e2e-results/screens/new-version-large-window-${info.project.name}-${theme}.png` });
      await checkScreen("new-version-large");

      await page.unrouteAll();
      await prompt.getByRole("button", { name: "Reload" }).click();
      await expect(page.locator('script[type="module"]')).not.toHaveAttribute("src", /index-old/);
      await controlled(page);
      await expect(page.locator("main h1")).toBeVisible();
      await expect(prompt).toHaveCount(0);
    });
  });
}

test("the same build: no prompt, also when closed and started again", async ({ page }) => {
  await page.goto("/app/more");
  await controlled(page);
  await page.reload();
  await expect(page.locator("main h1")).toBeVisible();
  await page.evaluate(() => navigator.serviceWorker.getRegistration("/app/").then((r) => r!.update()));
  await expect(page.getByText("A new version is ready.")).toHaveCount(0);
});
