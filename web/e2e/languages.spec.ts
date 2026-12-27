// Every screen of the client in German and French, on a small phone, and the change of language itself. The other files
// run in English. No sentence is compared here: src/messages/messages.test.ts checks the texts.
//
// The demo account is German or French while the tests here run, so nothing may run beside them: one worker, as
// `npm run e2e` and CI have it. With `playwright test` alone, pass `--workers=1`.
//
// Screens without a test of their own:
// - e-mail address, password, data download, account deletion, sign-in: pages of the server, not of the client
// - the offline page, "Loading…" and the error states: one line of text in a layout that the screens here have
// - the empty and error states of the screens, the offline line, the question before signing out without a signal, the
//   install hint and the new-version prompt: a few lines of text inside a screen; screens.spec.ts and pwa.spec.ts check
//   their layout in English
import type { APIRequestContext, Page, PlaywrightWorkerArgs, Request } from "@playwright/test";

import { STATE } from "../scripts/e2e-fixture";
import { dayLines, eachReason } from "../src/check/fixtures";
import { imports, importRow, strava } from "../src/import/fixtures";
import { app as de } from "../src/messages/de/app";
import { app as en } from "../src/messages/en/app";
import { app as fr } from "../src/messages/fr/app";
import { comparison, nextComparison } from "../src/passes/fixtures";
import { expect, test } from "./helpers";

test.skip(({ isMobile }) => !isMobile, "a phone's screens only");

/** The account's language, as the settings page saves it: the server picks the build of the next page by it. */
async function setLanguage(api: APIRequestContext, baseURL: string, language: string) {
  const { cookies } = await api.storageState();
  const headers = { "X-CSRFToken": cookies.find((cookie) => cookie.name === "csrftoken")!.value, Referer: `${baseURL}/` };
  // Playwright's error would print the request headers, the session cookie among them
  const response = await api.patch("/api/v1/settings", { data: { language }, headers }).catch(() => {
    throw new Error("could not save the language");
  });
  expect(response.status()).toBe(200);
}

const read = async (page: Page, path: string) => (await page.request.get(`/api/v1/${path}`)).json();

/** The ids of the seeded account differ between databases; asked once a worker. */
let asked: ReturnType<typeof askIds> | undefined;
const seeded = (page: Page) => (asked ??= askIds(page));

async function askIds(page: Page) {
  const days: { id: number; date: string }[] = (await read(page, "days?limit=50")).items;
  const areas: { id: number; name: string }[] = await read(page, "areas");
  const area = areas.find(({ name }) => name === "Fictive Peak")!.id;
  const map = await read(page, `areas/${area}/map`);
  const passes: { id: number }[] = await read(page, "passes");
  const trips: { id: number }[] = await read(page, "trips");
  const day = (date: string) => days.find((found) => found.date === date)!.id;
  return {
    area,
    day: day("2026-01-10"),
    fix: day("2026-03-07"),
    lift: map.lifts.features.find(({ properties }: { properties: { name: string } }) => properties.name === "Alpha Gondola").id,
    piste: map.pistes.features.find(({ properties }: { properties: { name: string } }) => properties.name === "Bravo Red").properties.piste,
    pass: passes[0]!.id,
    trip: trips[0]!.id,
  };
}

type Ids = Awaited<ReturnType<typeof askIds>>;
// `shows`: there only once the screen has its answers
// `mock`: answers that the seeded account doesn't have
// `open`: what to tap first
// `staff`: the account is one of staff
// `polar`: `/me` offers Polar
// `words`: short labels whose words must stay whole, at both widths; with `large` also at twice the text size
type Screen = { name: string; path: (ids: Ids) => string; shows: string; mock?: Record<string, unknown>; open?: (page: Page) => Promise<void>; words?: string; large?: boolean; staff?: boolean; polar?: boolean };

const answered = "main :is(section, ul, ol, table, form, [role=status]) >> visible=true";

