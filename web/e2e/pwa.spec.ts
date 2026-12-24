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

/** What the browser keeps of a user: on the device and in this tab. Not the program's files, nor scroll positions. */
const kept = (page: Page) =>
  page.evaluate(async () => {
    const names = (await caches.keys()).filter((name) => !/^slopelog-(app-[0-9a-f]{16}|shell-v3)$/.test(name));
    const keys = [...Object.keys(localStorage), ...Object.keys(sessionStorage)].filter((key) => key !== "react-router-scroll-positions");
    return [...names, ...keys].toSorted();
  });

// Sessions of their own: the stored one is for the other tests, and has to last
const ownSession = signIn.extend<{ signedIn: void; owner: string }>({
  storageState: { cookies: [], origins: [] },
  signedIn: [
    async ({ context, page }, provide) => {
      const address = "/accounts/login/";
      const html = await (await context.request.get(address)).text();
      const csrfmiddlewaretoken = /name="csrfmiddlewaretoken" value="([^"]+)"/.exec(html)![1]!;
      const form = { csrfmiddlewaretoken, login: "demo@slopelog.invalid", password: process.env.DEMO_PASSWORD! };
      // Playwright's error would print the form
      const response = await context.request
        .post(address, { form, headers: { Referer: `http://localhost:8001${address}` }, maxRedirects: 0 })
        .catch(() => {
          throw new Error("could not sign in");
        });
      expect(response.status()).toBe(302);
      await page.goto("/app/");
      await controlled(page);
      await expect(page.locator("main h1")).toBeVisible();
      await provide();
    },
    { auto: true },
  ],
  owner: async ({ page }, provide) => provide((await page.evaluate(() => localStorage.getItem("slopelog-owner")))!),
});

/** As the stored answers of user `owner` will be, with every other key there is. */
const store = (page: Page, owner: string) =>
  page.evaluate(async (user) => {
    for (const name of [`slopelog-data-${user}-a.js`, `slopelog-data-${user}-b.js`]) {
      await (await caches.open(name)).put("/api/v1/days", new Response("[]"));
    }
    for (const key of ["slopelog-areas", "slopelog-install", "slopelog-theme", "slopelog-theme-device"]) localStorage.setItem(key, "x");
    sessionStorage.setItem(`import-unsent:${user}`, "2");
    localStorage.setItem("slopelog-owner", user);
  }, owner);

/** Fills in the sign-in page. */
async function signInOn(page: Page) {
  await page.locator('input[name="login"]').fill("demo@slopelog.invalid");
  await page
    .locator('input[name="password"]')
    .fill(process.env.DEMO_PASSWORD!)
    .catch(() => {
      throw new Error("could not fill in the password");
    });
  await page.locator('input[name="password"]').press("Enter");
}

const DAY = /10 Jan 2026/;

ownSession("the client keeps nothing of the user that isn't known", async ({ page, context }) => {
  for (const path of ["areas", "next", "passes", "import", "feedback", "more", ""]) {
    await page.goto(`/app/${path}`);
    await expect(page.locator("main h1")).toBeVisible();
  }
  expect(await kept(page)).toEqual(["slopelog-install", "slopelog-owner", "slopelog-theme"]);
  expect(await page.evaluate(async () => (await indexedDB.databases()).length)).toBe(0);
  // Django's own, which only the server deletes: the client reads the first, the others are closed to scripts
  const cookies = (await context.cookies()).filter(({ httpOnly }) => !httpOnly);
  expect(cookies.map(({ name }) => name)).toEqual(["csrftoken"]);
});

