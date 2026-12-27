import { focusManager, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { createQueryClient } from "../app/queryClient";
import { t } from "../messages/season";
import { allSeasons, badges, mostRidden, noCost, noRecap, type Recap, recap, recapArea, seasonCost } from "./fixtures";
import { SeasonPage } from "./SeasonPage";

const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2026-2027", flags: {} };
const SEASONS = ["2026-2027", "2025-2026", "2024-2025"];

const completeness = (ridden: number, total: number) => ({ ridden, total });
const totals = { lifts: completeness(136, 400), pistes: completeness(281, 900), passes: [] };
const areaRows = [{ id: 1, name: "Fictive Peak", country: null, lifts: completeness(19, 22), pistes: completeness(48, 61), last_visit: null, on_pass: false }];

type Answer = (season: string) => Response | Promise<Response>;
let client = createQueryClient();

const either: Answer = (season) => Response.json(season ? { ...recap, season } : allSeasons);

/** What the two sections at the best days are answered with. */
type Highlights = { most?: () => Response | Promise<Response>; badges?: () => Response | Promise<Response> };
const planLimit = () => Response.json({ error: { code: "plan_limit", message: "", fields: [] } }, { status: 403 });

function show(address = "/season", answer: Answer = either, ridden: () => Response = () => Response.json(totals), cost = noCost, highlights: Highlights = {}) {
  const asked: string[] = [];
  const also: string[] = [];
  vi.stubGlobal("fetch", async (request: Request | string) => {
    // The picture, asked for by address (SeasonPicture.tsx)
    if (typeof request === "string") {
      asked.push(request);
      return new Response("png", { headers: { "Content-Type": "image/png" } });
    }
    const url = new URL(request.url);
    if (url.pathname === "/api/v1/me") return Response.json(me);
    if (url.pathname === "/api/v1/seasons") return Response.json({ seasons: SEASONS });
    if (url.pathname === "/api/v1/areas/totals") return ridden();
    if (url.pathname === "/api/v1/areas") return Response.json(areaRows);
    if (url.pathname === "/api/v1/areas/most-ridden" || url.pathname === "/api/v1/badges") {
      also.push(url.pathname + url.search);
      if (url.pathname === "/api/v1/badges") return highlights.badges?.() ?? Response.json(badges);
      return highlights.most?.() ?? Response.json(mostRidden);
    }
    // Cost.test.tsx
    if (url.pathname === "/api/v1/recap/cost") return Response.json(cost);
    asked.push(url.pathname + url.search);
    return answer(url.searchParams.get("season") ?? "");
  });
  client = createQueryClient();
  const router = createMemoryRouter([{ path: "/season", element: <SeasonPage /> }], { initialEntries: [address] });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { asked, also, router };
}

const answering = (change: Partial<Recap>): Answer => () => Response.json({ ...recap, ...change });
const heading = () => screen.getByRole("heading", { level: 1 }).textContent;
const select = () => screen.getByRole<HTMLSelectElement>("combobox", { name: t("season.period") });
const main = () => screen.getByRole("main").textContent;
const rows = () => [...document.querySelectorAll('section[aria-labelledby="recap-areas"] li')];
const records = () => [...document.querySelectorAll('section[aria-labelledby="recap-best"] li')];

afterEach(cleanup);

test("a past season: title, dates, what was new, days and areas, the figures last", async () => {
  const { asked } = show("/season?season=2025-2026");
  await screen.findByText("Fictive Peak");
  expect(asked).toEqual(["/api/v1/recap?season=2025-2026"]);
  expect(heading()).toBe("Season 2025/26");
  expect(main()).toContain("22 Nov 2025 – 12 Apr 2026");
  expect(document.querySelector("mark")?.textContent).toBe("74 new pistes, 31 new lifts");
  expect(screen.getByText("45 ski days in 6 areas, 2 of them for the first time")).toBeDefined();
  const figures = screen.getByRole("list", { name: "The season in figures" });
  expect([...figures.children].map((item) => item.textContent)).toEqual(["592 lift rides", "219\u202f060 m down", "1\u202f711 km skied"]);
  expect(main()!.lastIndexOf("lift rides")).toBeGreaterThan(main()!.indexOf("Probehorn"));
});

test("an area leads to its page in the season, one without a page leads nowhere", async () => {
  show("/season?season=2025-2026");
  await screen.findByText("Fictive Peak");
  expect(rows()).toHaveLength(6);
  expect(rows()[0]!.textContent).toBe("Fictive Peak5 new pistes, 1 new lift16 days");
  expect(rows()[0]!.querySelector("a")?.getAttribute("href")).toBe("/areas/1?season=2025-2026");
  expect(rows()[3]!.textContent).toContain("First time · 42 new pistes, 21 new lifts");
  // What is new is the yellow chip
  expect(rows()[3]!.querySelector(".bg-new")?.textContent).toBe("42 new pistes, 21 new lifts");
  expect(rows()[4]!.textContent).toBe("Sampletal3 days");
  expect(rows()[5]!.querySelector("a")).toBeNull();
  expect(rows()[5]!.textContent).toContain("1 day");
});

test("days without a ski area are said under the areas", async () => {
  show("/season", answering({ days_without_area: 2 }));
  expect(await screen.findByText("2 ski days without a ski area")).toBeDefined();
});

test.each([
  [1, [recapArea(1, "A", 1)], "1 ski day in 1 area"],
  [1, [recapArea(1, "A", 1, { first_time: true })], "1 ski day in 1 area, for the first time"],
  [2, [recapArea(1, "A", 2, { first_time: true }), recapArea(2, "B", 1, { first_time: true })], "2 ski days in 2 areas, all of them for the first time"],
  [3, [], "3 ski days"],
])("%i days: %#", async (days, areas, sentence) => {
  show("/season", answering({ days, areas, best: [] }));
  expect(await screen.findByText(sentence)).toBeDefined();
  // No area, no section for them
  expect(screen.queryByRole("heading", { name: "Areas" }) === null).toBe(!areas.length);
});

test("without anything new there is no line for it, and a figure of 0 is left out", async () => {
  show("/season", answering({ new: { lifts: 0, pistes: 0 }, lift_rides: 0, descent: 0, distance: 0 }));
  await screen.findByText("Fictive Peak");
  expect(document.querySelector("mark")).toBeNull();
  expect(screen.queryByRole("list", { name: "The season in figures" })).toBeNull();
});

test.each(["/season", "/season?season=this", "/season?season=2026-2027", "/season?season=nonsense", "/season?season=2024-2026", "/season?season="])(
  "%s is this season, so far",
  async (address) => {
    const { asked } = show(address, answering({ first: "2026-12-18", last: "2026-12-20" }));
    await screen.findByText("Fictive Peak");
    expect(asked).toEqual(["/api/v1/recap?season=2026-2027"]);
    expect(heading()).toBe("Season 2026/27");
    expect(main()).toContain("So far, until 20 Dec 2026");
    expect(select().value).toBe("this");
    expect(rows()[0]!.querySelector("a")?.getAttribute("href")).toBe("/areas/1?season=this");
  },
);

test("the select keeps the choice in the address", async () => {
  const { router, asked } = show("/season", (season) => Response.json(season === "2024-2025" ? noRecap(season) : recap));
  await vi.waitFor(() => expect(select().options).toHaveLength(4));
  expect([...select().options].map((option) => option.textContent)).toEqual(["All time", "This season", "2025/26", "2024/25"]);
  fireEvent.change(select(), { target: { value: "2024-2025" } });
  expect(await screen.findByText("No ski day in this season.")).toBeDefined();
  expect(router.state.location.search).toBe("?season=2024-2025");
  expect(router.state.historyAction).toBe("REPLACE");
  expect(asked.at(-1)).toBe("/api/v1/recap?season=2024-2025");
  expect(heading()).toBe("Season 2024/25");
  expect(document.querySelector("mark")).toBeNull();
  expect(screen.queryByRole("heading", { level: 2 })).toBeNull();
});

/** Takes another season in the select and waits until it is shown. */
async function choose(season: string) {
  fireEvent.change(select(), { target: { value: season } });
  await vi.waitFor(() => expect(heading()).toBe(`Season ${season.slice(0, 4)}/${season.slice(-2)}`));
  await screen.findByText("Fictive Peak");
}

test("another season starts with the picture closed and the cost off, also one seen before", async () => {
  URL.createObjectURL = () => "blob:1";
  URL.revokeObjectURL = () => {};
  const { asked } = show("/season?season=2024-2025", either, undefined, seasonCost({ pass_ids: [] }));
  await screen.findByText("Fictive Peak");
  await vi.waitFor(() => expect(select().options).toHaveLength(4));
  await choose("2025-2026");
  fireEvent.click(screen.getByRole("button", { name: t("recap.picture") }));
  fireEvent.click(await screen.findByRole("checkbox", { name: t("recap.picture.cost") }));
  await vi.waitFor(() => expect(asked).toContain("/activities/insights/2025-2026/share-image/?cost=1"));
  asked.length = 0;

  await choose("2024-2025");

  expect(screen.queryByRole("checkbox")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: t("recap.picture") }));
  expect((await screen.findByRole<HTMLInputElement>("checkbox", { name: t("recap.picture.cost") })).checked).toBe(false);
  expect(asked.filter((path) => path.startsWith("/activities/"))).toEqual(["/activities/insights/2024-2025/share-image/"]);
});