const SCREENS: Screen[] = [
  { name: "days", path: () => "/app/", shows: 'main a[href^="/app/days/"]' },
  { name: "welcome", path: () => "/app/", shows: "main h1", mock: { "days?*": { items: [], count: 0 } } },
  { name: "day", path: (ids) => `/app/days/${ids.day}`, shows: "main [data-ready]", words: "main section dl dt" },
  { name: "fix", path: (ids) => `/app/days/${ids.fix}/fix`, shows: "[data-run]" },
  {
    name: "add-lap",
    path: (ids) => `/app/days/${ids.fix}/fix`,
    shows: "main form",
    open: async (page) => page.locator("#fix-add-lap").click(),
  },
  { name: "piste-check", path: (ids) => `/app/days/${ids.day}/pistes`, shows: "main [data-ready]", staff: true, mock: { "days/*/piste-check": eachReason(), "days/*/map": dayLines() } },
  { name: "season", path: () => "/app/season", shows: answered },
  { name: "season-all", path: () => "/app/season?season=all", shows: "main table" },
  { name: "areas", path: () => "/app/areas", shows: "main [data-totals]", words: "main [data-totals] h2", large: true },
  { name: "area", path: (ids) => `/app/areas/${ids.area}`, shows: "main [data-ready]" },
  { name: "area-days", path: (ids) => `/app/areas/${ids.area}/days`, shows: 'main a[href^="/app/days/"]' },
  { name: "lift", path: (ids) => `/app/areas/${ids.area}/lifts/${ids.lift}`, shows: "main [data-figures]" },
  { name: "piste", path: (ids) => `/app/areas/${ids.area}/pistes/${ids.piste}`, shows: "main [data-figures]" },
  { name: "badges", path: () => "/app/areas/badges", shows: "main li" },
  { name: "most-ridden", path: () => "/app/areas/most-ridden", shows: "main li" },
  { name: "next", path: () => "/app/next", shows: "[data-lines] li" },
  { name: "passes", path: () => "/app/passes", shows: "main [data-card]" },
  { name: "pass", path: (ids) => `/app/passes/${ids.pass}`, shows: answered },
  { name: "pass-new", path: () => "/app/passes/new", shows: "main form" },
  { name: "pass-edit", path: (ids) => `/app/passes/${ids.pass}/edit`, shows: "main form" },
  { name: "without", path: () => "/app/passes/without", shows: answered },
  { name: "compare", path: () => "/app/passes/compare", shows: answered, mock: { "pass-comparison*": comparison() } },
  { name: "next-season", path: () => "/app/passes/next", shows: answered, mock: { "pass-comparison/next*": nextComparison() } },
  {
    name: "import",
    path: () => "/app/import",
    shows: "main li",
    mock: {
      imports: imports([
        importRow({ id: 1, name: "slow.fit" }),
        importRow({ id: 2, name: "walk.gpx", state: "failed", reason: "no_track" }),
        importRow({ id: 3, name: "whole-week.gpx", state: "failed", reason: "too_large" }),
      ]),
    },
  },
  { name: "more", path: () => "/app/more", shows: 'main a[href="/app/settings"]' },
  { name: "trips", path: () => "/app/trips", shows: 'main a[href^="/app/trips/"]' },
  { name: "trip", path: (ids) => `/app/trips/${ids.trip}`, shows: 'main a[href^="/app/days/"]' },
  { name: "settings", path: () => "/app/settings", shows: "main form" },
  {
    name: "deleted-days",
    path: () => "/app/settings/deleted-days",
    shows: "main li",
    mock: {
      "deleted-days": {
        connected: true,
        total: 14,
        items: [
          { id: 1, provider: "strava", start: "2026-01-10T08:30:00Z", strava_url: "https://www.strava.com/activities/1", deleted_on: "2026-01-14T12:00:00Z" },
          { id: 2, provider: "file", start: "2025-12-28T08:30:00Z", strava_url: null, deleted_on: "2026-01-02T12:00:00Z" },
          { id: 3, provider: "strava", start: null, strava_url: "https://www.strava.com/activities/3", deleted_on: "2025-12-20T12:00:00Z" },
          { id: 4, provider: "polar", start: "2025-12-14T08:30:00Z", strava_url: null, deleted_on: "2025-12-19T12:00:00Z" },
        ],
      },
    },
  },
  {
    name: "strava",
    path: () => "/app/settings/strava",
    shows: "main button",
    mock: { strava: strava({ may_write: true, may_read_private: true, missing: ["read", "write"], has_password: false }) },
  },
  {
    name: "polar",
    path: () => "/app/settings/polar",
    shows: "main button",
    polar: true,
    mock: {
      polar: { connected: true, connected_on: "2026-03-01T10:00:00Z", last_looked_on: null, reconnect: true, history_running: false, history_from: null, days: 3, removing: false, first_import_days: 365 },
    },
  },
  { name: "feedback", path: () => "/app/feedback", shows: "main form" },
  { name: "not-found", path: () => "/app/nope", shows: "main h1" },
];

