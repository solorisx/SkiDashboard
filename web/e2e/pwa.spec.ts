import { AxeBuilder } from "@axe-core/playwright";
import { mapShares, PINK_TILE } from "../scripts/e2e-fixture";
import { expect, test } from "./helpers";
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

test("after one visit the app starts without a signal, and the worker stores only program files", async ({ page, context }, info) => {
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
    // The heading is there before the answers are
    if (path === "/app/areas") for (const answer of ["/api/v1/areas", "/api/v1/areas/totals"]) await expect.poll(() => answers(page)).toContain(answer);
    if (path === "/app/") await expect.poll(() => answers(page)).toContain("/api/v1/days");
  }

  const caches = await stored(page);
  // The user's answers have a cache of their own, which only the page fills and reads
  const names = Object.keys(caches)
    .filter((name) => !/^slopelog-data-\d+-index-[\w-]+\.js$/.test(name))
    .toSorted();
  expect(names).toEqual([expect.stringMatching(/^slopelog-app-[0-9a-f]{16}$/), "slopelog-shell-v3"]);
  const [app, shell] = names.map((name) => caches[name]!);
  for (const address of app!) expect(address).toMatch(/^\/static\/(app\/assets\/[^/]+\.(js|mjs|css)|brand\/mark(-dark)?\.svg)$/);
  for (const address of shell!) expect(address).toMatch(/^\/static\/pwa\/[^/]+\.(html|png)$/);

  // The parts that are loaded when needed are stored with the rest, opened or not
  for (const part of ["DayPage", "areaScreens", "NextPage", "screens", "FeedbackPage", "ImportPage", "FixPage"]) {
    expect(app).toContainEqual(expect.stringContaining(`/assets/${part}-`));
  }

  await context.setOffline(true);
  for (const path of ["/app/", "/app/areas", "/app/next"]) {
    await page.goto(path);
    await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
    if (path === "/app/next") await expect(page.getByRole("alert")).toContainText("Check your connection");
    else await expect(page.getByRole("alert")).toHaveCount(0);
    await expect(page.locator("main h1")).toBeVisible();
    // In the rail; the phone has none now that the user is known without a signal
    if (info.project.name !== "phone") await marksDrawn(page);
  }
  await page.screenshot({ path: `e2e-results/screens/offline-${info.project.name}.png` });
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Days" }).click();
  // Inside the worker's scope, so that a reload starts offline too
  await expect(page).toHaveURL(/\/app\/$/);
  await page.reload();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
});

// Under the enforced policy, with the map's worker started from a `blob:` address
test("the map draws tiles and lines under the policy, with and without a signal", async ({ page, context }) => {
  await context.route("http://tiles.invalid/**", (route) => route.fulfill({ contentType: "image/png", body: PINK_TILE }));
  const workers: string[] = [];
  page.on("worker", (worker) => workers.push(worker.url()));
  const drawn = async () => {
    await expect(page.locator("[data-ready]")).toBeVisible();
    await expect.poll(async () => (await mapShares(page)).tiles).toBeGreaterThan(0.5);
    await expect.poll(async () => (await mapShares(page)).other).toBeGreaterThan(0.003);
  };
  const policy = async () => (await page.reload())!.headers()["content-security-policy"];

  await page.goto("/app/");
  await controlled(page);
  await page.getByRole("link", { name: DAY }).click();
  await drawn();
  expect(workers.at(-1)).toMatch(/^blob:/);
  const online = await policy();
  expect(online).toContain("connect-src 'self' http://tiles.invalid");
  await drawn();
  await page.goto("/app/areas");
  await page.getByRole("link", { name: /^Fictive Peak/ }).click();
  await drawn();

  await context.setOffline(true);
  // The worker's built-in page
  expect(await policy()).toBe(online);
  await drawn();
  expect(workers.at(-1)).toMatch(/^blob:/);
});

/**
 * The page at `address` is that of another build: every script has another name than the worker knows, and imports the
 * others under their new names.
 */
async function otherBuild(page: Page, address: string, name: string) {
  let entry = "";
  await page.route(address, async (route) => {
    const response = await route.fetch();
    const html = await response.text();
    entry = /src="\/static\/app\/assets\/(index-[^"]+\.js)"/.exec(html)![1]!;
    await route.fulfill({ response, body: html.replace(entry, `index-${name}.js`) });
  });
  await page.route(new RegExp(`/assets/(index-${name}|${name}-[^/]+)\\.js$`), async (route) => {
    const asked = new URL(route.request().url()).pathname.split("/").at(-1)!;
    const now = asked === `index-${name}.js` ? entry : asked.slice(name.length + 1);
    const response = await route.fetch({ url: new URL(now, route.request().url()).href });
    const body = (await response.text()).replace(/(\.\/|assets\/)([\w-]+\.js)/g, (_, folder: string, file: string) =>
      file === entry ? `${folder}index-${name}.js` : `${folder}${name}-${file}`,
    );
    await route.fulfill({ response, body });
  });
}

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
      // The old app, with the parts it loads later, runs once
      await otherBuild(page, "**/app/more", "old");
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
      const nav = (await page.getByRole("navigation", { name: "Main" }).boundingBox())!;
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
    const names = (await caches.keys())
      .filter((name) => !/^slopelog-(app-[0-9a-f]{16}|shell-v3)$/.test(name))
      .map((name) => name.replace(/(-data-\d+)-index-[\w-]+\.js$/, "$1"));
    const keys = [...Object.keys(localStorage), ...Object.keys(sessionStorage)].filter((key) => key !== "react-router-scroll-positions");
    return [...names, ...keys].toSorted();
  });

