import type { Page } from "@playwright/test";

import { expect, test } from "../scripts/e2e-fixture";

// `ready`: text that only this screen shows
// `map`: the screen has a map; the picture waits until it is drawn
// `day`: the row of the list to tap, by its date, as the ids differ between databases
// `mock`: an answer of the API that the seeded account doesn't have
type Screen = {
  name: string;
  path: string;
  ready: string;
  day?: string;
  map?: boolean;
  mock?: { url: string; status?: number; json: unknown };
};

const analysing = {
  id: 1,
  date: "2026-03-20",
  season: "2025-2026",
  area: null,
  processed: false,
  lift_rides: 0,
  new: { lifts: 0, pistes: 0 },
  time_zone: "Europe/Zurich",
  started_at: "2026-03-20T08:00:00Z",
  ended_at: "2026-03-20T11:00:00Z",
  other_areas: [],
  new_in_season: { lifts: 0, pistes: 0 },
  descent: null,
  distance: null,
  longest_run: null,
  season_day: 1,
  area_lifts: null,
  runs: [],
  badges: [],
  season_pass: null,
  corrected: false,
  strava_url: null,
  uncovered_start: null,
};

const LONG = "Panoramaabfahrt Unterer Gletscherweg zur Mittelstation";
const TYPES = [
  "gondola",
  "cable_car",
  "mixed_lift",
  "chair_lift",
  "t-bar",
  "j-bar",
  "platter",
  "drag_lift",
  "rope_tow",
  "magic_carpet",
  "funicular",
];
const GRADES = ["novice", "easy", "intermediate", "advanced", "expert", "extreme", "freeride", null];
const lifts = TYPES.map((type, i) => ({
  lift_id: i + 1,
  name: `${LONG} ${type}`,
  type,
  recorded: true,
  is_new_ever: true,
  is_new_season: true,
}));
// 17 new names: 11 lifts and 6 pistes, one of each grade but two
const pistes = GRADES.map((difficulty, i) => ({
  piste_ids: [i + 1],
  name: i === 1 ? null : `${LONG} ${i + 1}`,
  ref: ["7", "10A", "1234", "A-12", null][i % 5],
  difficulty,
  is_new_ever: i < 6,
  is_new_season: true,
}));

/** A day with everything: long names, every grade, lift type and rarity; an area with `total` lifts */
const busy = (total: number, fresh = 11) => ({
  ...analysing,
  area: { id: 1, name: "Fictive Peak and the Far Side Glacier Arena" },
  other_areas: [{ id: 2, name: "Fictive Far" }],
  processed: true,
  lift_rides: 24,
  new: { lifts: fresh, pistes: fresh && 6 },
  new_in_season: { lifts: 11, pistes: 8 },
  descent: 12_480,
  distance: 86_400,
  longest_run: 7350,
  season_day: 23,
  area_lifts: { ridden: Math.ceil(total * 0.7), total, new: Math.min(fresh, Math.ceil(total * 0.7)) },
  runs: [
    { started_at: "2026-03-20T08:05:00Z", lifts: lifts.map((lift) => ({ ...lift, is_new_ever: fresh > 0 })), pistes: [] },
    { started_at: "2026-03-20T09:05:00Z", lifts: [], pistes: pistes.map((p) => ({ ...p, is_new_ever: fresh > 0 && p.is_new_ever })) },
  ],
  badges: ["bronze", "silver", "gold", "platinum", "legendary"].map((rarity) => ({ name: `Fictive ${rarity} badge`, rarity })),
  season_pass: "Fictive Pass",
});

const mockDay = async (page: Page, json: unknown) => {
  await page.route("**/api/v1/days/1", (route) => route.fulfill({ json }));
  await page.route("**/api/v1/days/1/map", (route) => route.fulfill({ json: { track: [], lifts: [], pistes: [], attribution: "" } }));
};