test("loading has the title and the select", async () => {
  show("/season?season=2025-2026", () => new Promise<Response>(() => {}));
  expect(await screen.findByRole("heading", { level: 1, name: "Season 2025/26" })).toBeDefined();
  expect(screen.getByText(t("app.loading"))).toBeDefined();
  expect(select().value).toBe("2025-2026");
});

test("a failure offers the request again", async () => {
  let failing = true;
  // 400 is not retried on its own
  show("/season", () => (failing ? Response.json({}, { status: 400 }) : Response.json(recap)));
  const retry = await screen.findByRole("button", { name: t("app.retry") });
  failing = false;
  fireEvent.click(retry);
  expect(await screen.findByText("Fictive Peak")).toBeDefined();
});

test("a season outside the plan says so, without a retry", async () => {
  show("/season?season=2024-2025", () => Response.json({ error: { code: "plan_limit", message: "", fields: [] } }, { status: 403 }));
  expect(await screen.findByText(t("area.planLimit"))).toBeDefined();
  expect(screen.queryByRole("button", { name: t("app.retry") })).toBeNull();
});

test("what reads the days again reads the season again", async () => {
  let days = 45;
  show("/season", () => Response.json({ ...recap, days }));
  await screen.findByText(/^45 ski days/);
  days = 46;
  await act(() => client.invalidateQueries({ queryKey: ["days"] }));
  expect(await screen.findByText(/^46 ski days/)).toBeDefined();
});