// Sessions of their own: the stored one is for the other tests, and has to last
const ownSession = signIn.extend<{ signedIn: void; owner: string }>({
  storageState: { cookies: [], origins: [] },
  signedIn: [
    async ({ context, page }, provide, info) => {
      // Each signs in, and the server allows 30 sign-ins a minute; none of them depends on the window
      info.skip(info.project.name !== "phone", "once is enough");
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

/** As if older builds had stored answers of user `owner`, and with every other key there is. */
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

ownSession("the client keeps nothing of the user that isn't known", async ({ page, context, owner }) => {
  for (const path of ["areas", "next", "passes", "import", "feedback", "more", ""]) {
    await page.goto(`/app/${path}`);
    await expect(page.locator("main h1")).toBeVisible();
    // The heading is there before the map of the suggested area is asked for, which notes the area's id
    if (path === "next") await expect.poll(() => page.evaluate(() => localStorage.getItem("slopelog-areas"))).toMatch(/^\[\d+(,\d+)*\]$/);
  }
  expect(await kept(page)).toEqual(["slopelog-areas", `slopelog-data-${owner}`, "slopelog-install", "slopelog-owner", "slopelog-theme"]);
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
  expect(await kept(page)).toHaveLength(7);

  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "More" }).click();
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
  expect(await kept(page)).toHaveLength(7);
  await page.locator('form[action="/accounts/logout/"] button').click();
  await expect(other).toHaveURL(/\/accounts\/login\//);
  await expect.poll(() => kept(page)).toEqual([]);
  expect(await kept(other)).toEqual([]);
});

ownSession("a session that has ended: nothing is left once somebody has signed in", async ({ page, context, owner }) => {
  await store(page, owner);
  await context.clearCookies({ name: "sessionid" });
  await page.goto("/accounts/email/");
  await expect(page).toHaveURL(/\/accounts\/login\//);
  await signInOn(page);
  await expect(page).toHaveURL(/\/accounts\/email\/$/);
  await expect.poll(async () => (await kept(page)).filter((name) => name !== "timezoneSent")).toEqual([]);
});

ownSession("that the hint about installing is over outlasts an ended session", async ({ page, context }) => {
  const OVER = "over";
  await page.evaluate((value) => localStorage.setItem("slopelog-install", value), OVER);
  await context.clearCookies({ name: "sessionid" });
  // The client hears of it first, then the sign-in page, which deletes too
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Areas" }).click();
  await expect(page).toHaveURL(/\/accounts\/login\//);
  expect(await kept(page)).toEqual(["slopelog-install"]);
  await signInOn(page);
  await expect(page.locator("main h1")).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem("slopelog-install"))).toBe(OVER);
});

ownSession("a page of another user, or a start of theirs, deletes what is there; one's own don't", async ({ page, owner }) => {
  await store(page, owner);
  for (const path of ["/coverage/", "/nothing-here/", "/accounts/email/", "/app/"]) {
    await page.goto(path);
    await expect(page.locator("h1").first()).toBeVisible();
    // The client itself drops the answers of the two older builds
    expect((await kept(page)).filter((name) => name !== "timezoneSent")).toHaveLength(path === "/app/" ? 7 : 9);
  }
  for (const path of ["/nothing-here/", "/app/"]) {
    await store(page, "999999");
    await page.evaluate((user) => sessionStorage.removeItem(`import-unsent:${user}`), owner);
    await page.goto(path);
    await expect(page.locator("h1").first()).toBeVisible();
    const own = path === "/app/" ? [`slopelog-data-${owner}`, "slopelog-install", "slopelog-owner", "slopelog-theme"] : [];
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

const MARK = "slopelog-signing-out";
const SIGNED_OUT = "You're signed out on this device";
/** Everything that names the user or shows a day. */
const PERSONAL = /demo|10 Jan 2026/i;

/** Signs out without a signal, through More. */
async function signOutOffline(page: Page, loseSignal: () => Promise<unknown> = () => page.context().setOffline(true)) {
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "More" }).click();
  await loseSignal();
  await page.getByRole("link", { name: "Sign out" }).click();
  await expect(page.getByRole("button", { name: "Stay signed in" })).toBeFocused();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: SIGNED_OUT })).toBeFocused();
}

/** What there is of the page in this browser window. */
const shown = () => [getComputedStyle(document.documentElement).display, document.title, document.body?.textContent ?? ""];

/** Whether the browser's cookies still hold a session. */
const signedInStill = async (page: Page) => (await page.context().request.get("/api/v1/me")).status() === 200;

ownSession("signing out without a signal: this tab, another, a restart; then the session ends by itself", async ({ page, context, owner }) => {
  await store(page, owner);
  const other = await context.newPage();
  await other.goto("/app/");
  await expect(other.getByRole("link", { name: DAY })).toBeVisible();
  await signOutOffline(page);
  await expect(other.getByRole("heading", { name: SIGNED_OUT })).toBeVisible();
  await expect.poll(() => kept(page)).toEqual([MARK]);
  await expect.poll(() => kept(other)).toEqual([MARK]);
  await page.goto("/app/days/1");
  await expect(page.getByRole("heading", { name: SIGNED_OUT })).toBeVisible();
  await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
  await expect(page.getByText(PERSONAL)).toHaveCount(0);

  await context.setOffline(false);
  // Whichever tab was first, the other starts again and is asked to sign in
  await expect(page).toHaveURL(/:8001\/($|accounts\/login\/)/);
  await expect(other).toHaveURL(/:8001\/($|accounts\/login\/)/);
  expect(await signedInStill(page)).toBe(false);
  await expect.poll(() => kept(page)).toEqual([]);
});

ownSession("signed out without a signal, a page of the server opened next: the session ends before it shows anything", async ({ page, context }) => {
  await signOutOffline(page);
  // That screen would end the session itself: as it is left, the browser tells it that the signal is back
  await page.evaluate(() => void (window.fetch = () => new Promise(() => {})));
  await page.goto("about:blank");
  // The old app in this browser: its sign-in page would else lead a signed-in user into the client, not to a page
  await context.addCookies([{ name: "slopelog-old-app", value: "1", url: "http://localhost:8001" }]);
  // Held for a while, to look at the page meanwhile; the first pages get no answer, so that the next has it to do again
  let answers = false;
  await context.route("**/accounts/logout/", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 1000));
    return answers ? route.continue() : route.abort();
  });
  await context.setOffline(false);
  for (const path of ["/accounts/login/", "/nothing-here/", "/activities/map/1/", "/accounts/email/"]) {
    answers = path === "/accounts/email/";
    const posted = page.waitForRequest((request) => request.method() === "POST");
    await page.goto(path, { waitUntil: "commit" });
    await posted;
    expect(await page.evaluate(shown)).toEqual(["none", "", ""]);
    if (!answers) await expect(page.getByRole("button", { name: "Try again" })).toBeFocused();
  }
  await expect(page).toHaveURL(/:8001\/$/);
  await expect(page.locator("h1").first()).toBeVisible();
  expect(await signedInStill(page)).toBe(false);
  await expect.poll(() => kept(page)).toEqual([]);
});