// One line covers a state the seed has
const SCREENS: Screen[] = [
  { name: "days", path: "/app/", ready: "Season 2024/2025" },
  { name: "day-new", path: "/app/", map: true, day: "10 Jan 2026", ready: "3 new pistes, 1 new lift" },
  { name: "day-nothing-new", path: "/app/", map: true, day: "11 Jan 2026", ready: "First this season: 2 pistes" },
  { name: "day-two-areas", path: "/app/", map: true, day: "7 Mar 2026", ready: "Fictive Peak · Fictive Far" },
  { name: "day-uncovered", path: "/app/", map: true, day: "14 Mar 2026", ready: "Outside the covered ski areas" },
  { name: "more", path: "/app/more", ready: "In the current app" },
  { name: "day-not-found", path: "/app/days/999999", ready: "This ski day doesn't exist." },
  { name: "not-found", path: "/app/nope", ready: "This page doesn't exist." },
  {
    name: "days-empty",
    path: "/app/",
    ready: "No ski days yet.",
    mock: { url: "**/api/v1/days?*", json: { items: [], count: 0 } },
  },
  // 400 is not retried, so the message shows at once
  { name: "days-error", path: "/app/", ready: "Something went wrong.", mock: { url: "**/api/v1/days?*", status: 400, json: {} } },
  {
    name: "day-analysing",
    path: "/app/days/1",
    ready: "This day is still being analysed",
    mock: { url: "**/api/v1/days/1", json: analysing },
  },
];

for (const theme of ["light", "dark"] as const) {
  test.describe(theme, () => {
    test.use({ theme });
    for (const { name, path, ready, day, map, mock } of SCREENS) {
      if (!ready) throw new Error(`${name}: ready must not be empty`);
      test(name, async ({ page, checkScreen }) => {
        if (mock) await page.route(mock.url, (route) => route.fulfill({ status: mock.status ?? 200, json: mock.json }));
        await page.goto(path);
        if (day) await page.getByRole("link", { name: day }).click();
        await expect(page.getByRole("main")).toContainText(ready);
        if (map) await expect(page.locator("[data-ready]")).toBeVisible();
        await checkScreen(name);
      });
    }
  });
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, a day with everything`, () => {
    test.use({ theme });
    for (const [name, total, fresh] of [
      ["day-16-lifts", 16, 11],
      ["day-134-lifts", 134, 11],
      ["day-201-lifts", 201, 11],
      ["day-season-firsts", 16, 0],
    ] as const) {
      test(name, async ({ page, checkScreen }) => {
        await mockDay(page, busy(total, fresh));
        await page.goto("/app/days/1");
        await expect(page.getByRole("main")).toContainText(`of ${total} lifts ridden`);
        await expect(page.getByText("There is no track to show")).toBeVisible();
        expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
        await checkScreen(name);
      });
    }
  });
}

const openDay = async (page: Page) => {
  await page.goto("/app/");
  await page.getByRole("link", { name: "10 Jan 2026" }).click();
};

for (const [part, pattern] of [
  ["script", "**/static/app/assets/drawMap-*.js"],
  ["worker", "**/static/app/assets/maplibre-gl-worker-*"],
  ["data", "**/api/v1/days/*/map"],
  ["WebGL2", undefined],
  ["running worker", "**/static/app/assets/maplibre-gl-worker-*"],
] as const) {
  test(`without the map's ${part} the page says so and lists the runs`, async ({ page }) => {
    // A worker that downloads but doesn't run, or a request that fails
    const broken = { contentType: "text/javascript", body: "throw new Error('broken')" };
    if (pattern) await page.route(pattern, (route) => (part === "running worker" ? route.fulfill(broken) : route.abort()));
    else await page.addInitScript(() => (HTMLCanvasElement.prototype.getContext = () => null));
    await openDay(page);
    await expect(page.getByText("The map can't be shown.")).toBeVisible({ timeout: 10_000 });
    await expect(page.getByRole("heading", { name: "Lifts and pistes" })).toBeVisible();
  });
}