test("the best days of a season, each leading to its day", async () => {
  show("/season?season=2025-2026");
  expect(await screen.findByRole("heading", { name: "Best days" })).toBeDefined();
  expect(records().map((item) => item.textContent)).toEqual([
    "24Most lift rides14 Feb",
    "19Most different pistes15 Feb",
    "22Most new lifts and pistes14 Feb",
    "8\u202f260 mMost metres down17 Feb",
  ]);
  expect(records().map((item) => item.querySelector("a")?.getAttribute("href"))).toEqual(["/days/41", "/days/42", "/days/41", "/days/43"]);
  // Before the areas
  expect(main()!.indexOf("Best days")).toBeLessThan(main()!.indexOf("Areas"));
});

test.each([[[]], [undefined]])("without records, also in an answer stored before, there is no section: %#", async (best) => {
  show("/season", answering({ best } as Partial<Recap>));
  await screen.findByText("Fictive Peak");
  expect(screen.queryByRole("heading", { name: "Best days" })).toBeNull();
});

test("all time: the address asks for it and the select says it", async () => {
  const { asked, router } = show("/season?season=2025-2026");
  await screen.findByText("Fictive Peak");
  fireEvent.change(select(), { target: { value: "" } });
  expect(await screen.findByText("281 pistes and 136 lifts ridden")).toBeDefined();
  expect(router.state.location.search).toBe("?season=all");
  expect(asked.at(-1)).toBe("/api/v1/recap");
  expect(select().value).toBe("");
  expect(heading()).toBe("All seasons");
});

test("all time: ridden as Areas says it, days and seasons and areas, records with their year, the figures last", async () => {
  show("/season?season=all");
  // Yellow is only for what is new
  expect((await screen.findByText("281 pistes and 136 lifts ridden")).tagName).toBe("P");
  expect(main()).toContain("Since 2019/20");
  expect(screen.getByText("187 ski days in 8 seasons and 6 areas")).toBeDefined();
  expect(records()[0]!.textContent).toBe("27Most lift rides2 Mar 2024");
  const figures = screen.getByRole("list", { name: "All seasons in figures" });
  expect(figures.firstElementChild?.textContent).toBe("2\u202f431 lift rides");
  expect(main()!.lastIndexOf("lift rides")).toBeGreaterThan(main()!.indexOf("Most ridden"));
});

