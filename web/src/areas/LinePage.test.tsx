import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { Ridden } from "../api/areas";
import type { DayRow } from "../api/days";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { areaMap, ridden } from "./fixtures";
import { LinePage } from "./LinePage";

const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} };
const error = (status: number, code = "x") => Response.json({ error: { code, message: "", fields: [] } }, { status });

const MAP = areaMap(
  [
    [1, "Chair 10", "chair_lift"],
    [2, null, "gondola"],
    [3, "Carpet", "magic_carpet"],
    [4, "Other", "t-bar"],
  ],
  [
    [11, 11, "Blue Run", "easy"],
    [12, 11, "Blue Run", "easy"],
    [13, 13, null, "intermediate", { ref: "4" }],
    [14, 14, "Red Run", "intermediate", { ref: "A-12" }],
    [18, 18, "Link", null, { counted: false }],
  ],
);
const ALL: Ridden = {
  days: 0,
  lifts: [
    { id: 1, first_ridden: "2025-01-10", rides: 23 },
    { id: 2, first_ridden: "2025-02-01", rides: 1 },
    // A lift with the number of a piste: ids of the two are not the same thing
    { id: 11, first_ridden: "2024-01-01", rides: 7 },
  ],
  pistes: [{ id: 11, share: 100, started: "2025-02-03", first_ridden: "2025-02-03" }],
  excluded_lift_types: ["magic_carpet"],
};

const day = (id: number, date = "2026-01-10"): DayRow => ({
  id,
  date,
  season: "2025-2026",
  area: { id: 3, name: "Fictive Peak" },
  processed: true,
  lift_rides: 4,
  descent: 100,
  new: { lifts: 0, pistes: 0 },
  device: "Suunto",
});
const listOf = (count: number, from = 1) => Array.from({ length: count }, (_, i) => day(from + i, `2026-01-${String(28 - (i % 28)).padStart(2, "0")}`));

/** A response that arrives when the test says so. */
function held() {
  let release!: (response: Response) => void;
  const promise = new Promise<Response>((resolve) => (release = resolve));
  return { promise, release };
}

type Answer = Response | Promise<Response>;
type Answers = {
  map?: () => Answer;
  all?: () => Answer;
  season?: () => Answer;
  days?: (query: URLSearchParams) => Answer;
};

const total = (items: DayRow[], count = items.length) => () => Response.json({ items, count });

const replies = (body: Ridden) => () => Response.json(body);

function show(path: string, answers: Answers = {}) {
  const { map = () => Response.json(MAP), all = () => Response.json(ALL), season = () => Response.json(ridden()), days = total(listOf(14)) } =
    answers;
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname, searchParams } = new URL(request.url);
    if (pathname === "/api/v1/me") return Response.json(me);
    if (pathname === "/api/v1/days") {
      asked.push(`days?${searchParams}`);
      return days(searchParams);
    }
    if (pathname.endsWith("/map")) return map();
    return searchParams.has("season") ? season() : all();
  });
  const router = createMemoryRouter(
    [
      { path: "/areas/:id/lifts/:line", element: <LinePage kind="lift" /> },
      { path: "/areas/:id/pistes/:line", element: <LinePage kind="piste" /> },
      { path: "/areas/:id", element: <p>{t("area.title")}</p> },
    ],
    { initialEntries: [path] },
  );
  const client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { asked, router };
}

const osmLinks = () =>
  screen
    .queryAllByRole("link")
    .map((a) => a.getAttribute("href")!)
    .filter((href) => href.startsWith("https://www.openstreetmap.org/"));
const figures = () => document.querySelector("[data-figures]")?.textContent;
const sentence = async () => {
  await vi.waitFor(() => expect(figures()).toBeDefined());
  return figures();
};
const title = async (name: string) => screen.findByRole("heading", { level: 1, name });
const dayLinks = () => screen.queryAllByRole("link").filter((a) => a.getAttribute("href")?.startsWith("/days/"));
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 20)));

afterEach(cleanup);

