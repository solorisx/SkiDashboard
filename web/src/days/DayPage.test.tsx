import { focusManager, onlineManager, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { type Day, POLL_MS } from "../api/days";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { DayPage } from "./DayPage";

// The map has its own tests
vi.mock("./DayMap", () => ({ DayMap: () => <div data-testid="map" /> }));

type Run = Day["runs"][number];

const lift = (name: string | null, change: Partial<Run["lifts"][number]> = {}) => ({
  lift_id: 1,
  name,
  type: "chair_lift",
  recorded: true,
  is_new_ever: false,
  is_new_season: false,
  ...change,
});
const piste = (name: string | null, change: Partial<Run["pistes"][number]> = {}) => ({
  piste_ids: [1],
  name,
  ref: null,
  difficulty: null,
  is_new_ever: false,
  is_new_season: false,
  ...change,
});

const day = (change: Partial<Day> = {}): Day => ({
  id: 7,
  date: "2026-01-10",
  season: "2025-2026",
  area: { id: 3, name: "Fictive Peak" },
  processed: true,
  lift_rides: 2,
  new: { lifts: 0, pistes: 0 },
  time_zone: "Europe/Zurich",
  started_at: "2026-01-10T08:00:00Z",
  ended_at: "2026-01-10T14:30:00Z",
  other_areas: [],
  new_in_season: { lifts: 0, pistes: 0 },
  descent: 4520,
  distance: 23_460,
  longest_run: 2140,
  season_day: 4,
  area_lifts: { ridden: 3, total: 5 },
  runs: [{ started_at: "2026-01-10T08:05:00Z", lifts: [lift("Sunny Chair")], pistes: [piste("Old Run")] }],
  badges: [],
  season_pass: null,
  corrected: false,
  strava_url: null,
  uncovered_start: null,
  ...change,
});

function show(body: unknown, status = 200, path = "/days/7") {
  vi.stubGlobal("fetch", async () => Response.json(body, { status }));
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={createMemoryRouter([{ path: "/days/:id", element: <DayPage /> }], { initialEntries: [path] })} />
    </QueryClientProvider>,
  );
}

const heading = () => screen.findByRole("heading", { level: 1 });
const text = () => document.body.textContent ?? "";
const linkTo = (name: string) => screen.queryByRole("link", { name })?.getAttribute("href");

afterEach(() => {
  cleanup();
  focusManager.setFocused(undefined);
  onlineManager.setOnline(true);
  vi.useRealTimers();
});

const busy = day({
  new: { lifts: 2, pistes: 3 },
  other_areas: [{ id: 4, name: "Fictive Far" }],
  runs: [
    {
      started_at: "2026-01-10T08:05:00Z",
      lifts: [lift(null, { is_new_ever: true, recorded: false })],
      pistes: [
        piste("Panorama", { difficulty: "easy", is_new_ever: true, is_new_season: true }),
        piste("Panorama", { difficulty: "intermediate", is_new_ever: true, is_new_season: true }),
      ],
    },
    {
      started_at: "2026-01-10T09:40:00Z",
      lifts: [lift("Ridge Gondola", { is_new_ever: true })],
      pistes: [
        piste(null, { ref: "12", difficulty: "advanced", is_new_ever: true }),
        piste("Valley", { difficulty: "novice", is_new_season: true }),
        piste(null, { difficulty: "freeride" }),
      ],
    },
  ],
  badges: [{ name: "First Gondola", rarity: "gold" }],
  season_pass: "Fictive Pass",
  corrected: true,
});

test("the headline counts what was new and names one per count", async () => {
  show(busy);
  expect((await heading()).textContent).toBe("3 new pistes, 2 new lifts");
  expect(screen.getByText("Pistes: Panorama, Panorama, 12")).toBeDefined();
  expect(screen.getByText(`Lifts: ${t("day.unnamedLift")}, Ridge Gondola`)).toBeDefined();
  expect(screen.getByText("10 Jan 2026 · 09:00–15:30 · Fictive Peak · Fictive Far")).toBeDefined();
});

test("lists the runs in order with all markers, the badges and the pass", async () => {
  show(busy);
  await heading();
  const [first, second] = [...document.querySelectorAll("time")].map((time) => time.closest("li"));
  expect(first?.textContent).toBe(
    `09:05${t("day.unnamedLift")}${t("day.new")}Panoramablue${t("day.new")}Panoramared${t("day.new")}`,
  );
  expect(second?.textContent).toBe(
    `10:40Ridge Gondola${t("day.new")}12black${t("day.new")}Valleygreen${t("day.newSeason")}${t("day.unnamedPiste")}`,
  );
  expect(screen.getByText("First Gondola").textContent).toBe("First Gondola Gold");
  expect(screen.getByText(t("day.pass", { name: "Fictive Pass" }))).toBeDefined();
  expect(screen.getByText(t("day.corrected"))).toBeDefined();
  expect(screen.getByText(t("day.osm"))).toBeDefined();
  expect(linkTo(t("day.correct"))).toBe("/activities/7/");
});