/** What is wrong with the words of the bar: each on one line, inside its own place, clear of the next. */
// `fair`: each word fits its share of the width. Not asked of the largest text: "Domaines" takes a little of the
// others' room there, which is fine as long as nothing is cut or touches
const barFaults = (page: Page, fair = true) =>
  page.evaluate((even) => {
    const faults: string[] = [];
    let end = -Infinity;
    const links = [...document.querySelectorAll("nav li a")].filter((link) => link.getClientRects().length);
    if (!links.length) return ["no bar"];
    for (const link of links) {
      const word = [...link.childNodes].find((node) => node.nodeType === Node.TEXT_NODE)!;
      const range = document.createRange();
      range.selectNodeContents(word);
      const lines = [...range.getClientRects()];
      const { left, right } = range.getBoundingClientRect();
      const place = link.getBoundingClientRect();
      // The places share the width evenly: a word that doesn't fit its own widens it
      const share = window.innerWidth / links.length;
      const say = (fault: string) => faults.push(`${word.textContent}: ${fault}`);
      if (lines.length !== 1) say("on several lines");
      if (left < Math.max(0, place.left) - 0.5 || right > Math.min(window.innerWidth, place.right) + 0.5) say("cut");
      if (even && place.width > share + 1) say("wider than its place");
      if (left < end + 2) say("touches the word before");
      end = right;
    }
    return faults;
  }, fair);

/** Controls and texts of the page that stick out of the window or of a box that cuts them off. */
const cut = (page: Page) =>
  page.evaluate(() => {
    const found: string[] = [];
    const check = (element: HTMLElement, boxes: DOMRect[], text: string) => {
      // For screen readers only, or drawn by the map
      if (element.closest(".sr-only, .maplibregl-map")) return;
      let [left, right] = [0, document.documentElement.clientWidth];
      for (let around: HTMLElement | null = element; around && around !== document.body; around = around.parentElement) {
        // As `sr-only` leaves it, also under another name of the class
        if (around.offsetWidth === 1 && around.offsetHeight === 1) return;
        const { overflowX, textOverflow } = getComputedStyle(around);
        // What scrolls or ends in "…" is meant to
        if (overflowX === "auto" || overflowX === "scroll" || textOverflow === "ellipsis") return;
        if (overflowX !== "visible" && around !== element) {
          const inside = around.getBoundingClientRect();
          [left, right] = [Math.max(left, inside.left), Math.min(right, inside.right)];
        }
      }
      // A space at the end of a line hangs over it
      if (boxes.some((box) => box.width > 1 && (box.left < left - 1 || box.right > right + 1))) found.push(text.slice(0, 60));
    };
    const main = document.querySelector("main")!;
    const walker = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      for (const word of node.textContent!.matchAll(/\S+/g)) {
        const range = document.createRange();
        range.setStart(node, word.index);
        range.setEnd(node, word.index + word[0].length);
        check(node.parentElement!, [...range.getClientRects()], node.textContent!);
      }
    }
    for (const control of main.querySelectorAll<HTMLElement>("a, button, select, input")) {
      if (control.getBoundingClientRect().width <= 1) continue;
      check(control, [control.getBoundingClientRect()], control.outerHTML);
      const spills = control.matches("a, button") && control.scrollWidth > control.clientWidth + 1;
      if (spills && getComputedStyle(control).textOverflow !== "ellipsis") found.push(`spills: ${control.textContent!.slice(0, 60)}`);
    }
    return found;
  });