test("a ridden lift: sign, name, type, area, first day, rides and days, and the days", async () => {
  const { asked } = show("/areas/3/lifts/1");
  await title("Chair 10");
  expect(await sentence()).toBe("First ridden 10 Jan 2025 · 23 rides on 14 days");
  expect(screen.getByText("chairlift")).toBeDefined();
  // One link to the area, the one a level up
  expect(screen.getByRole("link", { name: "Fictive Peak" }).getAttribute("href")).toBe("/areas/3");
  expect(document.querySelector("main a")).toBe(screen.getByRole("link", { name: "Fictive Peak" }));
  expect(dayLinks()).toHaveLength(14);
  // The days keep their device
  expect(screen.getAllByText("Suunto")).toHaveLength(14);
  expect(document.querySelector("[data-box]")?.getAttribute("data-box")).toBe("ridden");
  expect(document.querySelector("[data-box]")?.classList.contains("bg-ridden")).toBe(true);
  expect(document.title).toBe("Chair 10 – Slopelog");
  expect(screen.getByText(t("day.osm"))).toBeDefined();
  expect(asked).toEqual(["days?page=1&page_size=50&lift_id=1"]);
});

test("a day of another area keeps that area's name in its row, the page's own lead with the date", async () => {
  const away = { ...day(2, "2026-01-09"), area: { id: 9, name: "Far Side" } };
  show("/areas/3/lifts/1", { days: total([day(1), away]) });
  await vi.waitFor(() => expect(dayLinks()).toHaveLength(2));
  expect(dayLinks().map((link) => link.textContent!.includes("Far Side"))).toEqual([false, true]);
  expect(dayLinks()[0]!.textContent).not.toContain("Fictive Peak");
});

test("one ride on one day, and an unnamed lift", async () => {
  show("/areas/3/lifts/2", { days: total(listOf(1)) });
  await title("Unnamed lift");
  expect(await sentence()).toBe("First ridden 1 Feb 2025 · 1 ride on 1 day");
});

test("a piste has no sum of rides, and the id of any of its ways leads to it", async () => {
  for (const way of [11, 12]) {
    const { asked } = show(`/areas/3/pistes/${way}`);
    await title("Blue Run");
    expect(await sentence()).toBe("First ridden 3 Feb 2025 · on 14 days");
    expect(screen.getByText("blue piste")).toBeDefined();
    expect(asked).toEqual(["days?page=1&page_size=50&piste_id=11"]);
    cleanup();
  }
});

test("a piste with only a number is named by it, a long number stands beside the grade", async () => {
  show("/areas/3/pistes/13", { days: total([]) });
  await title("Piste 4");
  expect(screen.getByText("red piste")).toBeDefined();
  cleanup();
  show("/areas/3/pistes/14", { days: total([]) });
  await title("Red Run");
  expect(screen.getByText("red piste · Piste A-12")).toBeDefined();
});

test("a piste up to half ridden says how much, with its days and a box filled that far", async () => {
  show("/areas/3/pistes/12", { all: replies(ridden({}, { 11: { share: 30, started: "2025-02-03" } })), days: total(listOf(2)) });
  expect(await sentence()).toBe("30 % ridden · on 2 days");
  expect(dayLinks()).toHaveLength(2);
  const box = document.querySelector<HTMLElement>("[data-box]")!;
  expect(box.getAttribute("data-box")).toBe("part");
  expect(box.querySelector("span")!.classList.contains("bg-ridden")).toBe(true);
  expect((box.firstElementChild as HTMLElement).style.height).toBe("30%");
});

test("a piste ridden after its first part names both days, the day it passed half first", async () => {
  show("/areas/3/pistes/11", { all: replies(ridden({}, { 11: { share: 100, started: "2026-01-03", first: "2026-02-07" } })), days: total(listOf(2)) });
  expect(await sentence()).toBe("First ridden 7 Feb 2026 · on 2 days · first part on 3 Jan 2026");
  expect(document.querySelector("[data-box]")?.getAttribute("data-box")).toBe("ridden");
});