test("all time: a row per season with the days of each month, leading to the season", async () => {
  show("/season?season=all");
  const table = await screen.findByRole("table");
  const cells = [...table.querySelectorAll("tr")].map((line) => [...line.children].map((cell) => cell.textContent));
  expect(cells[0]).toEqual(["Season", "Nov", "Dec", "Jan", "Feb", "Mar", "Apr", "Days"]);
  expect(cells[1]).toEqual(["Season26/273 days", "0", "3", "0", "0", "0", "0", "3"]);
  expect(cells[2]).toEqual(["Season25/2645 days", "4", "9", "8", "11", "8", "5", "45"]);
  expect(cells).toHaveLength(9);
  // Six days and more stand out, in the colour of what is ridden
  const ridden = [...table.querySelectorAll("tr")[2]!.querySelectorAll("td > span")].map((mark) => mark.classList.contains("bg-ridden"));
  expect(ridden.slice(0, 6)).toEqual([false, true, true, true, true, false]);
  expect(screen.getByRole("link", { name: /^Season\s*25\/26$/ }).getAttribute("href")).toBe("/season?season=2025-2026");
  expect(screen.getByRole("table", { name: "Ski days by month" })).toBe(table);
  // Six months fit: no region to scroll
  expect(screen.queryByRole("region", { name: "Ski days by month" })).toBeNull();
});

test("all time: months in the order of a season, and more than seven scroll inside the card", async () => {
  const months = ["2025-09-01", "2025-10-01", "2025-11-01", "2025-12-01", "2026-01-01", "2026-02-01", "2026-03-01", "2026-07-01"];
  const season = { season: "2025-2026", days: 8, months: months.map((month) => ({ month, days: 1 })) };
  const earlier = { season: "2024-2025", days: 1, months: [{ month: "2025-05-01", days: 1 }] };
  show("/season?season=all", () => Response.json({ ...allSeasons, seasons: [season, earlier] }));
  const table = await screen.findByRole("table");
  expect([...table.querySelectorAll("thead th")].map((cell) => cell.textContent)).toEqual(["Season", "Sep", "Oct", "Nov", "Dec", "Jan", "Feb", "Mar", "May", "Jul", "Days"]);
  expect(screen.getByRole("region", { name: "Ski days by month" }).tabIndex).toBe(0);
});

test("all time: the five areas with most days with their lines, then all areas", async () => {
  show("/season?season=all");
  await vi.waitFor(() => expect(rows()[0]!.textContent).toBe("Fictive Peak19 of 22 lifts · 48 of 61 pistes82 days"));
  expect(rows().map((item) => item.querySelector("a")?.getAttribute("href"))).toEqual(["/areas/1", "/areas/2", "/areas/3", "/areas/4", "/areas/5", "/areas"]);
  expect(rows()[5]!.textContent).toBe("Your ski areas");
  expect(rows()).toHaveLength(6);
  expect(screen.getByText("Most days")).toBeDefined();
});

test.each([
  [0, 1, "1 lift ridden"],
  [1, 0, "1 piste ridden"],
  [0, 0, null],
])("all time: %i pistes and %i lifts ridden", async (pistes, lifts, line) => {
  show("/season?season=all", either, () => Response.json({ ...totals, pistes: completeness(pistes, 9), lifts: completeness(lifts, 9) }));
  await screen.findByRole("table");
  expect(screen.queryByText(/ ridden$/, { selector: "p" })?.textContent ?? null).toBe(line);
  expect(document.querySelector("mark, .bg-new")).toBeNull();
});

test("all time without the totals is shown without the line", async () => {
  show("/season?season=all", either, () => Response.json({}, { status: 400 }));
  await screen.findByRole("table");
  expect(document.querySelector("mark")).toBeNull();
});

test("all time without a ski day says so", async () => {
  show("/season?season=all", () => Response.json({ ...allSeasons, days: 0, seasons: [], areas: [], best: [] }));
  expect(await screen.findByText("No ski day yet.")).toBeDefined();
  expect(screen.queryByRole("table")).toBeNull();
});

test("all time outside the plan says so", async () => {
  show("/season?season=all", () => Response.json({ error: { code: "plan_limit", message: "", fields: [] } }, { status: 403 }));
  expect(await screen.findByText(t("area.planLimit"))).toBeDefined();
  expect(screen.queryByRole("button", { name: t("app.retry") })).toBeNull();
});