const run = (lifts: Run["lifts"], pistes: Run["pistes"] = []) => ({ started_at: "2026-01-10T08:05:00Z", lifts, pistes });

test("nothing new: what was first this season, its names and what's left", async () => {
  const fresh = { is_new_season: true };
  const runs = [run([lift("Sunny Chair", fresh)], [piste("Old Run", fresh), piste("Valley", fresh)])];
  show(day({ runs, new_in_season: { lifts: 1, pistes: 2 } }));
  expect((await heading()).textContent).toBe("First this season: 2 pistes, 1 lift");
  expect(screen.getByText("Pistes: Old Run, Valley")).toBeDefined();
  expect(screen.getByText("Lifts: Sunny Chair")).toBeDefined();
  expect(linkTo(t("day.whatsLeft", { area: "Fictive Peak" }))).toBe("/activities/skiarea/3/");
});

test.each([
  ["runs and lifts", [run([lift("A")]), run([lift("B", { lift_id: 2 })]), run([lift("A")])], "3 runs, 2 lifts"],
  ["one of each", [run([lift("A")])], "1 run, 1 lift"],
  ["runs without lifts", [run([], [piste("P")]), run([], [piste("P")])], "2 runs"],
])("with nothing first the headline counts %s", async (_, runs, expected) => {
  show(day({ runs }));
  expect((await heading()).textContent).toBe(expected);
  expect(screen.queryByText(/^(Pistes|Lifts):/)).toBeNull();
  expect(linkTo(t("day.whatsLeft", { area: "Fictive Peak" }))).toBe("/activities/skiarea/3/");
});

test.each([
  [{ lifts: 0, pistes: 1 }, "First this season: 1 piste"],
  [{ lifts: 2, pistes: 0 }, "First this season: 2 lifts"],
])("%o was first this season", async (new_in_season, expected) => {
  show(day({ new_in_season }));
  expect((await heading()).textContent).toBe(expected);
});

test("says neither that nothing is new nor that a ride is inferred", async () => {
  show(day({ runs: [run([lift("Sunny Chair", { recorded: false })])] }));
  await heading();
  expect(text()).not.toMatch(/nothing new|inferred|no gps/i);
});

/** [value, label] of each figure */
const figures = () =>
  [...(screen.queryByRole("region", { name: t("stat.title") })?.querySelectorAll("dl > div") ?? [])].map((figure) => [
    figure.querySelector("dd")?.textContent,
    figure.querySelector("dt")?.textContent,
  ]);

test("shows six figures", async () => {
  show(day());
  await heading();
  expect(figures()).toEqual([
    ["4\u202f520 m", "Descent"],
    ["23.5 km", "Distance skied"],
    ["2.1 km", "Longest run"],
    ["2", "Lift rides"],
    ["Day 4", "of the season"],
    ["3 of 5", "Area lifts so far"],
  ]);
});

test.each([null, 0])("leaves out figures that are %s", async (value) => {
  show(day({ descent: value, distance: value, longest_run: value, lift_rides: 0, area_lifts: null }));
  await heading();
  expect(figures()).toEqual([["Day 4", "of the season"]]);
});

test("an uncovered day offers a mail with the date and the rounded start point only", async () => {
  show(day({ area: null, lift_rides: 0, runs: [], uncovered_start: { lat: 47.5, lon: -8.12 } }));
  expect((await heading()).textContent).toBe(t("day.uncovered"));
  const mail = new URL(linkTo(t("day.request")) ?? "");
  expect(mail.pathname).toBe("contact@slopelog.com");
  expect([...mail.searchParams.keys()]).toEqual(["subject", "body"]);
  expect(mail.searchParams.get("body")).toBe("Date: 2026-01-10\nStart point: 47.50, -8.12");
  expect(linkTo(t("day.coverage"))).toBe("/coverage/");
});

test("a day without lifts or pistes says so", async () => {
  show(day({ lift_rides: 0, runs: [] }));
  expect((await heading()).textContent).toBe(t("day.noRides"));
  expect(screen.getByTestId("map")).toBeDefined();
  expect(screen.queryByRole("heading", { name: t("day.runs") })).toBeNull();
});

test("a day still being analysed says so", async () => {
  show(day({ processed: false, lift_rides: 0, runs: [], descent: null }));
  expect((await heading()).textContent).toBe(t("day.processing"));
  expect(screen.queryByTestId("map")).toBeNull();
  expect(figures()).toEqual([]);
});

test.each([
  [404, "not_found", "day.notFound"],
  [403, "plan_limit", "day.planLimit"],
] as const)("a %i answer has its own text and no retry", async (status, code, id) => {
  show({ error: { code, message: "No", fields: [] } }, status);
  expect((await screen.findByRole("alert")).textContent).toBe(t(id));
  expect((await heading()).textContent).toBe(t(id));
  expect(linkTo(t("day.back"))).toBe("/");
});

test("other errors offer a retry", async () => {
  show({}, 400);
  expect(await screen.findByRole("button", { name: t("app.retry") })).toBeDefined();
});

test("an id that is no number is not found", async () => {
  show(day(), 200, "/days/abc");
  expect(await screen.findByText(t("app.notFound"))).toBeDefined();
});