test("not ridden: it says so, offers what is left and lists nothing", async () => {
  show("/areas/3/lifts/4", { days: total([]) });
  await title("Other");
  expect(await sentence()).toBe("Not ridden yet");
  expect(dayLinks()).toHaveLength(0);
  expect(document.querySelector("h2")).toBeNull();
  expect(document.querySelector("[data-box]")?.getAttribute("data-box")).toBe("left");
  expect(screen.getByRole("link", { name: "See what's left in Fictive Peak" }).getAttribute("href")).toBe("/areas/3");
});

test("a lift of a type that is left out has its page; the first day is that of the oldest row", async () => {
  show("/areas/3/lifts/3", { days: total([day(2, "2026-01-12"), day(1, "2025-12-30")]) });
  await title("Carpet");
  expect(await sentence()).toBe("First ridden 30 Dec 2025 · on 2 days");
  cleanup();
  // With more days than the first page holds, the oldest is not known
  show("/areas/3/lifts/3", { days: total(listOf(50), 60) });
  expect(await sentence()).toBe("Ridden on 60 days");
});

test("older days load on request, and the number of days is that of the whole list", async () => {
  const { asked } = show("/areas/3/lifts/1", {
    days: (query) => Response.json({ items: query.get("page") === "1" ? listOf(50) : listOf(10, 51), count: 60 }),
  });
  expect(await sentence()).toBe("First ridden 10 Jan 2025 · 23 rides on 60 days");
  fireEvent.click(screen.getByRole("button", { name: t("days.more") }));
  await vi.waitFor(() => expect(dayLinks()).toHaveLength(60));
  expect(asked.at(-1)).toBe("days?page=2&page_size=50&lift_id=1");
});

test("under a plan limit the figures are this season's, and the page says so", async () => {
  show("/areas/3/lifts/1", {
    all: () => error(403, "plan_limit"),
    season: () => Response.json({ lifts: [{ id: 1, first_ridden: "2026-01-05", rides: 2 }], pistes: [], excluded_lift_types: [] }),
    days: total(listOf(1)),
  });
  expect(await sentence()).toBe("First this season 5 Jan 2026 · 2 rides on 1 day");
  expect(screen.getByText(t("area.planLimit"))).toBeDefined();
  cleanup();
  show("/areas/3/lifts/4", { all: () => error(403, "plan_limit"), days: total([]) });
  expect(await sentence()).toBe("Not ridden this season");
});

test("an id that isn't in the area, a connection, and an area that isn't covered", async () => {
  for (const [path, text] of [
    ["/areas/3/lifts/99", "This lift isn't part of Fictive Peak."],
    ["/areas/3/pistes/1", "This piste isn't part of Fictive Peak."],
    ["/areas/3/pistes/18", "This piste isn't part of Fictive Peak."],
  ] as const) {
    const { asked } = show(path);
    await title(text);
    await settle();
    expect(asked).toEqual([]);
    expect(screen.getByRole("link", { name: t("area.see") }).getAttribute("href")).toBe("/areas/3");
    cleanup();
  }
  show("/areas/3/lifts/1", { map: () => error(404) });
  await title(t("area.title"));
  cleanup();
  show("/areas/3/lifts/x");
  await title(t("app.notFound"));
});

test("while loading nothing of figures or days shows", async () => {
  const map = held();
  const days = held();
  show("/areas/3/lifts/1", { map: () => map.promise, days: () => days.promise });
  await settle();
  expect(screen.getByRole("status").textContent).toBe(t("app.loading"));
  expect(document.querySelector("h1")).toBeNull();
  map.release(Response.json(MAP));
  await title("Chair 10");
  await settle();
  expect(figures()).toBeUndefined();
  expect(screen.getByRole("status").textContent).toBe(t("app.loading"));
  // Nothing below that the days would push down
  expect(screen.queryByText(t("day.osm"))).toBeNull();
  days.release(Response.json({ items: listOf(3), count: 3 }));
  expect(await sentence()).toBe("First ridden 10 Jan 2025 · 23 rides on 3 days");
});