const months = () => [...document.querySelectorAll('section[aria-labelledby="recap-dates"] ul')];
const marks = () => [...document.querySelectorAll<HTMLAnchorElement>('section[aria-labelledby="recap-dates"] a')];
const on = (date: string, day_id: number, fresh = 0, area: string | null = "Musterberg") => ({ date, day_id, area, new: fresh });

test("the calendar: a list per month with a ski day, as many marks as days, what is new in all adding up", async () => {
  show("/season?season=2025-2026");
  expect(await screen.findByRole("heading", { name: "Ski days" })).toBeDefined();
  expect(months().map((list) => [list.getAttribute("aria-label"), list.children.length])).toEqual([
    ["November 2025", 4],
    ["December 2025", 9],
    ["January 2026", 8],
    ["February 2026", 11],
    ["March 2026", 8],
    ["April 2026", 5],
  ]);
  expect(marks()).toHaveLength(recap.days);
  const counted = marks().map((mark) => Number(/(\d+) new$/.exec(mark.getAttribute("aria-label")!)?.[1] ?? 0));
  expect(counted.reduce((sum, count) => sum + count)).toBe(recap.new!.lifts + recap.new!.pistes);
  // Between what was new and the best days
  expect(main()!.indexOf("Something new")).toBeLessThan(main()!.indexOf("Best days"));
});

test("a mark: its number, its full name, its day, and yellow only with something new", async () => {
  const dates = [on("2026-02-01", 7), on("2026-02-14", 8, 22), on("2026-02-15", 9, 1, null), on("2026-02-28", 10, 0, null)];
  show("/season", answering({ days: 4, dates }));
  await screen.findByRole("link", { name: "14 February 2026, Musterberg, 22 new" });
  expect(marks().map((mark) => [mark.textContent, mark.getAttribute("aria-label"), mark.getAttribute("href")])).toEqual([
    ["1", "1 February 2026, Musterberg", "/days/7"],
    ["14", "14 February 2026, Musterberg, 22 new", "/days/8"],
    ["15", "15 February 2026, 1 new", "/days/9"],
    ["28", "28 February 2026", "/days/10"],
  ]);
  expect(marks().map((mark) => mark.className.includes("bg-new"))).toEqual([false, true, true, false]);
  expect(marks().map((mark) => mark.className.includes("bg-ridden"))).toEqual([true, false, false, true]);
});

test("a season across the new year and one that starts and ends in the same month keeps the order of dates", async () => {
  const dates = [on("2025-09-30", 1), on("2025-12-31", 2), on("2026-01-01", 3), on("2026-09-01", 4)];
  show("/season", answering({ days: 4, dates }));
  await screen.findByRole("heading", { name: "Ski days" });
  expect(months().map((list) => list.getAttribute("aria-label"))).toEqual(["September 2025", "December 2025", "January 2026", "September 2026"]);
  expect([...document.querySelectorAll('section[aria-labelledby="recap-dates"] [data-month]')].map((month) => month.textContent)).toEqual(["Sep", "Dec", "Jan", "Sep"]);
  expect(marks().map((mark) => mark.textContent)).toEqual(["30", "31", "1", "1"]);
});

test.each([1, 3, 45, 120])("%i ski days are %i marks, a month of 31 days among them", async (count) => {
  const dates = Array.from({ length: count }, (_, i) => on(new Date(Date.UTC(2025, 11, 1 + i)).toISOString().slice(0, 10), i + 1));
  show("/season", answering({ days: count, dates }));
  await screen.findByRole("heading", { name: "Ski days" });
  expect(marks()).toHaveLength(count);
  expect(months()[0]!.children).toHaveLength(Math.min(count, 31));
});

test.each([[[]], [null], [undefined]])("without dates, also in an answer stored before, there is no calendar: %#", async (dates) => {
  show("/season", answering({ dates } as Partial<Recap>));
  await screen.findByText("Fictive Peak");
  expect(screen.queryByRole("heading", { name: "Ski days" })).toBeNull();
  expect(screen.queryByText("Something new")).toBeNull();
});