test("the list loads nothing of the map, and the map zooms by button and keyboard", async ({ page }) => {
  const requested: string[] = [];
  page.on("request", (request) => requested.push(request.url()));
  await page.goto("/app/");
  await expect(page.getByRole("link", { name: "10 Jan 2026" })).toBeVisible();
  await page.waitForLoadState("networkidle");
  expect(requested.filter((url) => /drawMap|maplibre|\/map|tiles\.invalid/.test(url))).toEqual([]);

  await page.getByRole("link", { name: "10 Jan 2026" }).click();
  await expect(page.locator("[data-ready]")).toBeVisible();
  // The zoom level is in the address of the tiles
  const deepest = () => Math.max(...requested.flatMap((url) => /tiles\.invalid\/(\d+)\//.exec(url)?.[1] ?? []).map(Number));
  const first = deepest();
  await page.getByRole("button", { name: "Zoom in" }).click();
  await expect.poll(deepest).toBeGreaterThan(first);
  const second = deepest();
  await page.getByRole("region", { name: /^Map of this day/ }).press("+");
  await expect.poll(deepest).toBeGreaterThan(second);
});

test("one finger on the map scrolls the page", async ({ page, context }, info) => {
  test.skip(info.project.name !== "phone", "touch only");
  await openDay(page);
  const box = await page.locator("[data-ready]").boundingBox();
  if (!box) throw new Error("no map");
  const session = await context.newCDPSession(page);
  const touch = (type: "touchStart" | "touchMove" | "touchEnd", y?: number) =>
    session.send("Input.dispatchTouchEvent", { type, touchPoints: y === undefined ? [] : [{ x: box.x + 80, y }] });
  await touch("touchStart", box.y + 200);
  for (const moved of [40, 100, 160]) await touch("touchMove", box.y + 200 - moved);
  await touch("touchEnd");
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(50);
});

test("tiles that fail leave the lines and no sentence", async ({ page }) => {
  await page.route("http://tiles.invalid/**", (route) => route.abort());
  await openDay(page);
  await expect(page.locator("[data-ready]")).toBeVisible();
  await expect(page.getByText("The map can't be shown.")).toHaveCount(0);
});

const nav = (page: Page) => page.getByRole("navigation", { name: "Main" });
const box = async (page: Page, selector: string) => {
  const found = await page.locator(selector).first().boundingBox();
  if (!found) throw new Error(`no ${selector}`);
  return found;
};
const toEnd = (page: Page) => page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));