test("figures of one line never show on the page of another", async () => {
  const later = held();
  const { router } = show("/areas/3/lifts/1", { days: (query) => (query.get("lift_id") === "1" ? total(listOf(14))() : later.promise) });
  expect(await sentence()).toContain("23 rides on 14 days");
  await act(() => router.navigate("/areas/3/lifts/2"));
  await title("Unnamed lift");
  expect(figures()).toBeUndefined();
  expect(dayLinks()).toHaveLength(0);
});

test("a failed area, ridden set or list each offers a retry", async () => {
  for (const part of ["map", "all", "days"] as const) {
    let failed = false;
    // 400 is not retried on its own
    const once = (answer: () => Response) => () => (failed ? answer() : ((failed = true), error(400)));
    const good = { map: () => Response.json(MAP), all: () => Response.json(ALL), days: total(listOf(2)) };
    show("/areas/3/lifts/1", { days: good.days, [part]: once(good[part]) });
    fireEvent.click(await screen.findByRole("button", { name: t("app.retry") }));
    expect(await sentence()).toBe("First ridden 10 Jan 2025 · 23 rides on 2 days");
    cleanup();
  }
});

test("a lift links to its way and to a note at its middle", async () => {
  show("/areas/3/lifts/1");
  await sentence();
  expect(await screen.findByText(t("osm.wrong"))).toBeDefined();
  expect(osmLinks()).toEqual(["https://www.openstreetmap.org/way/1001", "https://www.openstreetmap.org/note/new#map=17/47.00500/8.00000"]);
});

test("a piste of several ways links to the longest and says so, and never to a way of another line", async () => {
  const map = structuredClone(MAP);
  map.pistes.features[1]!.geometry.coordinates = [
    [8, 47],
    [8, 47.2],
  ];
  show("/areas/3/pistes/11", { map: () => Response.json(map) });
  await screen.findByText(t("osm.wrong"));
  expect(osmLinks()[0]).toBe("https://www.openstreetmap.org/way/1012");
  expect(osmLinks()[1]).toBe("https://www.openstreetmap.org/note/new#map=17/47.10000/8.00000");
  expect(screen.getByText("Shows the longest of its 2 parts.")).toBeDefined();
});

test("a map from before the way ids has the note only", async () => {
  const map = structuredClone(MAP);
  for (const { properties } of map.lifts.features) delete (properties as { osm_way?: unknown }).osm_way;
  show("/areas/3/lifts/1", { map: () => Response.json(map) });
  await screen.findByText(t("osm.wrong"));
  expect(osmLinks()).toEqual(["https://www.openstreetmap.org/note/new#map=17/47.00500/8.00000"]);
});

test("the block shows without rides and when the rides fail, not while they load", async () => {
  const days = held();
  show("/areas/3/lifts/4", { days: () => days.promise });
  await title("Other");
  await settle();
  expect(osmLinks()).toEqual([]);
  days.release(Response.json({ items: [], count: 0 }));
  await screen.findByText(t("osm.wrong"));
  expect(osmLinks()).toHaveLength(2);
  cleanup();
  show("/areas/3/lifts/1", { all: () => error(400) });
  await screen.findByText(t("osm.wrong"));
  expect(screen.getByRole("button", { name: t("app.retry") })).toBeDefined();
  expect(osmLinks()).toHaveLength(2);
});

const earlier = { days: 1, lifts: [{ id: 1, first_ridden: "2024-12-05", rides: 2 }], pistes: [], excluded_lift_types: [] };

test("opened from a season it has that season's rides and days, and leads back into it", async () => {
  const { asked } = show("/areas/3/lifts/1?season=2024-2025", { season: replies(earlier), days: total(listOf(1)) });
  expect(await sentence()).toBe("First in 2024/25 on 5 Dec 2024 · 2 rides on 1 day");
  expect(asked).toEqual(["days?page=1&page_size=50&lift_id=1&season=2024-2025"]);
  expect(screen.getByRole("link", { name: "Fictive Peak" }).getAttribute("href")).toBe("/areas/3?season=2024-2025");
  expect(screen.queryByText(t("area.planLimit"))).toBeNull();
});