/** The words in `selector` that are broken over two lines. */
const broken = (page: Page, selector: string) =>
  page.evaluate((within) => {
    const found: string[] = [];
    for (const element of document.querySelectorAll(within)) {
      const node = element.firstChild!;
      for (const word of node.textContent!.matchAll(/[^ -]+/g)) {
        const range = document.createRange();
        range.setStart(node, word.index);
        range.setEnd(node, word.index + word[0].length);
        const lines = new Set([...range.getClientRects()].filter((box) => box.width > 1).map((box) => Math.round(box.top)));
        if (lines.size > 1) found.push(word[0]);
      }
    }
    return found;
  }, selector);

/** Placeholders of a text that nothing was put into. */
const unfilled = (page: Page) =>
  page.evaluate(() => {
    const texts = [document.title, document.body.textContent!];
    for (const node of document.querySelectorAll("[aria-label], [title], [alt], [placeholder]")) {
      for (const name of ["aria-label", "title", "alt", "placeholder"]) texts.push(node.getAttribute(name) ?? "");
    }
    return texts.flatMap((text) => text.match(/\{\w+\}/g) ?? []);
  });

const pathOf = (request: Request) => new URL(request.url()).pathname;
const isRead = (request: Request) => request.method() === "GET" && pathOf(request).startsWith("/api/v1/");

/**
 * Follows what the page asks the API for. `settled`: nothing is open, and nothing has been asked or answered for a
 * moment, so that a question that hangs on an answer before it has been asked too.
 */
function apiReads(page: Page) {
  const open = new Set<Request>();
  const failed: string[] = [];
  let last = Date.now();
  const done = (request: Request, fault?: string) => {
    if (!open.delete(request)) return;
    last = Date.now();
    if (fault) failed.push(`${pathOf(request)}: ${fault}`);
  };
  page.on("request", (request) => {
    if (!isRead(request)) return;
    open.add(request);
    last = Date.now();
  });
  page.on("requestfailed", (request) => done(request, "no answer"));
  page.on("requestfinished", async (request) => {
    const status = (await request.response())?.status() ?? 0;
    done(request, status < 400 ? undefined : String(status));
  });
  const waiting = () => (Date.now() - last < 200 ? ["just now"] : [...open].map(pathOf));
  const settled = async () => {
    // Often: the default waits longer between two looks, in every test
    await expect.poll(waiting, { message: "still asking the API", intervals: [50] }).toEqual([]);
    expect(failed, "questions to the API that failed").toEqual([]);
  };
  return settled;
}

const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

const texts = { de, fr };