ownSession("signed in again since: the newer session stays, and the mark goes", async ({ page, context }) => {
  for (const path of ["/accounts/email/", "/app/"]) {
    await page.evaluate((mark) => localStorage.setItem(mark, "of-the-session-before"), MARK);
    await page.goto(path);
    await expect(page.locator("h1").first()).toBeVisible();
    expect(await kept(page)).not.toContain(MARK);
  }
  await expect(page.getByRole("link", { name: DAY })).toBeVisible();
  // While the request is on its way: refused, as it carries the mark and not the cookie
  await signOutOffline(page);
  await page.route("**/accounts/logout/", async (route) => {
    await context.addCookies([{ name: "csrftoken", value: "n".repeat(32), url: "http://localhost:8001" }]);
    await route.fallback({ headers: { ...route.request().headers(), cookie: (await context.cookies()).map(({ name, value }) => `${name}=${value}`).join("; ") } });
  });
  await context.setOffline(false);
  await expect(page.getByRole("link", { name: "Sign out" })).toBeVisible();
  expect(await signedInStill(page)).toBe(true);
  expect(await kept(page)).not.toContain(MARK);
});

ownSession("signed out without a signal, then refused with the same cookie, an error or silence: no loop, nothing of the user", async ({ page, context }) => {
  // The silence takes 10 seconds each time
  ownSession.setTimeout(90_000);
  await signOutOffline(page);
  let status = 403;
  let asked = 0;
  await context.route("**/accounts/logout/", (route) => {
    asked += 1;
    return status ? route.fulfill({ status, body: "" }) : undefined;
  });
  const again = page.getByRole("button", { name: "Try again" });
  // Each answer is awaited: a request of a page that is being left can pass the route
  const answered = () => page.waitForResponse("**/accounts/logout/");
  await Promise.all([answered(), context.setOffline(false)]);
  for (status of [403, 500, 0]) {
    for (const path of ["/app/", "/accounts/email/"]) {
      await page.goto(path, { waitUntil: "commit" });
      await expect(again).toBeVisible({ timeout: 13_000 });
      await expect(page.getByText(PERSONAL)).toHaveCount(0);
      expect(await kept(page)).toEqual([MARK]);
      const before = asked;
      await Promise.all([status ? answered() : undefined, again.click()]);
      await expect.poll(() => asked).toBe(before + 1);
    }
  }
  expect(await signedInStill(page)).toBe(true);
  await context.unroute("**/accounts/logout/");
  await page.goto("/accounts/email/");
  await expect(page).toHaveURL(/:8001\/$/);
  expect(await signedInStill(page)).toBe(false);
});

ownSession("an answer to /me that comes after signing out shows no day and names no owner", async ({ page, context }) => {
  let release: (() => void) | undefined;
  const held = new Promise<void>((resolve) => (release = resolve));
  const late = await context.newPage();
  await late.route("**/api/v1/me", async (route) => {
    const response = await route.fetch().catch(() => {
      throw new Error("could not fetch /api/v1/me");
    });
    await held;
    await route.fulfill({ response });
  });
  await late.goto("/app/", { waitUntil: "commit" });
  await expect(late.getByText("Loading…")).toBeVisible();
  // The server is there for that tab's question only
  await context.route("**/accounts/logout/", (route) => route.abort());
  await signOutOffline(page, () => page.route("**/api/v1/me", (route) => route.abort()));
  release!();
  await expect(late.getByRole("heading", { name: SIGNED_OUT })).toBeVisible();
  await expect(late.getByText(DAY)).toHaveCount(0);
  expect(await kept(page)).toEqual([MARK]);
});