ownSession("signing out in the client clears the device, also for another tab and an offline start", async ({ page, context, owner }) => {
  await store(page, owner);
  const other = await context.newPage();
  await other.goto("/app/");
  await expect(other.getByRole("link", { name: DAY })).toBeVisible();
  expect(await kept(page)).toHaveLength(8);

  await page.getByRole("navigation").getByRole("link", { name: "More" }).click();
  await page.getByRole("link", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/accounts\/logout\/$/);
  await page.locator('form[action="/accounts/logout/"] button').click();
  await expect(page).toHaveURL(/:8001\/$/);
  await expect(other).toHaveURL(/\/accounts\/login\//);
  await expect.poll(() => kept(page)).toEqual([]);
  expect(await kept(other)).toEqual([]);

  // Back, over the question and More, to the days
  await page.goBack();
  await page.goBack().catch(() => {});
  await expect(page).toHaveURL(/\/accounts\/login\//);
  await expect(page.getByText(DAY)).toHaveCount(0);

  await context.setOffline(true);
  await page.goto("/app/").catch(() => {});
  await expect(page.getByText(DAY)).toHaveCount(0);
});

ownSession("signing out on a page of the current app does the same", async ({ page, context, owner }) => {
  await store(page, owner);
  const other = await context.newPage();
  await other.goto("/app/days/1");
  await expect(other.locator("main h1")).toBeVisible();
  await page.goto("/accounts/logout/");
  expect(await kept(page)).toHaveLength(8);
  await page.locator('form[action="/accounts/logout/"] button').click();
  await expect(other).toHaveURL(/\/accounts\/login\//);
  await expect.poll(() => kept(page)).toEqual([]);
  expect(await kept(other)).toEqual([]);
});

ownSession("a session that has ended: nothing is left once somebody has signed in", async ({ page, context, owner }) => {
  await store(page, owner);
  await context.clearCookies({ name: "sessionid" });
  await page.goto("/home/");
  await expect(page).toHaveURL(/\/accounts\/login\//);
  await signInOn(page);
  await expect(page).toHaveURL(/\/home\/$/);
  await expect.poll(async () => (await kept(page)).filter((name) => name !== "timezoneSent")).toEqual([]);
});

ownSession("that the hint about installing is over outlasts an ended session", async ({ page, context }) => {
  const OVER = "over";
  await page.evaluate((value) => localStorage.setItem("slopelog-install", value), OVER);
  await context.clearCookies({ name: "sessionid" });
  // The client hears of it first, then the sign-in page, which deletes too
  await page.getByRole("navigation").getByRole("link", { name: "Areas" }).click();
  await expect(page).toHaveURL(/\/accounts\/login\//);
  expect(await kept(page)).toEqual(["slopelog-install"]);
  await signInOn(page);
  await expect(page.locator("main h1")).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem("slopelog-install"))).toBe(OVER);
});

ownSession("a page of another user, or a start of theirs, deletes what is there; one's own don't", async ({ page, owner }) => {
  await store(page, owner);
  for (const path of ["/coverage/", "/nothing-here/", "/home/", "/app/"]) {
    await page.goto(path);
    await expect(page.locator("h1").first()).toBeVisible();
    expect((await kept(page)).filter((name) => name !== "timezoneSent")).toHaveLength(8);
  }
  for (const path of ["/nothing-here/", "/app/"]) {
    await store(page, "999999");
    await page.evaluate((user) => sessionStorage.removeItem(`import-unsent:${user}`), owner);
    await page.goto(path);
    await expect(page.locator("h1").first()).toBeVisible();
    const own = path === "/app/" ? ["slopelog-install", "slopelog-owner", "slopelog-theme"] : [];
    await expect.poll(async () => (await kept(page)).filter((name) => name !== "timezoneSent")).toEqual(own);
  }
});

ownSession("brought back by the browser as it was, the page shows nothing before it has asked again", async ({ page, context }) => {
  await expect(page.getByRole("link", { name: DAY })).toBeVisible();
  await context.clearCookies({ name: "sessionid" });
  const shown = await page.evaluate(() => {
    window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true }));
    window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
    return getComputedStyle(document.querySelector("main h1")!).visibility;
  });
  expect(shown).toBe("hidden");
  await expect(page).toHaveURL(/\/accounts\/login\//);
});

/** Chooses two files on the import screen, neither of which gets sent: the first has no answer. */
async function chooseFiles(page: Page) {
  await page.route("**/api/v1/imports/files", () => {});
  await page.goto("/app/import");
  // "Sending…" shows before the upload is out: the tests mean the state in which it is
  const upload = page.waitForRequest("**/api/v1/imports/files");
  await page.locator('input[type="file"]').setInputFiles(
    ["a.gpx", "b.gpx"].map((name) => ({ name, mimeType: "application/gpx+xml", buffer: Buffer.from("<gpx/>") })),
  );
  await expect(page.getByText("Sending…")).toBeVisible();
  await expect(page.getByText("Waiting")).toBeVisible();
  await upload;
}

ownSession("the question before signing out changes nothing: another tab keeps its files until the answer", async ({ page, context, owner }) => {
  await store(page, owner);
  const other = await context.newPage();
  await chooseFiles(other);
  const before = await kept(page);
  await page.getByRole("navigation").getByRole("link", { name: "More" }).click();
  await page.getByRole("link", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/accounts\/logout\/$/);
  await other.waitForTimeout(1000);
  expect(await kept(page)).toEqual(before);
  await expect(other.getByText("Sending…")).toBeVisible();
  await expect(other.getByText("Waiting")).toBeVisible();

  await page.locator('form[action="/accounts/logout/"] button').click();
  await expect(other).toHaveURL(/\/accounts\/login\//);
  expect(await kept(other)).toEqual([]);
  await expect.poll(() => kept(page)).toEqual([]);
});

ownSession("a session that ended in one tab: the other says after sign-in which files weren't sent", async ({ page, context }) => {
  const other = await context.newPage();
  await chooseFiles(other);
  await context.clearCookies({ name: "sessionid" });
  await page.getByRole("navigation").getByRole("link", { name: "Areas" }).click();
  await expect(page).toHaveURL(/\/accounts\/login\//);
  await expect(other).toHaveURL(/\/accounts\/login\/\?next=\/app\/import$/);
  await signInOn(other);
  await expect(other).toHaveURL(/\/app\/import$/);
  await expect(other.getByRole("alert")).toContainText("2 files weren't sent.");
});

ownSession("somebody else's session in this browser: the days of the one before go from the screen", async ({ page, owner }) => {
  await expect(page.getByRole("link", { name: DAY })).toBeVisible();
  // As after a sign-in on a page that deletes nothing itself
  await page.route("**/api/v1/me", async (route) => {
    const response = await route.fetch().catch(() => {
      throw new Error("could not fetch /api/v1/me");
    });
    await route.fulfill({ response, json: { ...(await response.json()), id: Number(owner) + 1 } });
  });
  await page.route("**/api/v1/days?*", (route) => route.abort());
  // Coming back to the tab an hour later
  await page.clock.setFixedTime(Date.now() + 3_600_000);
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await expect(page.getByRole("alert")).toBeVisible({ timeout: 10_000 });
  await expect(page.getByText(DAY)).toHaveCount(0);
  expect(await page.evaluate(() => localStorage.getItem("slopelog-owner"))).toBe(String(Number(owner) + 1));
});
