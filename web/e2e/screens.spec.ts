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
  noLines?: boolean;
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
  runs: [],
  badges: [],
  season_pass: null,
  corrected: false,
  strava_url: null,
  uncovered_start: null,
};

// One line covers a state the seed has
const SCREENS: Screen[] = [
  { name: "days", path: "/app/", ready: "Season 2024/2025" },
  { name: "day-new", path: "/app/", map: true, day: "10 Jan 2026", ready: "3 new pistes, 1 new lift" },
  { name: "day-nothing-new", path: "/app/", map: true, day: "11 Jan 2026", ready: "Nothing new this time" },
  { name: "day-two-areas", path: "/app/", map: true, day: "7 Mar 2026", ready: "Fictive Peak · Fictive Far" },
  { name: "day-uncovered", path: "/app/", map: true, day: "14 Mar 2026", ready: "Outside the covered ski areas" },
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
    // Which day has this id differs between databases
    noLines: true,
  },
];

for (const theme of ["light", "dark"] as const) {
  test.describe(theme, () => {
    test.use({ theme });
    for (const { name, path, ready, day, map, mock, noLines } of SCREENS) {
      if (!ready) throw new Error(`${name}: ready must not be empty`);
      test(name, async ({ page, checkScreen }) => {
        if (mock) await page.route(mock.url, (route) => route.fulfill({ status: mock.status ?? 200, json: mock.json }));
        if (noLines) await page.route("**/api/v1/days/*/map", (route) => route.fulfill({ json: { track: [], lifts: [], pistes: [] } }));
        await page.goto(path);
        if (day) await page.getByRole("link", { name: day }).click();
        await expect(page.getByRole("main")).toContainText(ready);
        if (map) await expect(page.locator("[data-ready]")).toBeVisible();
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