for (const language of ["de", "fr"] as const) {
  test.describe(language, () => {
    // Set back after the tests also when one failed: the account is the other files'
    test.beforeAll(async ({ playwright }, info) => {
      const baseURL = info.project.use.baseURL!;
      const api = await playwright.request.newContext({ baseURL, storageState: STATE });
      await setLanguage(api, baseURL, language);
      await api.dispose();
    });
    test.afterAll(async ({ playwright }, info) => {
      const baseURL = info.project.use.baseURL!;
      const api = await playwright.request.newContext({ baseURL, storageState: STATE });
      await setLanguage(api, baseURL, "en");
      await api.dispose();
    });

    for (const { name, path, shows, mock, open, words, large, staff, polar } of SCREENS) {
      test(`${language}: ${name}`, async ({ page, checkScreen }) => {
        const ids = await seeded(page);
        for (const [url, json] of Object.entries(mock ?? {})) await page.route(`**/api/v1/${url}`, (route) => route.fulfill({ json }));
        if (staff || polar) {
          const me = { ...(await read(page, "me")), flags: { beta_tester: false, staff: !!staff }, ...(polar && { polar: "connected" }) };
          await page.route("**/api/v1/me", (route) => route.fulfill({ json: me }));
        }
        const settled = apiReads(page);
        await page.goto(path(ids));
        await open?.(page);
        await expect(page.locator(shows).first()).toBeVisible();
        // The whole screen, not its first part: "networkidle" would add half a second to every test
        await settled();
        await expect(page.locator('[data-season="loading"]')).toHaveCount(0);
        await expect(page.getByText(texts[language]["app.loading"], { exact: true })).toHaveCount(0);
        await expect(page.locator("div[data-room]")).toHaveCount(0);
        await expect(page.locator("html")).toHaveAttribute("lang", language);
        expect(await unfilled(page)).toEqual([]);
        // Soft: the pictures are taken also when something is wrong
        expect.soft(await overflow(page)).toBeLessThanOrEqual(0);
        expect.soft(await cut(page)).toEqual([]);
        expect.soft(await barFaults(page)).toEqual([]);
        if (words) expect.soft(await broken(page, words)).toEqual([]);
        await checkScreen(`${language}-${name}`);

        // The smallest phone, then there with text of twice the size
        await page.setViewportSize({ width: 320, height: 640 });
        for (const size of ["100%", "200%"]) {
          await page.evaluate((to) => void (document.documentElement.style.fontSize = to), size);
          expect.soft(await overflow(page), size).toBeLessThanOrEqual(0);
          expect.soft(await cut(page), size).toEqual([]);
          expect.soft(await barFaults(page, size === "100%"), size).toEqual([]);
          if (words && (large || size === "100%")) expect.soft(await broken(page, words), size).toEqual([]);
          if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${language}-${name}-320-${size.slice(0, -1)}.png`, fullPage: true });
        }
      });
    }

    test(`${language}: the row of places is one line, with icons at 360 px and without at 320 px`, async ({ page }) => {
      for (const path of ["/app/", "/app/season", "/app/trips", "/app/areas", "/app/areas/badges", "/app/areas/most-ridden"]) {
        const row = page.locator("main nav a");
        for (const [width, size] of [[360, "100%"], [320, "100%"], [320, "200%"]] as const) {
          await page.setViewportSize({ width, height: 740 });
          await page.goto(path);
          await expect(page.locator("html")).toHaveAttribute("lang", language);
          await expect(row).toHaveCount(3);
          await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
          await page.evaluate((to) => void (document.documentElement.style.fontSize = to), size);
          const shape = await row.evaluateAll((links) => ({
            lines: new Set(links.map((link) => Math.round(link.getBoundingClientRect().top))).size,
            icons: links.filter((link) => link.querySelector("svg")!.getClientRects().length).length,
            cut: links.filter(
              (link) => link.getBoundingClientRect().right > document.documentElement.clientWidth || link.scrollWidth > link.clientWidth,
            ).length,
          }));
          const at = `${path} ${width} ${size}`;
          // With large text the row wraps before anything is cut
          if (size === "200%") expect(shape, at).toMatchObject({ icons: 0, cut: 0 });
          else expect(shape, at).toEqual({ lines: 1, icons: width === 360 ? 3 : 0, cut: 0 });
          expect(await overflow(page), at).toBeLessThanOrEqual(0);
          if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${language}-row-${path.split("/").at(-1)}-${width}-${size.slice(0, -1)}.png` });
        }
      }
    });

    test(`${language}: from 1100 to 1920 px no word of the two links in the totals is broken`, async ({ page }) => {
      await page.goto("/app/areas");
      await expect(page.locator("html")).toHaveAttribute("lang", language);
      await expect(page.locator("main [data-totals] a")).toHaveCount(2);
      for (const width of [992, 1099, 1100, 1280, 1440, 1920]) {
        await page.setViewportSize({ width, height: 800 });
        expect(await broken(page, "main [data-totals] a span:not(.sm\\:hidden)"), `${width}`).toEqual([]);
        expect(await overflow(page), `${width}`).toBeLessThanOrEqual(0);
      }
    });

    test(`${language}: the rail's nine places fit a low window, their words uncut`, async ({ page }) => {
      await page.setViewportSize({ width: 992, height: 600 });
      // The marked word is bold, so wider: both of those with places of their own
      for (const path of ["/app/areas/most-ridden", "/app/areas/badges"]) {
        await page.goto(path);
        await expect(page.locator("html")).toHaveAttribute("lang", language);
        const links = page.getByRole("navigation").getByRole("link");
        await expect(links).toHaveCount(9);
        for (const link of await links.all()) {
          await expect(link).toBeInViewport({ ratio: 1 });
          expect(await link.evaluate((at) => [at.scrollWidth - at.clientWidth, at.scrollHeight - at.clientHeight])).toEqual([0, 0]);
        }
        if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${language}-rail-${path.split("/").at(-1)}.png` });
      }
    });
  });
}

// Whatever happens between them, the account is English before and after the test of the change
const inEnglish = async (playwright: PlaywrightWorkerArgs["playwright"], baseURL: string) => {
  const api = await playwright.request.newContext({ baseURL, storageState: STATE });
  await setLanguage(api, baseURL, "en");
  await api.dispose();
};

/** The program files the client's worker holds. */
const stored = (page: Page) =>
  page.evaluate(async () => {
    const names = (await caches.keys()).filter((name) => name.startsWith("slopelog-app-"));
    const keys = await Promise.all(names.map(async (name) => (await caches.open(name)).keys()));
    return keys.flat().map((request) => new URL(request.url).pathname);
  });
const controlledBy = (page: Page, worker: string) =>
  page.waitForFunction((end) => navigator.serviceWorker.controller?.scriptURL.endsWith(end), worker);
const english = /^\/static\/app\/assets\/[^/]+$/;
const german = /^\/static\/app\/assets\/de\//;
const dayLinks = 'main a[href^="/app/days/"]';

/** Chooses in the settings and waits for the page that is loaded again. */
async function choose(page: Page, language: string) {
  await page.goto("/app/settings");
  await page.evaluate(() => Object.assign(window, { loadedBefore: true }));
  await page.locator('main select:has(option[value="de"])').selectOption(language);
  await page.locator("main form:has(select option[value=de]) button[type=submit]").click();
  await page.waitForFunction(() => !("loadedBefore" in window));
  await expect(page.locator("html")).toHaveAttribute("lang", language);
}

/**
 * Starts the app until the worker at `worker` has it. The browser may leave a new worker waiting, though it was told to
 * take over, for as long as the app stays open: it has it at the latest when the app is started again. `files`: those
 * the worker stores.
 */
async function startUntil(page: Page, worker: string, files: RegExp) {
  // With the page still open: once it is closed a waiting worker takes over unasked, and a prompt would be gone unseen
  await expect.poll(async () => (await stored(page)).some((path) => files.test(path))).toBe(true);
  // A moment for the page to ask the worker
  await page.waitForTimeout(1000);
  for (const text of [de["version.ready"], en["version.ready"]]) await expect(page.getByText(text)).toHaveCount(0);
  await expect(async () => {
    await page.goto("about:blank");
    // A moment with no page: the old worker is let go. Without it, start after start can find it still busy
    await page.waitForTimeout(1000);
    await page.goto("/app/");
    await page.waitForFunction((end) => navigator.serviceWorker.controller?.scriptURL.endsWith(end), worker, { timeout: 3000 });
  }).toPass({ timeout: 30_000 });
}

test.describe("the change of language", () => {
  test.use({ serviceWorkers: "allow" });

  test.beforeAll(async ({ playwright }, info) => inEnglish(playwright, info.project.use.baseURL!));
  test.afterAll(async ({ playwright }, info) => inEnglish(playwright, info.project.use.baseURL!));

  test("German with its own files, without a new-version prompt, also without a signal; then English again", async ({ page, context }) => {
    test.slow();
    await page.goto("/app/");
    await controlledBy(page, "/app/sw.js");
    await page.reload();
    await expect(page.locator(dayLinks).first()).toBeVisible();
    const before = await page.locator(dayLinks).count();
    expect((await stored(page)).some((path) => english.test(path))).toBe(true);

    await choose(page, "de");
    await startUntil(page, "/app/sw.js?lang=de", german);
    await expect(page.locator(dayLinks)).toHaveCount(before);
    // The German worker stores its files, and the English ones go once it has taken over
    await expect.poll(async () => (await stored(page)).some((path) => german.test(path))).toBe(true);
    await expect.poll(async () => (await stored(page)).filter((path) => english.test(path))).toEqual([]);
    for (const text of [de["version.ready"], en["version.ready"]]) await expect(page.getByText(text)).toHaveCount(0);

    await context.setOffline(true);
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("lang", "de");
    await expect(page.locator(dayLinks)).toHaveCount(before);
    await context.setOffline(false);

    await choose(page, "en");
    for (const text of [de["version.ready"], en["version.ready"]]) await expect(page.getByText(text)).toHaveCount(0);
    await startUntil(page, "/app/sw.js", english);
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
    await expect.poll(async () => (await stored(page)).filter((path) => german.test(path))).toEqual([]);
    for (const text of [de["version.ready"], en["version.ready"]]) await expect(page.getByText(text)).toHaveCount(0);
  });
});