test("only a day with something new has a sign besides its colour, and the legend shows it", async () => {
  const dates = [on("2026-02-01", 7), on("2026-02-14", 8, 22), on("2026-02-15", 9, 1), on("2026-02-28", 10)];
  show("/season", answering({ days: 4, dates }));
  await screen.findByRole("heading", { name: "Ski days" });
  expect(marks().map((mark) => mark.querySelectorAll('[data-sign][aria-hidden="true"]').length)).toEqual([0, 1, 1, 0]);
  expect(["Something new", "Ski day"].map((text) => screen.getByText(text).querySelectorAll("[data-sign]").length)).toEqual([1, 0]);
  expect(screen.getByText("Ski day").querySelector(".bg-ridden")).not.toBeNull();
});

const section = (name: string | RegExp) => screen.queryByRole("region", { name });
const items = (name: string | RegExp) => within(section(name)!).getAllByRole("listitem");
const hrefs = (name: string | RegExp) => within(section(name)!).getAllByRole("link").map((link) => link.getAttribute("href"));
/** The sections' own requests are answered. */
const settled = () => vi.waitFor(() => expect(client.isFetching()).toBe(0));

test("a season: the three lifts and pistes ridden most and its newest badges, before the areas", async () => {
  const { also } = show("/season?season=2025-2026");
  await screen.findByRole("link", { name: /Alpha Gondola/ });
  await screen.findByText("Every red piste");
  expect(also.toSorted()).toEqual(["/api/v1/areas/most-ridden?season=2025-2026", "/api/v1/badges"]);
  expect(items("Most ridden").map((item) => item.textContent)).toEqual([
    "1Alpha Gondolachairlift, Mount Sample24 rides4 days",
    "2Beta Chairchairlift, Mount Sample18 rides4 days",
    "2Gamma T-barchairlift, Mount Sample18 rides4 days",
    "1Bravo Redred piste, Mount Sample38.6 km, 19 runs",
    "2Charlie Blueblue piste, Mount Sample14.2 km, 12 runs",
    "3Echo Blackblack piste, Mount Sample9.1 km, 12 runs",
  ]);
  expect(within(section("Most ridden")!).getAllByRole("heading", { level: 3 }).map((at) => at.textContent)).toEqual(["Lifts", "Pistes"]);
  expect(hrefs("Most ridden")[0]).toBe("/areas/1/lifts/11?season=2025-2026");
  expect(hrefs("Most ridden").at(-1)).toBe("/areas/most-ridden?season=2025-2026");
  // Only those earned from the first to the last ski day, and without a number
  expect(items("Badges").map((item) => item.textContent)).toEqual([
    "Half of the liftsMount SampleGold · 12 Apr 2026",
    "Half of the pistesMount SampleSilver · 14 Feb 2026",
    "Every red pisteMount SampleGold · 10 Jan 2026",
  ]);
  expect(hrefs("Badges")).toEqual(["/areas/badges"]);
  const order = [main()!.indexOf("Best days"), main()!.indexOf("Most ridden"), main()!.indexOf("Badges"), main()!.lastIndexOf("Areas")];
  expect(order).toEqual(order.toSorted((a, b) => a - b));
});

test("this season's links keep it", async () => {
  show("/season", answering({ first: "2026-12-18", last: "2026-12-20" }));
  await screen.findByRole("link", { name: /Alpha Gondola/ });
  await screen.findByText("Every black piste");
  expect(hrefs("Most ridden").at(-1)).toBe("/areas/most-ridden?season=this");
  expect(items("Badges")).toHaveLength(1);
});

test("all seasons: the number of badges, the newest three, and one link to the most ridden", async () => {
  const unknown = { ...badges.earned[0]!, family: "newer" as never };
  const { also } = show("/season?season=all", either, undefined, noCost, {
    badges: () => Response.json({ ...badges, earned: [unknown, ...badges.earned] }),
  });
  await screen.findByRole("link", { name: /Alpha Gondola/ });
  await screen.findByText("Every black piste");
  expect(also.toSorted()).toEqual(["/api/v1/areas/most-ridden", "/api/v1/badges"]);
  expect(items("Most ridden")).toHaveLength(6);
  expect(hrefs("Most ridden").at(-1)).toBe("/areas/most-ridden");
  expect(screen.getAllByRole("link", { name: t("most.entry") })).toHaveLength(1);
  // A family the app has no words for is neither shown nor counted
  expect(section(/^Badges\s*6$/)).not.toBeNull();
  expect(items(/^Badges\s*6$/).map((item) => item.textContent!.split("·")[1])).toEqual([" 20 Dec 2026", " 12 Apr 2026", " 14 Feb 2026"]);
});

