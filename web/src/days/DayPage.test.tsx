import { focusManager, onlineManager, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { type Day, POLL_MS } from "../api/days";
import { meQuery } from "../api/me";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { DayPage } from "./DayPage";

// The map has its own tests
const map = vi.hoisted(() => ({ fails: false }));
vi.mock("./DayMap", async () => {
  const { useEffect } = await import("react");
  return {
    DayMap: ({ onFail }: { onFail: (failed: boolean) => void }) => {
      useEffect(() => onFail(map.fails), [onFail]);
      return map.fails ? null : <div data-testid="map" />;
    },
  };
});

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
  listed: true,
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
  area_lifts: { ridden: 3, total: 5, new: 0 },
  runs: [{ started_at: "2026-01-10T08:05:00Z", lifts: [lift("Sunny Chair")], pistes: [piste("Old Run")] }],
  badges: [],
  season_pass: null,
  season_pass_id: null,
  corrected: false,
  from_polar: false,
  strava_url: null,
  uncovered_start: null,
  device: null,
  ...change,
});

function show(body: unknown, status = 200, path = "/days/7", staff?: boolean) {
  vi.stubGlobal("fetch", async () => Response.json(body, { status }));
  const client = createQueryClient();
  // As the app has asked for it
  if (staff !== undefined) {
    const flags = { beta_tester: false, staff };
    client.setQueryData(meQuery.queryKey, { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", read_again: false, polar: "off", polar_days: false, flags });
  }
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={createMemoryRouter([{ path: "/days/:id", element: <DayPage /> }], { initialEntries: [path] })} />
    </QueryClientProvider>,
  );
}

const heading = () => screen.findByRole("heading", { level: 1 });
const text = () => document.body.textContent ?? "";
const linkTo = (name: string) => screen.queryByRole("link", { name })?.getAttribute("href");
/** The cells of what was new, above the boxes: "name" and colour or lift type */
const newNames = () =>
  [...(document.querySelector("h1")?.parentElement?.querySelector(":scope > ul")?.children ?? [])].map((cell) => cell.textContent);

afterEach(() => {
  cleanup();
  focusManager.setFocused(undefined);
  map.fails = false;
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
  badges: [{ name: "First Gondola", rarity: "gold", description: "You rode a gondola!" }],
  area_lifts: { ridden: 4, total: 5, new: 2 },
  season_pass: "Fictive Pass",
  season_pass_id: 1,
  corrected: true,
});

test("the headline counts what was new, and the names stand below with colour or lift type", async () => {
  show(busy);
  expect((await heading()).textContent).toBe("3 new pistes, 2 new lifts");
  expect((await heading()).querySelector("mark")?.classList.contains("bg-new")).toBe(true);
  expect(newNames()).toEqual(["Panoramablue", "Panoramared", "12Piste 12black", t("day.unnamedLift") + "chairlift", "Ridge Gondolachairlift"]);
  expect(screen.getByText("4 of 5 lifts ridden, 2 new on this day")).toBeDefined();
  expect(screen.getByText("10 Jan 2026 · 09:00–15:30")).toBeDefined();
  expect(screen.getByText("Fictive Peak · Fictive Far")).toBeDefined();
});

/** The page in its order: what each part starts with */
test("comes in the order of the design", async () => {
  show(busy);
  await heading();
  const main = document.querySelector("main")!;
  const at = (node: Element | null) => [...main.querySelectorAll("*")].indexOf(node!);
  const order = [
    at(screen.getByTestId("map")),
    at(main.querySelector("h1")),
    at(main.querySelector("h1 ~ ul")),
    at(main.querySelector("#area")),
    at(main.querySelector(`[aria-label="${t("stat.title")}"]`)),
    at(main.querySelector("#badges")),
    at(main.querySelector("#runs")),
  ];
  expect(order).toEqual(order.toSorted((a, b) => a - b));
  expect(order).not.toContain(-1);
});

test("a map that fails is said under the runs heading", async () => {
  map.fails = true;
  show(busy);
  await heading();
  const sentence = screen.getByText(t("map.failed"));
  expect(sentence.previousElementSibling?.id).toBe("runs");
  expect(screen.getAllByText(t("map.failed"))).toHaveLength(1);
});

test("a map that fails on a day without runs is said under the figures", async () => {
  map.fails = true;
  show(day({ lift_rides: 0, runs: [] }));
  await heading();
  expect(screen.getByText(t("map.failed")).previousElementSibling?.getAttribute("aria-label")).toBe(t("stat.title"));
});

test("a map that works has no sentence", async () => {
  show(day());
  await heading();
  expect(screen.queryByText(t("map.failed"))).toBeNull();
});

test("lists the runs in order with all markers, the badges and the pass", async () => {
  show(busy);
  await heading();
  const [first, second] = [...document.querySelectorAll("time")].map((time) => time.closest("li"));
  expect(first?.textContent).toBe(
    `09:05${t("day.unnamedLift")} ${t("day.new")}Panorama blue ${t("day.new")}Panorama red ${t("day.new")}`,
  );
  expect(second?.textContent).toBe(
    `10:40Ridge Gondola ${t("day.new")}12Piste 12 black ${t("day.new")}Valley green ${t("day.newSeason")}${t("day.unnamedPiste")} freeride `,
  );
  expect(screen.getByText("First Gondola").closest("li")?.textContent).toBe("First GondolaYou rode a gondola!Gold");
  expect(screen.getByText(t("day.pass", { name: "Fictive Pass" }))).toBeDefined();
  expect(screen.getByText(t("day.corrected"))).toBeDefined();
  expect(screen.getByText(t("day.osm"))).toBeDefined();
  expect(linkTo(t("day.correct"))).toBe("/days/7/fix");
});

const run = (lifts: Run["lifts"], pistes: Run["pistes"] = []) => ({ started_at: "2026-01-10T08:05:00Z", lifts, pistes });

test("nothing new: what was first this season, its names without yellow, and the boxes", async () => {
  const fresh = { is_new_season: true };
  const runs = [run([lift("Sunny Chair", fresh)], [piste("Old Run", fresh), piste("Valley", fresh)])];
  show(day({ runs, new_in_season: { lifts: 1, pistes: 2 } }));
  expect((await heading()).textContent).toBe("First this season: 2 pistes, 1 lift");
  expect((await heading()).querySelector("mark")).toBeNull();
  expect(newNames()).toEqual(["Old Run", "Valley", "Sunny Chairchairlift"]);
  expect(document.querySelector("h1 ~ ul")?.innerHTML).not.toContain("ring-new");
  expect(screen.getByText("3 of 5 lifts ridden")).toBeDefined();
  expect(linkTo("See the 2 you have left")).toBe("/areas/3");
});

test.each([
  ["runs and lifts", [run([lift("A")]), run([lift("B", { lift_id: 2 })]), run([lift("A")])], "3 runs, 2 lifts"],
  ["one of each", [run([lift("A")])], "1 run, 1 lift"],
  ["runs without lifts", [run([], [piste("P")]), run([], [piste("P")])], "2 runs"],
])("with nothing first the headline counts %s", async (_, runs, expected) => {
  show(day({ runs }));
  expect((await heading()).textContent).toBe(expected);
  expect(newNames()).toEqual([]);
  expect(linkTo("See the 2 you have left")).toBe("/areas/3");
});

test.each([
  [{ lifts: 0, pistes: 1 }, "First this season: 1 piste"],
  [{ lifts: 2, pistes: 0 }, "First this season: 2 lifts"],
])("%o was first this season", async (new_in_season, expected) => {
  show(day({ new_in_season }));
  expect((await heading()).textContent).toBe(expected);
});

test("colours follow the day's time zone, in the new names and in the runs", async () => {
  const runs = [run([], [piste("Green Run", { difficulty: "easy", is_new_ever: true })])];
  show(day({ time_zone: "America/Denver", new: { lifts: 0, pistes: 1 }, runs }));
  await heading();
  expect(newNames()).toEqual(["Green Rungreen"]);
  expect(document.querySelector("time")?.closest("li")?.textContent).toContain("Green Run green");
});

test("says neither that nothing is new nor that a ride is inferred", async () => {
  show(day({ runs: [run([lift("Sunny Chair", { recorded: false })])] }));
  await heading();
  expect(text()).not.toMatch(/nothing new|inferred|no gps/i);
});

/** [value, label] of each figure: the large one first */
const figures = () => {
  const region = screen.queryByRole("region", { name: t("stat.title") });
  const large = region?.querySelector("p");
  return [
    ...(large ? [[large.querySelector("strong")?.textContent, large.querySelector("span")?.textContent]] : []),
    ...[...(region?.querySelectorAll("dl > div") ?? [])].map((figure) => [
      figure.querySelector("dd")?.textContent,
      figure.querySelector("dt")?.textContent,
    ]),
  ];
};

test("shows the descent large and four figures beside it", async () => {
  show(day());
  await heading();
  expect(figures()).toEqual([
    ["4\u202f520", "metres down"],
    ["23.5 km", "Distance skied"],
    ["2.1 km", "Longest run"],
    ["2", "Lift rides"],
    ["4", "Day of the season"],
  ]);
});

// The last: what rounds to zero
test.each([null, 0, 0.4, 49])("leaves out figures that are %s", async (value) => {
  show(day({ descent: value, distance: value, longest_run: value, lift_rides: 0, area_lifts: null }));
  await heading();
  const rounded = value && value >= 0.5 ? [["49", "metres down"]] : [];
  expect(figures()).toEqual([...rounded, ["4", "Day of the season"]]);
});

test("50 metres are a tenth of a kilometre", async () => {
  show(day({ distance: 50, longest_run: 50 }));
  await heading();
  expect(figures().slice(1, 3)).toEqual([
    ["0.1 km", "Distance skied"],
    ["0.1 km", "Longest run"],
  ]);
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

test("the pass link has its own paragraph, apart from \"Fix this day\"", async () => {
  show(day({ season_pass: "Fictive Pass", season_pass_id: 1, corrected: false }));
  await heading();
  const pass = screen.getByRole("link", { name: t("day.pass", { name: "Fictive Pass" }) });
  expect(pass.parentElement?.tagName).toBe("P");
  expect(pass.parentElement?.textContent).toBe(t("day.pass", { name: "Fictive Pass" }));
  expect(linkTo(t("day.correct"))).toBe("/days/7/fix");
});

const missing = async (change: Partial<Day>, staff?: boolean) => {
  show(day(change), 200, "/days/7", staff);
  await heading();
  const found = linkTo(t("day.missing"));
  cleanup();
  return found;
};

test("why a piste is missing: only for staff, and only where there is something to check", async () => {
  expect(await missing({}, true)).toBe("/days/7/pistes");
  expect(await missing({}, false)).toBeUndefined();
  expect(await missing({})).toBeUndefined();
  expect(await missing({ processed: false }, true)).toBeUndefined();
  expect(await missing({ uncovered_start: { lat: 47.5, lon: 8 } }, true)).toBeUndefined();
});

test("a day without a pass has no empty paragraph in the footer", async () => {
  show(day({ season_pass: null, season_pass_id: null }));
  await heading();
  expect(document.querySelector("footer p:empty")).toBeNull();
});

test("a day without lifts or pistes says so", async () => {
  show(day({ lift_rides: 0, runs: [] }));
  expect((await heading()).textContent).toBe(t("day.noRides"));
  expect(screen.getByTestId("map")).toBeDefined();
  expect(screen.queryByRole("heading", { name: t("day.runs") })).toBeNull();
});

// The figures end in a line of their own: the foot's line shows only where something lies between the two
const footer = () => document.querySelector("footer")!.className;

test("a day without rides and an uncovered day show one line between the figures and the foot", async () => {
  for (const change of [{ lift_rides: 0, runs: [] }, { area: null, lift_rides: 0, runs: [], uncovered_start: { lat: 47, lon: 8 } }]) {
    show(day(change));
    await heading();
    expect(footer()).toContain("border-transparent");
    cleanup();
  }
});

test("with runs, badges or without figures the foot keeps its line", async () => {
  for (const change of [
    {},
    { lift_rides: 0, runs: [], badges: [{ name: "Fictive", description: "", rarity: "gold" as const }] },
    { processed: false, lift_rides: 0, runs: [] },
  ]) {
    show(day(change));
    await heading();
    expect(footer()).toContain("border-border");
    cleanup();
  }
});

test("a day being analysed again keeps its runs, without new names and boxes", async () => {
  show(day({ processed: false, new: { lifts: 1, pistes: 0 }, runs: [run([lift("A", { is_new_ever: true })])] }));
  expect((await heading()).textContent).toBe(t("day.processing"));
  expect(screen.getByRole("heading", { name: t("day.runs") })).toBeDefined();
  expect(newNames()).toEqual([]);
  expect(document.querySelector("#area")).toBeNull();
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

const newPistes = (count: number) =>
  day({
    new: { lifts: 0, pistes: count },
    runs: [run([], Array.from({ length: count }, (_, index) => piste(`Run ${index + 1}`, { is_new_ever: true })))],
  });

test.each([
  [6, ["Run 1", "Run 2", "Run 3", "Run 4", "Run 5", "Run 6"]],
  [7, ["Run 1", "Run 2", "Run 3", "Run 4", "Run 5", "and 2 more"]],
  [26, ["Run 1", "Run 2", "Run 3", "Run 4", "Run 5", "and 21 more"]],
])("%i new names fill at most six cells", async (count, cells) => {
  show(newPistes(count));
  await heading();
  expect(newNames()).toEqual(cells);
});

test.each(["bronze", "silver", "gold", "platinum", "legendary"] as const)("a %s badge is a medal with the rarity in words", async (rarity) => {
  show(day({ badges: [{ name: "Fictive Badge", rarity, description: "You did a thing!" }] }));
  await heading();
  const item = screen.getByText("Fictive Badge").closest("li")!;
  expect(item.textContent).toBe(`Fictive BadgeYou did a thing!${t(`rarity.${rarity}`)}`);
  expect(item.querySelector("svg circle")?.classList.contains(`fill-rarity-${rarity}`)).toBe(true);
  expect(item.querySelector("svg")?.getAttribute("aria-hidden")).toBe("true");
});

test.each([
  ["without a text", ""],
  // An answer stored before the change
  ["without the field", undefined],
])("a badge %s shows its name and rarity alone", async (_, description) => {
  show(day({ badges: [{ name: "Fictive Badge", rarity: "bronze", description: description as string }] }));
  await heading();
  const item = screen.getByText("Fictive Badge").closest("li")!;
  expect(item.textContent).toBe(`Fictive Badge${t("rarity.bronze")}`);
});

test("badges are the items of one list, in the order of the answer", async () => {
  const badges = (["platinum", "bronze"] as const).map((rarity) => ({ name: `Fictive ${rarity}`, rarity, description: "" }));
  show(day({ badges }));
  await heading();
  const items = screen.getByRole("region", { name: t("day.badges") }).querySelectorAll("li");
  expect([...items].map((item) => item.textContent)).toEqual(badges.map((b) => `${b.name}${t(`rarity.${b.rarity}`)}`));
});

test("under the badges of a day, the way to all of them; without a badge, none", async () => {
  show(day({ badges: [{ name: "Fictive Badge", rarity: "gold", description: "" }] }));
  await heading();
  const region = screen.getByRole("region", { name: t("day.badges") });
  expect(within(region).getByRole("link", { name: "All badges" }).getAttribute("href")).toBe("/areas/badges");
  cleanup();
  show(day({ badges: [] }));
  await heading();
  expect(screen.queryByRole("link", { name: "All badges" })).toBeNull();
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

const garmin = "Garmin fēnix 6X";
const uncovered = { area: null, lift_rides: 0, runs: [], uncovered_start: { lat: 46.02, lon: 7.75 } };
/** The line above the headline, without the areas */
const whenLine = async () => [...(await heading()).parentElement!.querySelector("p")!.childNodes].filter((node) => node.nodeName !== "SPAN").map((node) => node.textContent).join("");

test.each<[string, Partial<Day>]>([
  ["analysed", {}],
  ["being analysed", { processed: false, runs: [] }],
  ["outside covered areas", uncovered],
])("names the device after the times: %s", async (_, change) => {
  show(day({ ...change, device: garmin }));
  expect(await whenLine()).toBe(`10 Jan 2026 · 09:00–15:30 · ${garmin}`);
  expect((await heading()).textContent).not.toContain("Garmin");
});

test("without a device the line ends with the times", async () => {
  show(day());
  expect(await whenLine()).toBe("10 Jan 2026 · 09:00–15:30");
});

test.each([
  ["being analysed", day({ processed: false, runs: [] })],
  ["outside the covered areas", day({ uncovered_start: { lat: 47, lon: 8 }, runs: [] })],
])("a day %s has no link to fix it", async (_, body) => {
  show(body);
  await screen.findByRole("heading", { level: 1 });
  expect(screen.queryByText(t("day.correct"))).toBeNull();
});

test("a short piece beside another piste is not named", async () => {
  show(day({ runs: [run([], [piste("Long Run"), piste("Short Link", { listed: false })])] }));
  await heading();
  expect(screen.getByText("Long Run")).toBeTruthy();
  expect(screen.queryByText("Short Link")).toBeNull();
});

test("an answer of an older server hides no piste", async () => {
  const old: Partial<Run["pistes"][number]> = piste("Long Run");
  delete old.listed;
  show(day({ runs: [run([], [old as Run["pistes"][number]])] }));
  await heading();
  expect(screen.getByText("Long Run")).toBeTruthy();
});

const ofTrip = (name: string | null, days: number) => ({ id: 5, name, areas: [{ id: 3, name: "Fictive Peak" }], days });

test.each([
  ["a trip with a name of its own", ofTrip("Ten years", 6), "Part of a trip: Ten years"],
  ["a trip of two days", ofTrip(null, 2), "Part of a trip: Fictive Peak"],
  ["a single day with a name", ofTrip("First turns", 1), "Part of a trip: First turns"],
])("the foot leads to %s", async (_, trip, name) => {
  show(day({ trip }));
  await heading();
  expect(linkTo(name)).toBe("/trips/5");
});

test.each([
  ["a single day without a name", ofTrip(null, 1)],
  ["a day without a trip", null],
  ["a stored answer from before trips", undefined],
])("no link for %s", async (_, trip) => {
  show(trip === undefined ? day() : day({ trip }));
  await heading();
  expect(document.querySelector('a[href^="/trips"]')).toBeNull();
});

/** The first thing in the page that the Tab key reaches. */
const firstControl = () => document.querySelector("main a[href], main button, main input, main select");

test.each([
  ["a day", day(), 200],
  ["a day outside the covered areas", day({ area: null, uncovered_start: { lat: 47, lon: 8 } }), 200],
  ["a day that doesn't exist", {}, 404],
  ["a failed request", {}, 400],
])("the link to the days is the first control on %s", async (_, body, status) => {
  show(body, status);
  await heading();
  expect(firstControl()).toBe(screen.getByRole("link", { name: t("days.title") }));
  expect(firstControl()!.getAttribute("href")).toBe("/");
  expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1 }));
});

/** The controls of the page in their order, the figures among them; a filled one is marked with "*" */
const controls = () =>
  [...document.querySelectorAll(`main a, main button, main [aria-label="${t("stat.title")}"]`)].map((node) =>
    node.tagName === "SECTION" ? "figures" : `${node.textContent}${node.classList.contains("bg-btn-primary-bg") ? "*" : ""}`,
  );
const UP = t("days.title");
const PICTURE = "Save as picture";
const DELETE = "Delete this day";
const SEE = "See the 2 you have left";

test.each([
  ["being analysed", day({ processed: false, runs: [], lift_rides: 0, descent: null }), [UP, DELETE]],
  ["without rides", day({ runs: [], lift_rides: 0 }), [UP, PICTURE, "figures", t("day.correct"), DELETE]],
  [
    "outside covered areas",
    day({ area: null, area_lifts: null, runs: [], lift_rides: 0, uncovered_start: { lat: 47.5, lon: -8.12 } }),
    [UP, t("day.request"), t("day.coverage"), PICTURE, "figures", DELETE],
  ],
  ["with rides", day(), [UP, SEE, `${PICTURE}*`, "figures", t("day.correct"), DELETE]],
  [
    "of a trip and a pass",
    day({
      trip: ofTrip("Ten years", 6),
      season_pass: "Fictive Pass",
      season_pass_id: 1,
      strava_url: "https://www.strava.com/activities/1",
    }),
    [
      UP,
      SEE,
      `${PICTURE}*`,
      "figures",
      "Part of a trip: Ten years",
      t("day.pass", { name: "Fictive Pass" }),
      t("day.correct"),
      t("day.strava"),
      DELETE,
    ],
  ],
])("a day %s has its actions in order, all there at once", async (_, shown, expected) => {
  show(shown);
  await heading();
  // Read without waiting: nothing comes later
  expect(controls()).toEqual(expected);
});

test("the picture is outlined without rides, and deleting is red", async () => {
  show(day({ runs: [], lift_rides: 0 }));
  await heading();
  expect(screen.getByRole("link", { name: PICTURE }).classList.contains("border")).toBe(true);
  expect(screen.getByRole("button", { name: DELETE }).classList.contains("text-danger-text")).toBe(true);
  expect(screen.getByRole("link", { name: t("day.correct") }).classList.contains("border")).toBe(true);
});