test("links to Strava only with a Strava address", async () => {
  show(day({ strava_url: "https://www.strava.com/activities/1" }));
  await heading();
  expect(linkTo(t("day.strava"))).toBe("https://www.strava.com/activities/1");
});

test("has no Strava link otherwise, and no speed, heart rate or calories", async () => {
  show({ ...day(), max_speed: 80, average_heartrate: 150, calories: 900 });
  await heading();
  expect(screen.queryByRole("link", { name: t("day.strava") })).toBeNull();
  expect(text()).not.toMatch(/km\/h|bpm|kcal|speed|heart|calorie/i);
});

test("shows the first few of many names", async () => {
  const pistes = Array.from({ length: 26 }, (_, index) => piste(`Run ${index + 1}`, { is_new_ever: true }));
  show(day({ new: { lifts: 0, pistes: 26 }, runs: [{ started_at: "2026-01-10T08:05:00Z", lifts: [], pistes }] }));
  expect(await screen.findByText("Pistes: Run 1, Run 2, Run 3, Run 4, Run 5 and 21 more")).toBeDefined();
  expect(screen.queryByText(/^Lifts:/)).toBeNull();
});

test.each([
  [6, "Pistes: Run 1, Run 2, Run 3, Run 4, Run 5, Run 6"],
  [7, "Pistes: Run 1, Run 2, Run 3, Run 4, Run 5 and 2 more"],
])("%i names around the limit", async (count, expected) => {
  const pistes = Array.from({ length: count }, (_, index) => piste(`Run ${index + 1}`, { is_new_ever: true }));
  show(day({ new: { lifts: 0, pistes: count }, runs: [{ started_at: "2026-01-10T08:05:00Z", lifts: [], pistes }] }));
  expect(await screen.findByText(expected)).toBeDefined();
});

test.each([
  ["novice", "bg-diff-easy", false],
  ["easy", "bg-diff-intermediate", false],
  ["intermediate", "bg-diff-advanced", false],
  ["advanced", "bg-diff-expert", true],
  ["expert", "bg-diff-expert", true],
  ["freeride", "bg-border-strong", false],
  [null, "bg-border-strong", false],
])("a %s piste has a %s dot", async (difficulty, colour, onSign) => {
  show(day({ runs: [{ started_at: "2026-01-10T08:05:00Z", lifts: [], pistes: [piste("Run", { difficulty })] }] }));
  await heading();
  const sign = screen.getByText("Run").closest("li")?.querySelector("[aria-hidden]");
  expect(sign?.firstElementChild?.classList.contains(colour)).toBe(true);
  expect(sign?.classList.contains("dark:bg-text-primary")).toBe(onSign);
});

test("the heading takes the focus and the document is named after the day", async () => {
  show(day({ other_areas: [{ id: 4, name: "Fictive Far" }] }));
  const found = await heading();
  await vi.waitFor(() => expect(document.activeElement).toBe(found));
  expect(document.title).toBe("10 Jan 2026 · Fictive Peak · Fictive Far – Slopelog");
});

test("offline, a day that can't be loaded offers a retry", async () => {
  onlineManager.setOnline(false);
  vi.stubGlobal("fetch", async () => Promise.reject(new TypeError("Failed to fetch")));
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={createMemoryRouter([{ path: "/days/:id", element: <DayPage /> }], { initialEntries: ["/days/7"] })} />
    </QueryClientProvider>,
  );
  // Two retries with back-off come first
  expect(await screen.findByRole("button", { name: t("app.retry") }, { timeout: 8000 })).toBeDefined();
  expect(linkTo(t("day.back"))).toBe("/");
}, 10_000);

/** Answers each request with the next day; the last one stays. */
function serve(...days: Day[]) {
  const fetch = vi.fn<() => Promise<Response>>(async () => Response.json(days.length > 1 ? days.shift() : days[0]));
  vi.stubGlobal("fetch", fetch);
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={createMemoryRouter([{ path: "/days/:id", element: <DayPage /> }], { initialEntries: ["/days/7"] })} />
    </QueryClientProvider>,
  );
  return fetch;
}

const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

test("asks again while a visible day is being analysed, and stops when it is done", async () => {
  vi.useFakeTimers();
  focusManager.setFocused(true);
  const fetch = serve(day({ processed: false, runs: [] }), day({ processed: false, runs: [] }), day());
  await wait(100);
  focusManager.setFocused(false);
  await wait(3 * POLL_MS);
  expect(fetch).toHaveBeenCalledTimes(1);
  focusManager.setFocused(true);
  await wait(3 * POLL_MS);
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("1 run, 1 lift");
  const calls = fetch.mock.calls.length;
  await wait(3 * POLL_MS);
  expect(fetch).toHaveBeenCalledTimes(calls);
});

test("loads the day again when the window gets the focus back", async () => {
  const fetch = serve(day(), day({ corrected: true }));
  await heading();
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
  expect(await screen.findByText(t("day.corrected"))).toBeDefined();
  expect(fetch).toHaveBeenCalledTimes(2);
});