test("a season without badges or rides has neither section", async () => {
  const none = { lifts: { items: [], unnamed: true }, pistes: { items: [], unnamed: false } };
  show("/season?season=2025-2026", either, undefined, noCost, {
    most: () => Response.json(none),
    badges: () => Response.json({ earned: [badges.earned[0]], next: [] }),
  });
  await screen.findByText("Fictive Peak");
  await vi.waitFor(() => expect([section("Most ridden"), section("Badges")]).toEqual([null, null]));
});

test("with lifts alone there is no list of pistes", async () => {
  show("/season", either, undefined, noCost, { most: () => Response.json({ ...mostRidden, pistes: { items: [], unnamed: false } }) });
  await screen.findByRole("link", { name: /Alpha Gondola/ });
  expect(within(section("Most ridden")!).getAllByRole("heading", { level: 3 }).map((at) => at.textContent)).toEqual(["Lifts"]);
});

test("a season without a ski day asks for neither", async () => {
  const { also } = show("/season", () => Response.json(noRecap("2026-2027")));
  await screen.findByText("No ski day in this season.");
  await settled();
  expect(also).toEqual([]);
});

const never = () => new Promise<Response>(() => {});

test("while they load, the page is there with grey rows of three each and the links", async () => {
  show("/season?season=2025-2026", either, undefined, noCost, { most: never, badges: never });
  await screen.findByText("Fictive Peak");
  for (const [name, count] of [["Most ridden", 6], ["Badges", 3]] as const) {
    expect(section(name)!.querySelectorAll("[data-waiting] li")).toHaveLength(count);
    expect(within(section(name)!).getByText(t("app.loading"))).toBeDefined();
    expect(within(section(name)!).getAllByRole("link")).toHaveLength(1);
  }
});

test.each([
  ["a failure", () => Response.json({}, { status: 400 })],
  ["the plan's limit", planLimit],
])("after %s each section is its heading and link", async (_, answer) => {
  for (const address of ["/season?season=2025-2026", "/season?season=all"]) {
    show(address, either, undefined, noCost, { most: answer, badges: answer });
    await screen.findByRole("table", {}, { timeout: 100 }).catch(() => screen.findByText("Fictive Peak"));
    await vi.waitFor(() => expect(document.querySelectorAll("[data-waiting]")).toHaveLength(0));
    await settled();
    for (const name of ["Most ridden", "Badges"]) {
      expect(within(section(name)!).getAllByRole("link")).toHaveLength(1);
      expect(section(name)!.querySelector("li")).toBeNull();
    }
    cleanup();
  }
});

test("all seasons without a badge: the heading without a number, and the link", async () => {
  show("/season?season=all", either, undefined, noCost, { badges: () => Response.json({ earned: [], next: [] }) });
  await screen.findByRole("link", { name: /Alpha Gondola/ });
  await settled();
  expect(section("Badges")!.textContent).toBe("BadgesAll badges");
});

test("coming back to the window doesn't ask for them again", async () => {
  const { also } = show("/season?season=2025-2026");
  await screen.findByRole("link", { name: /Alpha Gondola/ });
  await settled();
  try {
    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    await settled();
    expect(also).toHaveLength(2);
  } finally {
    focusManager.setFocused(undefined);
  }
});

const fills = () => screen.getByRole("main").classList.contains("side:@container");
/** The parts side by side, each as the text of its headings. */
const parts = () => [...document.querySelectorAll("main > div > div")].map((part) => [...part.querySelectorAll("h2")].map((h2) => h2.textContent));

test("two columns with ski days: the areas right of the best days, which stand first", async () => {
  show("/season?season=2025-2026");
  expect(fills()).toBe(false);
  await vi.waitFor(() => expect(rows().length).toBeGreaterThan(0));
  expect(fills()).toBe(true);
  const [left, right] = parts();
  expect(left!.join()).not.toContain(t("recap.areas"));
  expect(right).toContain(t("recap.areas"));
  expect(records()[0]!.compareDocumentPosition(rows()[0]!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test.each([["a season", "/season?season=2025-2026"], ["all seasons", "/season?season=all"]])("one column without a ski day: %s", async (_, address) => {
  show(address, () => Response.json(noRecap("2025-2026")));
  await vi.waitFor(() => expect(main()).toContain(t(address.endsWith("all") ? "recap.noneYet" : "recap.none")));
  expect(fills()).toBe(false);
});