ownSession("asked without a signal: files that weren't sent are named, staying changes nothing; both screens are accessible", async ({ page, context, owner }) => {
  // At 320 px, with large text and in the dark
  const fits = async () => {
    const phone = page.viewportSize()!;
    for (const [dark, width] of [[false, phone.width], [true, phone.width], [false, 1280]] as const) {
      await page.setViewportSize({ width, height: phone.height });
      await page.evaluate((on) => document.documentElement.classList.toggle("dark", on), dark);
      const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
      expect(violations.map(({ id }) => id)).toEqual([]);
    }
    await page.setViewportSize({ width: 320, height: 640 });
    await page.evaluate(() => (document.documentElement.style.fontSize = "200%"));
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
    await page.evaluate(() => (document.documentElement.style.fontSize = ""));
    await page.setViewportSize(phone);
  };
  await chooseFiles(page);
  await store(page, owner);
  const before = await kept(page);
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "More" }).click();
  await context.setOffline(true);
  await page.getByRole("link", { name: "Sign out" }).click();
  await expect(page.getByRole("button", { name: "Stay signed in" })).toBeFocused();
  await expect(page.getByText("2 files weren't sent. They will be lost.")).toBeVisible();
  await fits();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("link", { name: "Sign out" })).toBeFocused();
  expect(await kept(page)).toEqual(before);
  await page.keyboard.press("Enter");
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
  await fits();
});

ownSession("the question before signing out changes nothing: another tab keeps its files until the answer", async ({ page, context, owner }) => {
  await store(page, owner);
  const other = await context.newPage();
  await chooseFiles(other);
  const before = await kept(page);
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "More" }).click();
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
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Areas" }).click();
  await expect(page).toHaveURL(/\/accounts\/login\//);
  await expect(other).toHaveURL(/\/accounts\/login\/\?next=\/app\/import$/);
  await signInOn(other);
  await expect(other).toHaveURL(/\/app\/import$/);
  await expect(other.getByRole("alert")).toContainText("2 files weren't sent.");
});

/** From now on, or once `/season` is asked for, every answer is the next user's, as the server gives them: the id in `/me` and the header agree. */
const nextUser = (page: Page, id: number, fromSeason = false) => {
  let changed = !fromSeason;
  return page.route("**/api/v1/**", async (route) => {
    changed ||= route.request().url().endsWith("/season");
    if (!changed) return route.continue();
    const response = await route.fetch().catch(() => {
      throw new Error("could not fetch an answer");
    });
    const headers = { ...response.headers(), "x-slopelog-user": String(id) };
    if (!route.request().url().endsWith("/me")) return route.fulfill({ response, headers });
    await route.fulfill({ response, headers, json: { ...(await response.json()), id } });
  });
};
const starts = (page: Page) => {
  const seen = { count: 0 };
  page.on("domcontentloaded", () => seen.count++);
  return seen;
};

ownSession("somebody else's session in this browser: the days of the one before go from the screen", async ({ page, owner }) => {
  await expect(page.getByRole("link", { name: DAY })).toBeVisible();
  const started = starts(page);
  // As after a sign-in on a page that deletes nothing itself
  await nextUser(page, Number(owner) + 1);
  await page.route("**/api/v1/days?*", (route) => route.abort());
  // Coming back to the tab an hour later
  await page.clock.setFixedTime(Date.now() + 3_600_000);
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await expect(page.getByRole("alert")).toBeVisible({ timeout: 10_000 });
  await expect(page.getByText(DAY)).toHaveCount(0);
  expect(await page.evaluate(() => localStorage.getItem("slopelog-owner"))).toBe(String(Number(owner) + 1));
  expect(started.count).toBe(1);
});

ownSession("the session changes while the page loads: it starts again once, and keeps nothing of the one before", async ({ page, owner }) => {
  const next = Number(owner) + 1;
  await expect.poll(() => answers(page, owner)).toContain("/api/v1/season");
  const started = starts(page);
  // `/me` still answers the one before, the season already the next user
  await nextUser(page, next, true);
  await page.goto("/app/");
  await expect.poll(() => started.count).toBe(2);
  await expect(page.locator("main h1")).toBeVisible();
  await expect.poll(() => answers(page, String(next))).toContain("/api/v1/season");
  await page.waitForTimeout(2000);
  // The load itself, and one more
  expect(started.count).toBe(2);
  expect(await answers(page, owner)).toEqual([]);
  expect(await page.evaluate(() => localStorage.getItem("slopelog-owner"))).toBe(String(next));
});