test("opened from this season it asks for this season", async () => {
  const { asked } = show("/areas/3/lifts/4?season=this", { days: total([]) });
  expect(await sentence()).toBe("Not ridden this season");
  expect(asked).toEqual(["days?page=1&page_size=50&lift_id=4&season=2025-2026"]);
});

test("not ridden in a past season", async () => {
  show("/areas/3/lifts/4?season=2024-2025", { days: total([]) });
  expect(await sentence()).toBe("Not ridden in 2024/25");
});

test("under a plan limit the address's season is not asked for", async () => {
  const { asked } = show("/areas/3/lifts/4?season=2024-2025", { all: () => error(403, "plan_limit"), days: total([]) });
  await vi.waitFor(() => expect(figures()).toBe("Not ridden this season"));
  expect(asked.at(-1)).toBe("days?page=1&page_size=50&lift_id=4");
});

const half = replies(ridden({}, { 11: { share: 30, started: "2025-02-03" } }));

test.each([
  ["2024-2025", "30 % ridden in 2024/25 · on 2 days"],
  ["this", "30 % ridden this season · on 2 days"],
])("a piste up to half ridden in %s names the season", async (season, text) => {
  show(`/areas/3/pistes/11?season=${season}`, { season: half, days: total(listOf(2)) });
  expect(await sentence()).toBe(text);
});

test("days without a first day name the season too", async () => {
  show("/areas/3/lifts/3?season=2024-2025", { season: replies(ridden()), days: total(listOf(50), 60) });
  expect(await sentence()).toBe("Ridden in 2024/25 on 60 days");
});

test("a season's page leads to all time, in place of itself", async () => {
  const { router } = show("/areas/3/lifts/1?season=2024-2025", { season: replies(earlier), days: total(listOf(1)) });
  await sentence();
  fireEvent.click(screen.getByRole("link", { name: t("line.allTime") }));
  await vi.waitFor(() => expect(figures()).toBe("First ridden 10 Jan 2025 · 23 rides on 1 day"));
  expect(router.state.location.search).toBe("");
  expect(router.state.historyAction).toBe("REPLACE");
  expect(screen.queryByRole("link", { name: t("line.allTime") })).toBeNull();
});

test.each([
  ["/areas/3/lifts/1", {}],
  ["/areas/3/lifts/1?season=2024-2025", { all: () => error(403, "plan_limit") }],
])("no way to all time on %s where it is shown already or the plan has none", async (path, answers) => {
  show(path, answers);
  await sentence();
  expect(screen.queryByRole("link", { name: t("line.allTime") })).toBeNull();
});

test("a past season without a ride offers the area, not what is left", async () => {
  show("/areas/3/lifts/4?season=2024-2025", { days: total([]) });
  await sentence();
  expect(screen.getByRole("link", { name: t("area.see") }).getAttribute("href")).toBe("/areas/3?season=2024-2025");
});

test("the link up leads to the area in the season of the address, by name once the map is there", async () => {
  show("/areas/3/lifts/1?season=2024-2025");
  await title("Chair 10");
  expect(screen.getByRole("link", { name: "Fictive Peak" }).getAttribute("href")).toBe("/areas/3?season=2024-2025");
});

test("while loading, the link up is there without the area's name", async () => {
  show("/areas/3/lifts/1", { map: () => new Promise<Response>(() => {}) });
  await settle();
  expect(document.querySelector("main a")?.getAttribute("href")).toBe("/areas/3");
  expect(document.querySelector("main a")?.textContent).toBe(t("area.title"));
});

test("an area that is gone: up to the areas, not to the area", async () => {
  show("/areas/3/lifts/1", { map: () => error(404, "not_found") });
  expect((await screen.findByRole("link", { name: t("areas.title") })).getAttribute("href")).toBe("/areas");
});
