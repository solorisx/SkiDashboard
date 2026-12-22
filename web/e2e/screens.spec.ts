import { expect, test } from "../scripts/e2e-fixture";

// `ready`: text that only this screen shows
// `day`: the row of the list to tap, by its date, as the ids differ between databases
// `mock`: an answer of the API that the seeded account doesn't have
type Screen = {
  name: string;
  path: string;
  ready: string;
  day?: string;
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
  { name: "day-new", path: "/app/", day: "10 Jan 2026", ready: "3 new pistes, 1 new lift" },
  { name: "day-nothing-new", path: "/app/", day: "11 Jan 2026", ready: "Nothing new this time" },
  { name: "day-two-areas", path: "/app/", day: "7 Mar 2026", ready: "Fictive Peak · Fictive Far" },
  { name: "day-uncovered", path: "/app/", day: "14 Mar 2026", ready: "Outside the covered ski areas" },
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
    for (const { name, path, ready, day, mock } of SCREENS) {
      if (!ready) throw new Error(`${name}: ready must not be empty`);
      test(name, async ({ page, checkScreen }) => {
        if (mock) await page.route(mock.url, (route) => route.fulfill({ status: mock.status ?? 200, json: mock.json }));
        await page.goto(path);
        if (day) await page.getByRole("link", { name: day }).click();
        await expect(page.getByRole("main")).toContainText(ready);
        await checkScreen(name);
      });
    }
  });
}