const offlineLine = (page: Page) => page.locator("p", { has: page.getByRole("status") }).filter({ hasText: /^(Offline|Can't reach Slopelog|Connecting to Slopelog)/ });
/** The addresses of the answers stored for `user`, or for anybody. */
const answers = (page: Page, user = "\\d+") =>
  page.evaluate(async (pattern) => {
    const names = (await caches.keys()).filter((name) => new RegExp(pattern).test(name));
    const keys = await Promise.all(names.map(async (name) => (await caches.open(name)).keys()));
    return keys.flat().map(({ url }) => new URL(url).pathname);
  }, `^slopelog-data-${user}-`);

/** The builds that have answers stored. */
const builds = (page: Page) =>
  page.evaluate(async () => (await caches.keys()).flatMap((name) => /^slopelog-data-\d+-(.+)$/.exec(name)?.[1] ?? []).toSorted());

ownSession("after an update whose install didn't finish, what was stored is there without a signal", async ({ page, context, owner }) => {
  await page.getByRole("link", { name: DAY }).click();
  await expect.poll(async () => (await answers(page, owner)).filter((path) => /days\/\d+/.test(path))).toHaveLength(2);
  const day = new URL(page.url()).pathname;
  const headline = await page.locator("main h1").innerText();
  const [installed] = await builds(page);

  // The new build's page comes from the server, and its worker never gets to install: the old one stays
  const cdp = await context.newCDPSession(page);
  await cdp.send("Network.enable");
  await cdp.send("Network.setBypassServiceWorker", { bypass: true });
  await otherBuild(page, "**/app/", "new");
  await page.goto("/app/");
  await expect(page.locator('script[type="module"]')).toHaveAttribute("src", /index-new/);
  await expect(page.getByRole("link", { name: DAY })).toBeVisible();
  await expect.poll(() => builds(page)).toContain("index-new.js");
  await page.unrouteAll({ behavior: "wait" });
  await cdp.send("Network.setBypassServiceWorker", { bypass: false });

  await context.setOffline(true);
  await page.goto("/app/");
  await expect(page.locator('script[type="module"]')).not.toHaveAttribute("src", /index-new/);
  await expect(page.getByRole("link", { name: DAY })).toBeVisible();
  await expect(offlineLine(page)).toHaveText(/data from/);
  await page.goto(day);
  await expect(page.locator("main h1")).toHaveText(headline);

  // The build that no worker has goes once this one has fetched its list and last days again
  await context.setOffline(false);
  await page.goto("/app/");
  await expect.poll(() => builds(page), { timeout: 30_000 }).toEqual([installed]);
});

ownSession("what was opened opens again without a signal, says how old it is, and is fresh once the signal is back", async ({ page, context, owner }) => {
  // Longer than the list and the day are thought fresh
  ownSession.setTimeout(60_000);
  await page.getByRole("link", { name: DAY }).click();
  await expect(page).toHaveURL(/\/app\/days\/\d+/);
  await expect.poll(async () => (await answers(page, owner)).filter((path) => /days\/\d+/.test(path))).toHaveLength(2);
  const day = new URL(page.url()).pathname;
  const headline = await page.locator("main h1").innerText();
  await page.goto("/app/areas");
  const area = page.locator('main li a[href^="/app/areas/"]').first();
  const areaName = await area.textContent();
  await area.click();
  await expect(page).toHaveURL(/\/app\/areas\/\d+/);
  const areaPath = new URL(page.url()).pathname;
  await expect.poll(() => answers(page, owner)).toContain(`/api/v1${areaPath.slice(4)}/ridden`);
  const areaTitle = await page.locator("main h1").innerText();

  await context.setOffline(true);
  await page.goto("/app/");
  await expect(page.getByRole("link", { name: DAY })).toBeVisible();
  await expect(offlineLine(page)).toHaveText(/^Offline · data from \d\d:\d\d$/);
  await page.goto(day);
  await expect(page.locator("main h1")).toHaveText(headline);
  await expect(offlineLine(page)).toHaveText(/data from/);
  await page.goto(areaPath);
  await expect(page.locator("main h1")).toHaveText(areaTitle);
  await expect(offlineLine(page)).toHaveText(/data from/);
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Areas" }).click();
  await expect(page.locator('main li a[href^="/app/areas/"]').first()).toHaveText(areaName!);
  await page.goto("/app/days/999999");
  await expect(page.getByText("You're offline, and this page isn't stored on this device yet.")).toBeVisible();

  await page.goto("/app/");
  await expect(offlineLine(page)).toBeVisible();
  const fresh = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/v1/days" && response.ok());
  await context.setOffline(false);
  await fresh;
  await expect(offlineLine(page)).toHaveCount(0);
  await expect(page.getByRole("link", { name: DAY })).toBeVisible();
});

ownSession("the trips and a trip that were opened open again without a signal", async ({ page, context, owner }) => {
  await page.goto("/app/trips?days=all");
  await page.locator("main li a").first().click();
  await expect(page).toHaveURL(/\/app\/trips\/\d+$/);
  const trip = new URL(page.url()).pathname;
  await expect(page.getByRole("button", { name: "Rename the trip" })).toBeVisible();
  const title = await page.locator("main h1").innerText();
  await expect.poll(() => answers(page, owner)).toContain("/api/v1/trips");
  await expect.poll(() => answers(page, owner)).toContain(`/api/v1${trip.slice(4)}`);

  await context.setOffline(true);
  await page.goto("/app/trips?days=all");
  await expect(page.locator("main li a").first()).toBeVisible();
  await expect(offlineLine(page)).toHaveText(/data from/);
  await page.goto(trip);
  await expect(page.locator("main h1")).toHaveText(title);
  await expect(offlineLine(page)).toHaveText(/data from/);
});

// Writes to the seeded account and puts the name back: once, not in both sizes at a time
ownSession("after a rename Days, Areas and the trips still open without a signal", async ({ page, context, owner }, info) => {
  ownSession.skip(info.project.name !== "phone", "writes");
  await page.goto("/app/areas");
  await expect.poll(() => answers(page, owner)).toContain("/api/v1/areas");
  await page.goto("/app/trips?days=all");
  await page.locator("main li a").first().click();
  await page.getByRole("button", { name: "Rename the trip" }).click();
  await page.getByLabel("Name of the trip").fill("A made-up name");
  // The list is read again though it is not on the screen
  const list = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/v1/trips");
  await page.getByRole("button", { name: "Save" }).click();
  await list;
  await expect.poll(() => answers(page, owner)).toContain("/api/v1/trips");

  await context.setOffline(true);
  await page.goto("/app/");
  await expect(page.getByRole("link", { name: DAY })).toBeVisible();
  await page.goto("/app/areas");
  await expect(page.locator('main li a[href^="/app/areas/"]').first()).toBeVisible();
  await page.goto("/app/trips?days=all");
  await expect(page.getByRole("main")).toContainText("A made-up name");

  await context.setOffline(false);
  await page.locator("main li a", { hasText: "A made-up name" }).click();
  await page.getByRole("button", { name: "Rename the trip" }).click();
  await page.getByRole("button", { name: "Use the automatic name" }).click();
  await expect(page.locator("main h1")).not.toHaveText("A made-up name");
});

ownSession("an answer that arrives after the sign-out, or is about somebody else, isn't kept or shown", async ({ page, context, owner }) => {
  await expect.poll(() => answers(page, owner)).toContain("/api/v1/days");
  let release: (() => void) | undefined;
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route("**/api/v1/areas", async (route) => {
    const response = await route.fetch().catch(() => {
      throw new Error("could not fetch the areas");
    });
    await held;
    await route.fulfill({ response });
  });
  // Without the restart that the sign-out in another tab brings: the answer meets a page that knows nothing yet
  await page.evaluate(() => window.addEventListener("storage", (event) => event.stopImmediatePropagation(), { capture: true }));
  const asked = page.waitForRequest("**/api/v1/areas");
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Areas" }).click();
  await asked;
  const other = await context.newPage();
  await other.goto("/accounts/logout/");
  await other.locator('form[action="/accounts/logout/"] button').click();
  await expect(other).toHaveURL(/:8001\/$/);
  release!();
  await page.waitForTimeout(1000);
  expect(await answers(other)).toEqual([]);
  expect((await kept(other)).filter((name) => name.includes("data"))).toEqual([]);
});

ownSession("the session has changed in another tab: the page starts again, and nothing of either is kept", async ({ page, owner }) => {
  await expect.poll(() => answers(page, owner)).toContain("/api/v1/days");
  const theirs = String(Number(owner) + 1);
  await page.route("**/api/v1/areas", async (route) => {
    const response = await route.fetch().catch(() => {
      throw new Error("could not fetch the areas");
    });
    await route.fulfill({ response, headers: { ...response.headers(), "x-slopelog-user": theirs } });
  });
  // The page starts again before anything of the answer is there: its next request has to go through
  const again = page.waitForEvent("load");
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Areas" }).click();
  await again;
  await page.unroute("**/api/v1/areas");
  expect(await answers(page, theirs)).toEqual([]);
  await expect.poll(() => answers(page, owner)).not.toContain("/api/v1/days");
});

ownSession("a silent server: the stored days after 5 seconds, the next page at once", async ({ page, context, owner }) => {
  await page.goto("/app/areas");
  await expect.poll(() => answers(page, owner)).toContain("/api/v1/areas/totals");
  await expect.poll(() => answers(page, owner)).toContain("/api/v1/days");
  // Only one address is slow: its age is shown, and nothing is asked for again
  const totals = "**/api/v1/areas/totals*";
  await page.route(totals, () => {});
  await page.reload();
  const line = page.locator("p").filter({ hasText: /^Showing data from \d\d:\d\d$/ });
  await expect(line).toBeVisible({ timeout: 8000 });
  let requests = 0;
  page.on("request", (request) => request.url().includes("/api/") && requests++);
  await page.waitForTimeout(2000);
  expect(requests).toBe(0);
  await expect(line).toBeVisible();
  await page.unroute(totals);

  await context.route("**/api/v1/**", () => {});
  await page.goto("/app/");
  await page.waitForTimeout(3000);
  await expect(page.getByText(DAY)).toHaveCount(0);
  await expect(page.getByRole("link", { name: DAY })).toBeVisible({ timeout: 4000 });
  await expect(offlineLine(page)).toHaveText(/^Connecting to Slopelog… · data from \d\d:\d\d$/);
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Areas" }).click();
  await expect(page.locator('main li a[href^="/app/areas/"]').first()).toBeVisible({ timeout: 1500 });
});

ownSession("a starting server, with nothing stored: connecting and loading, then the days by themselves", async ({ page, owner }) => {
  // Three refused questions, five seconds apart
  ownSession.setTimeout(60_000);
  await expect.poll(() => answers(page, owner)).toContain("/api/v1/days");
  let refused = 0;
  await page.route("**/api/v1/**", (route) => {
    if (refused >= 3) return route.continue();
    if (new URL(route.request().url()).pathname === "/api/v1/me") refused++;
    return route.fulfill({ status: 502, contentType: "text/html", body: "<h1>Bad gateway</h1>" });
  });
  await page.evaluate(async () => {
    for (const name of await caches.keys()) if (name.startsWith("slopelog-data-")) await caches.delete(name);
  });
  await page.goto("/app/");
  await expect(page.getByText("Connecting to Slopelog…")).toBeVisible();
  await expect(page.getByText("Loading…")).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
  // Seen on the way, as any alert would be gone again by the end
  await page.evaluate(() => {
    new MutationObserver(() => document.querySelector("[role=alert]") && document.body.setAttribute("data-alerted", "")).observe(document.body, { childList: true, subtree: true });
  });
  await expect(page.getByRole("link", { name: DAY })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("Connecting to Slopelog…")).toHaveCount(0);
  await expect(page.locator("body[data-alerted]")).toHaveCount(0);
  expect(refused).toBe(3);
});

ownSession("the offline line: accessible, on every width and with large text", async ({ page, context, owner }) => {
  await expect.poll(() => answers(page, owner)).toContain("/api/v1/days");
  await context.setOffline(true);
  await page.goto("/app/");
  await expect(offlineLine(page)).toBeVisible();
  for (const [dark, width, size] of [[false, 360, ""], [true, 360, "200%"], [true, 1280, ""], [false, 320, "200%"]] as const) {
    await page.setViewportSize({ width, height: 740 });
    await page.evaluate(([on, text]) => {
      document.documentElement.classList.toggle("dark", on);
      document.documentElement.style.fontSize = text;
    }, [dark, size] as const);
    const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
    expect(violations.map(({ id }) => id)).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    const box = (await offlineLine(page).locator("..").boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(36);
    // First on the page, and beside the rail on a wide window
    expect(box.y).toBe(0);
    if (width === 1280) expect(box.x).toBeGreaterThan(96);
  }
});

ownSession("without the part that signs out when there is no signal, nothing is stored, and what was goes", async ({ page, context, owner }) => {
  const part = /\/SignedOut-[\w-]+\.js$/;
  await expect.poll(() => answers(page, owner)).toContain("/api/v1/days");
  // Neither in the worker's cache nor from the server
  await context.route(part, (route) => route.abort());
  await page.evaluate(async (pattern) => {
    for (const name of (await caches.keys()).filter((key) => key.startsWith("slopelog-app-"))) {
      const cache = await caches.open(name);
      for (const request of await cache.keys()) if (new RegExp(pattern).test(request.url)) await cache.delete(request);
    }
  }, part.source);
  await page.goto("/app/");
  await expect(page.getByRole("link", { name: DAY })).toBeVisible();
  await page.waitForTimeout(1000);
  expect(await answers(page)).toEqual([]);
});

ownSession("after one start the last days are there without a signal with their maps, though never opened, and so is an area opened before", async ({ page, context, owner }) => {
  // The five seconds before it begins, and the rest of a day in between
  ownSession.setTimeout(60_000);
  const outside: string[] = [];
  const asked: string[] = [];
  const origin = new URL(page.url()).origin;
  // From the pages and from the app's worker
  context.on("request", (request) => {
    const url = new URL(request.url());
    if (url.origin !== origin && url.protocol !== "blob:") outside.push(url.href);
    else if (url.pathname.startsWith("/api/v1/")) asked.push(url.pathname + url.search);
  });
  await page.goto("/app/areas/1");
  await expect(page.locator("main h1")).toBeVisible();
  await page.goto("/app/");
  await controlled(page);
  const links = page.locator('main a[href^="/app/days/"]');
  await expect(links.first()).toBeVisible();
  const days = await links.evaluateAll((all) => all.map((link) => link.getAttribute("href")!));
  outside.length = 0;
  // The last step: the figures of this season, which nobody has opened
  await page.waitForResponse(/\/areas\/1\/ridden\?season=/, { timeout: 30_000 });
  await expect.poll(async () => (await answers(page, owner)).filter((path) => /\/days\/\d+\/map$/.test(path))).toHaveLength(days.length);
  await expect.poll(async () => (await answers(page, owner)).filter((path) => path.endsWith("/areas/1/ridden"))).toHaveLength(2);
  expect(outside).toEqual([]);

  // The next start asks for its own screen only
  asked.length = 0;
  await page.reload();
  await expect(links.first()).toBeVisible();
  await page.waitForTimeout(7000);
  expect(asked.filter((path) => !/\/(me|season|days\?[^/]*|settings[^/]*|client-errors)$/.test(path))).toEqual([]);

  await context.setOffline(true);
  await page.goto(days[0]!);
  await expect(page.locator("main h1")).toBeVisible();
  // Outside the covered areas there may be no more than a track
  await expect(page.locator("[data-ready]")).toBeVisible();
  await page.goto(days.at(-1)!);
  await expect(page.locator("[data-ready]")).toBeVisible();

  const from = Date.now();
  await page.goto("/app/areas/1");
  await expect(page.locator("[data-ready]")).toBeVisible();
  expect(Date.now() - from).toBeLessThan(2000);
  await expect(page.getByRole("heading", { name: /lifts ridden$/ })).toBeVisible();
  await page.getByRole("combobox", { name: "Period" }).selectOption("this");
  await expect(page.getByRole("heading", { name: /ridden this season$/ }).first()).toBeVisible();
  // Some line near the middle
  const map = (await page.locator("[data-ready]").boundingBox())!;
  const tapped = page.locator("main output").filter({ has: page.getByRole("button", { name: "Close" }) });
  await expect(async () => {
    for (let step = 1; step < 12 && !(await tapped.count()); step++) {
      await page.mouse.click(map.x + map.width / 2, map.y + (map.height * step) / 14);
    }
    await expect(tapped).toHaveCount(1, { timeout: 500 });
  }).toPass({ timeout: 5000 });
});

/**
 * As another app shares: a post to the share address, which the worker takes. Not by a form: the browser under test
 * can't read files submitted that way. Returns where a form's post would have been sent on to.
 */
const share = (page: Page, ...names: string[]) =>
  page.evaluate(async (files) => {
    const form = new FormData();
    for (const name of files) form.append("files", new File(["<gpx></gpx>"], name));
    const response = await fetch("/app/share", { method: "POST", body: form, redirect: "manual" });
    return response.type;
  }, names);

/** The names of the files that wait on the device. */
const waitingFiles = (page: Page) =>
  page.evaluate(async () => {
    const cache = await caches.open("slopelog-share");
    // In one go: a file may be deleted between a list and a look
    return (await cache.matchAll()).map((answer) => decodeURIComponent(answer.headers.get("X-Name")!)).toSorted();
  });

const card = (page: Page) => page.locator("[data-shared]");

/** Stands for the server's import, so that the account keeps its days. Returns how many files came. */
async function takeFiles(page: Page) {
  let taken = 0;
  await page.route("**/api/v1/imports/files", (route) => {
    taken += 1;
    return route.fulfill({ json: { id: null, result: "duplicate", reason: null, day_id: 1 } });
  });
  return () => taken;
}

ownSession("shared files wait for a tap: card, then they are sent and nothing stays", async ({ page }) => {
  const taken = await takeFiles(page);
  expect(await share(page, "Zürich morning.gpx", "afternoon.gpx")).toBe("opaqueredirect");
  await page.goto("/app/import?shared=1");
  await expect(card(page).getByRole("listitem")).toHaveText(["Zürich morning.gpx", "afternoon.gpx"]);
  const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
  expect(violations.map(({ id }) => id)).toEqual([]);
  await page.reload();
  await expect(card(page)).toBeVisible();
  expect(taken()).toBe(0);
  await card(page).getByRole("button", { name: "Import", exact: true }).click();
  await expect.poll(taken).toBe(2);
  await expect.poll(() => waitingFiles(page)).toEqual([]);
  await expect(card(page)).toHaveCount(0);
});

ownSession("shared while the session has ended: sign-in first, then the card", async ({ page, context }) => {
  await context.clearCookies();
  await share(page, "day.gpx");
  await page.goto("/accounts/login/?next=%2Fapp%2Fimport%3Fshared%3D1");
  expect(await waitingFiles(page)).toEqual(["day.gpx"]);
  await signInOn(page);
  await expect(page).toHaveURL(/\/app\/import\?shared=1$/);
  await expect(card(page).getByRole("listitem")).toHaveText(["day.gpx"]);
});

ownSession("shared without a signal: kept, and a file that couldn't be sent is offered again", async ({ page, context }) => {
  await context.setOffline(true);
  expect(await share(page, "day.gpx")).toBe("opaqueredirect");
  await context.setOffline(false);
  await page.goto("/app/import?shared=1");
  await expect(card(page)).toBeVisible();
  await context.setOffline(true);
  await card(page).getByRole("button", { name: "Import", exact: true }).click();
  await expect(page.locator('[data-row="problem"]')).toContainText("Not sent.");
  expect(await waitingFiles(page)).toEqual(["day.gpx"]);
  await context.setOffline(false);
  await page.reload();
  await expect(card(page).getByRole("listitem")).toHaveText(["day.gpx"]);
  await card(page).getByRole("button", { name: "Don't import" }).click();
  await expect.poll(() => waitingFiles(page)).toEqual([]);
});

ownSession("shared files of another user are deleted unseen, and all go with a sign-out", async ({ page }) => {
  await share(page, "theirs.gpx");
  await page.evaluate(async () => {
    const cache = await caches.open("slopelog-share");
    const [request] = await cache.keys();
    const answer = (await cache.match(request!))!;
    const headers = new Headers(answer.headers);
    headers.set("X-Owner", "0");
    await cache.put(request!, new Response(await answer.blob(), { headers }));
  });
  await page.goto("/app/more");
  await expect(page.locator("main h1")).toBeVisible();
  await expect.poll(() => waitingFiles(page)).toEqual([]);

  await share(page, "mine.gpx");
  await page.getByRole("link", { name: "Sign out" }).click();
  await page.locator('form[action="/accounts/logout/"] button').click();
  await expect(page).toHaveURL(/:8001\/$/);
  expect(await page.evaluate(() => caches.has("slopelog-share"))).toBe(false);
});

test.describe("the screen of a day comes late", () => {
  // Without the worker, as on a first visit: it has the screen's file at once
  test.use({ serviceWorkers: "block" });

  test("a tap shows Loading until it is there; then Back, the address and a reload", async ({ page }) => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    await page.route(/\/assets\/DayPage-[\w-]+\.js$/, async (route) => {
      await held;
      await route.continue();
    });
    await page.goto("/app/");
    const day = page.getByRole("link", { name: DAY });
    const answered = page.waitForResponse((response) => /\/api\/v1\/days\/\d+$/.test(response.url()));
    await day.click();
    await expect(page.getByText("Loading…")).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
    // Not one after the other
    await answered;
    release();
    await expect(page.locator("main h1")).toBeFocused();
    const address = page.url();
    const headline = await page.locator("main h1").innerText();

    await page.goBack();
    await expect(day).toBeVisible();
    await page.goto(address);
    await expect(page.locator("main h1")).toHaveText(headline);
    await page.reload();
    await expect(page.locator("main h1")).toHaveText(headline);
  });
});

test.describe("on Android", () => {
  test.use({ userAgent: "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 Chrome/142.0.0.0 Mobile Safari/537.36" });

  test("a page laid out 980 px wide ends at the phone's width", async ({ page, isMobile }) => {
    test.skip(!isMobile, "a desktop takes no viewport tag");
    await page.route("**/app/", async (route) => {
      const response = await route.fetch();
      await route.fulfill({ response, body: (await response.text()).replace("width=device-width", "width=980") });
    });
    // A device that holds this user's data already, as after Strava: on a new one that is cleared first
    await page.goto("/app/more");
    await expect.poll(() => page.evaluate(() => localStorage.getItem("slopelog-owner"))).not.toBeNull();
    await page.goto("/app/");
    await expect.poll(() => page.evaluate(() => [document.documentElement.clientWidth, screen.width])).toEqual([360, 360]);
    // More reads it as it opens, and it is noted a few frames after the width
    await expect.poll(() => page.evaluate(() => localStorage.getItem("slopelog-width"))).toContain('"tag"');
    await page.getByRole("link", { name: "More", exact: true }).click();
    await expect(page.getByText("Page width corrected: by the tag")).toBeAttached();
  });
});