test.describe("navigation", () => {
  // The sizes are set here, so one project is enough
  // oxlint-disable-next-line no-empty-pattern -- Playwright wants the fixtures named this way
  test.beforeEach(({}, info) => test.skip(info.project.name !== "phone", "sets its own window size"));

  test("the tabs work by tap, keyboard and address, and Back returns", async ({ page }) => {
    await page.goto("/app/");
    const days = nav(page).getByRole("link", { name: "Days" });
    const more = nav(page).getByRole("link", { name: "More" });
    await expect(days).toHaveAttribute("aria-current", "page");
    await more.tap();
    await expect(page).toHaveURL(/\/app\/more$/);
    await expect(page.getByRole("heading", { level: 1, name: "More" })).toBeFocused();
    await expect(more).toHaveAttribute("aria-current", "page");
    await page.goBack();
    await expect(page).toHaveURL(/\/app\/?$/);
    // The screen takes the focus when it shows: a key pressed before that goes elsewhere
    await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
    await more.press("Enter");
    await expect(page).toHaveURL(/\/app\/more$/);
    await days.press("Enter");
    await expect(page).toHaveURL(/\/app\/?$/);
  });

  test("tapping the active tab goes to the top and focuses the heading", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 320 });
    await page.goto("/app/");
    await expect(page.getByRole("link", { name: "10 Jan 2026" })).toBeVisible();
    await toEnd(page);
    expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
    await nav(page).getByRole("link", { name: "Days" }).tap();
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0);
    await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
  });

  for (const [width, rail] of [
    [360, false],
    [991, false],
    [992, true],
    [1280, true],
  ] as const) {
    test(`at ${width} px: a ${rail ? "rail" : "bar"} that hides nothing`, async ({ page }) => {
      await page.setViewportSize({ width, height: 640 });
      await openDay(page);
      await expect(page.locator("[data-ready]")).toBeVisible();
      await toEnd(page);
      const bar = await box(page, "nav");
      const last = await box(page, "main footer > :last-child");
      if (rail) {
        expect(bar).toEqual({ x: 0, y: 0, width: 96, height: 640 });
        expect((await box(page, "main")).x).toBeGreaterThanOrEqual(96);
      } else {
        expect(bar).toEqual({ x: 0, y: 640 - 64, width, height: 64 });
        expect(last.y + last.height).toBeLessThanOrEqual(bar.y);
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    });
  }

  test("a control reached by Tab is never under the bar", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 640 });
    await openDay(page);
    await expect(page.locator("[data-ready]")).toBeVisible();
    const top = (await box(page, "nav")).y;
    let reached = 0;
    for (let i = 0; i < 40; i++) {
      await page.keyboard.press("Tab");
      // Bottom edge of the focused control; null in the bar itself
      const bottom = await page.evaluate(() => {
        const at = document.activeElement;
        return !at || at === document.body || at.closest("nav") ? null : at.getBoundingClientRect().bottom;
      });
      if (bottom === null) continue;
      reached++;
      expect(bottom).toBeLessThanOrEqual(top);
    }
    expect(reached).toBeGreaterThan(3);
  });

  test("on a small phone the headline, new names and boxes are above the bar", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 640 });
    const check = async (label: string) => {
      const top = (await box(page, "nav")).y;
      for (const part of ["main h1", "main h1 ~ ul", "[data-box]"]) {
        const found = await page.locator(part).last().boundingBox();
        expect(found!.y + found!.height, `${label}: ${part}`).toBeLessThanOrEqual(top);
      }
    };
    for (const date of ["10 Jan 2026", "11 Jan 2026", "7 Mar 2026"]) {
      await page.goto("/app/");
      await page.getByRole("link", { name: date }).click();
      await expect(page.locator("[data-ready]")).toBeVisible();
      await check(date);
    }
    // 17 long names; 134 lifts take the most rows
    for (const total of [16, 134]) {
      await mockDay(page, busy(total));
      await page.goto("/app/days/1");
      await expect(page.locator("[data-box]").first()).toBeVisible();
      await check(`${total} lifts`);
    }
  });

  test("on a wide screen the rail's room is there before and after the user is known", async ({ page }) => {
    await page.setViewportSize({ width: 992, height: 640 });
    let answer: (value?: unknown) => void;
    const held = new Promise((resolve) => (answer = resolve));
    await page.route("**/api/v1/me", async (route) => {
      await held;
      await route.fallback();
    });
    await page.goto("/app/nope");
    const before = (await box(page, "output")).x;
    answer!();
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    expect((await box(page, "main")).x).toBeGreaterThanOrEqual(96);
    expect(before).toBeGreaterThanOrEqual(96);
  });

  test("targets are at least 44 px", async ({ page }) => {
    await page.goto("/app/more");
    await expect(page.getByRole("heading", { level: 1, name: "More" })).toBeVisible();
    for (const link of await page.getByRole("link").all()) {
      const size = await link.boundingBox();
      expect(size?.height).toBeGreaterThanOrEqual(44);
      expect(size?.width).toBeGreaterThanOrEqual(44);
    }
  });

  test("every link in More answers 200", async ({ page }) => {
    await page.goto("/app/more");
    const links = page.getByRole("main").getByRole("link");
    await expect(links).toHaveCount(7);
    for (const href of await links.evaluateAll((all) => all.map((link) => link.getAttribute("href")!))) {
      const response = await page.request.get(href);
      expect(response.status(), href).toBe(200);
      // Not sent to sign in instead
      expect(new URL(response.url()).pathname, href).not.toBe("/accounts/login/");
    }
  });
});
