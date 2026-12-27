import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { Area, Totals } from "../api/areas";
import { ApiError } from "../api/client";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { t as moved } from "../messages/moved";
import { wipe } from "../offline/wipe";
import { AreasPage } from "./AreasPage";

const area = (id: number, name: string, change: Partial<Area> = {}): Area => ({
  id,
  name,
  country: null,
  lifts: { ridden: 1, total: 4 },
  pistes: { ridden: 1, total: 4 },
  last_visit: "2026-01-10",
  on_pass: false,
  ...change,
});

const unridden = { last_visit: null, on_pass: true, lifts: { ridden: 0, total: 4 }, pistes: { ridden: 0, total: 4 } };
const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} };
/** A response that arrives when the test says so. */
function held() {
  const waiting: ((response: Response) => void)[] = [];
  const promise = new Promise<Response>((resolve) => waiting.push(resolve));
  return { promise, release: (response: Response) => waiting.forEach((resolve) => resolve(response)) };
}
const planLimit = () => Response.json({ error: { code: "plan_limit", message: "", fields: [] } }, { status: 403 });

const figures = (ridden: number, all: number) => ({ ridden, total: all });
const totalsOf = (change: Partial<Totals> = {}): Totals => ({ lifts: figures(0, 0), pistes: figures(0, 0), passes: [], ...change });
const pass = (name: string, area_ids: number[], lifts = figures(1, 4), pistes = figures(2, 8)) => ({ name, area_ids, lifts, pistes });

/** `answer` gets the season asked for, "" for all time; so does `totals`, the answer of the totals. */
function show(
  answer: (season: string) => Response | Promise<Response>,
  path: string | { pathname: string; search?: string; state?: unknown }[] = "/areas",
  index = 0,
  totals: (season: string) => Response | Promise<Response> = () => Response.json(totalsOf()),
) {
  const asked: string[] = [];
  const askedTotals: string[] = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname, searchParams } = new URL(request.url);
    if (pathname === "/api/v1/me") return Response.json(me);
    if (pathname === "/api/v1/seasons") return Response.json({ seasons: ["2024-2025", "2023-2024", "2019-2020"] });
    const season = searchParams.get("season") ?? "";
    if (pathname === "/api/v1/areas/totals") {
      askedTotals.push(season);
      return totals(season);
    }
    asked.push(season);
    return answer(season);
  });
  // Where the links of a note lead is another screen's business
  const router = createMemoryRouter([{ path: "/areas", element: <AreasPage /> }, { path: "*", element: null }], {
    initialEntries: typeof path === "string" ? [path] : path,
    initialIndex: index,
  });
  const client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { asked, askedTotals, router, client };
}

const list = (...areas: Area[]) => () => Response.json(areas);
const names = () => [...document.querySelectorAll("li a > span:first-child > span:first-child > span:first-child")].map((e) => e.textContent);
const rowOf = async (name: string) => (await screen.findByText(name)).closest("a") as HTMLAnchorElement;
/** The headings of the groups of rows */
const headings = () =>
  screen
    .queryAllByRole("heading", { level: 2 })
    .filter((heading) => heading.nextElementSibling?.querySelector("li a"))
    .map((heading) => heading.textContent);
const order = () => screen.getByRole<HTMLSelectElement>("combobox", { name: t("areas.order") });
const seasonSelect = () => screen.getByRole<HTMLSelectElement>("combobox", { name: t("season.period") });
/** A choice in the select: "" is all time, "this" the running season. */
const choose = (value: string) => fireEvent.change(seasonSelect(), { target: { value } });

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
});

test("a row says what is ridden, and opens the area's page", async () => {
  show(list(area(3, "Fictive Peak", { country: "CH", lifts: { ridden: 9, total: 15 }, pistes: { ridden: 12, total: 40 } })));
  const row = await rowOf("Fictive Peak");
  expect(row.getAttribute("href")).toBe("/areas/3");
  expect(row.textContent).toBe("Fictive PeakSwitzerland9 of 15 lifts · 12 of 40 pistesLast visit 10 Jan 2026");
  expect(parseFloat(row.querySelector<HTMLElement>("[data-bar] > span")!.style.width)).toBeCloseTo((21 / 55) * 100, 2);
  expect(row.querySelector("[data-bar]")?.getAttribute("aria-hidden")).toBe("true");
  expect(row.querySelector("[data-bar] > span")!.classList.contains("bg-ridden")).toBe(true);
});

test("says 0, some and all ridden, and leaves out what isn't mapped", async () => {
  const none = { ridden: 0, total: 0 };
  show(
    list(
      area(1, "Nothing ridden", { lifts: { ridden: 0, total: 1 }, pistes: { ridden: 0, total: 1 } }),
      area(2, "All of it", { lifts: { ridden: 2, total: 2 }, pistes: { ridden: 3, total: 3 } }),
      area(3, "No lifts", { lifts: none }),
      area(4, "No pistes", { pistes: none, country: "??" }),
      area(5, "Nothing mapped", { lifts: none, pistes: none }),
    ),
  );
  const nothing = await rowOf("Nothing ridden");
  expect(nothing.textContent).toContain("0 of 1 lift · 0 of 1 piste");
  expect(nothing.querySelector("[data-bar]")?.children).toHaveLength(0);
  expect(nothing.textContent).not.toContain(t("areas.allRidden"));
  expect((await rowOf("All of it")).textContent).toContain(t("areas.allRidden"));
  expect((await rowOf("No lifts")).textContent).toBe("No lifts1 of 4 pistesLast visit 10 Jan 2026");
  // Something that is no country code is left out
  expect((await rowOf("No pistes")).textContent).toBe("No pistes1 of 4 liftsLast visit 10 Jan 2026");
  const unmapped = await rowOf("Nothing mapped");
  expect(within(unmapped).getByText(t("areas.nothingMapped"))).toBeDefined();
  expect(unmapped.querySelector("[data-bar]")).toBeNull();
  expect(unmapped.textContent).not.toContain(t("areas.allRidden"));
});

test("visited areas come first, then those of a pass that weren't visited", async () => {
  show(list(area(1, "Pass only", unridden), area(2, "Been there", { on_pass: true })));
  await rowOf("Pass only");
  expect(headings()).toEqual([t("areas.visited"), t("areas.onPass")]);
  expect(names()).toEqual(["Been there", "Pass only"]);
  expect(screen.queryByText(t("areas.notVisited"))).toBeNull();
});

test("under this season the pass heading speaks of the season", async () => {
  show(list(area(1, "Pass only", unridden), area(2, "Been there")), "/areas?season=this");
  await rowOf("Pass only");
  expect(headings()).toEqual([t("areas.visited"), t("areas.onPassSeason", { when: "this season" })]);
});

test.each(["/areas", "/areas?season=this"])("on %s an area ridden from a day next door counts as visited", async (path) => {
  show(list(area(1, "Next door", { last_visit: null, on_pass: true })), path);
  expect((await rowOf("Next door")).textContent).not.toMatch(/not visited/i);
});

test("one group has no heading, and unvisited rows say so", async () => {
  show(list(area(1, "Pass only", unridden)));
  expect((await rowOf("Pass only")).textContent).toContain(t("areas.notVisited"));
  expect(headings()).toEqual([]);
});

test.each([
  ["/areas", "/areas/1"],
  ["/areas?season=this", "/areas/1?season=this"],
])("a row on %s opens the area in the same period", async (path, href) => {
  show(list(area(1, "Fictive Peak")), path);
  expect((await rowOf("Fictive Peak")).getAttribute("href")).toBe(href);
});

test.each(["", "?sort=name", "?sort=complete"])("areas with the same name and %o go by id", async (search) => {
  show(list(area(2, "Twin"), area(1, "Twin")), `/areas${search}`);
  await screen.findAllByText("Twin");
  const links = [...document.querySelectorAll("li a")].map((e) => e.getAttribute("href"));
  expect(links).toEqual(["/areas/1", "/areas/2"]);
});

const some = (ridden: number, total: number) => ({ lifts: { ridden, total }, pistes: { ridden: 0, total: 0 } });
const AREAS = [
  area(1, "Able", { ...some(0, 0), last_visit: "2026-03-01" }),
  area(2, "Charlie", { ...some(1, 2), last_visit: "2026-02-01" }),
  area(3, "Bravo", { ...some(1, 2), last_visit: "2026-02-01" }),
  area(4, "Alpha", { ...some(0, 2), last_visit: "2026-01-01" }),
];

test.each([
  ["", ["Able", "Bravo", "Charlie", "Alpha"]],
  ["?sort=complete", ["Bravo", "Charlie", "Alpha", "Able"]],
  ["?sort=name", ["Able", "Alpha", "Bravo", "Charlie"]],
  ["?sort=constructor", ["Able", "Bravo", "Charlie", "Alpha"]],
])("the order of %o, with ties by name", async (search, expected) => {
  show(list(...AREAS), `/areas${search}`);
  await rowOf("Alpha");
  expect(names()).toEqual(expected);
});

test("the chosen order goes into the address", async () => {
  const { router, asked } = show(list(...AREAS));
  await rowOf("Alpha");
  fireEvent.change(order(), { target: { value: "name" } });
  await vi.waitFor(() => expect(names()[0]).toBe("Able"));
  expect(router.state.location.search).toBe("?sort=name");
  // Back leaves the list instead of undoing the choice
  expect(router.state.historyAction).toBe("REPLACE");
  fireEvent.change(order(), { target: { value: "recent" } });
  await vi.waitFor(() => expect(router.state.location.search).toBe(""));
  expect(asked).toEqual([""]);
});

test("the season switch changes the figures, and keeps the old rows while it loads", async () => {
  const { promise, release } = held();
  const { router, asked } = show(
    (season) => (season ? promise : Response.json([area(1, "Old row")])),
    "/areas?sort=name",
  );
  await rowOf("Old row");
  expect(seasonSelect().value).toBe("");
  choose("this");
  await vi.waitFor(() => expect(asked).toEqual(["", "2025-2026"]));
  expect(seasonSelect().value).toBe("this");
  expect(screen.getByText("Old row")).toBeDefined();
  release(Response.json([area(2, "New row")]));
  await rowOf("New row");
  expect(screen.queryByText("Old row")).toBeNull();
  expect(router.state.location.search).toBe("?sort=name&season=this");
});

test("the address of this season opens it", async () => {
  const { asked } = show(list(area(1, "Fictive Peak")), "/areas?season=this");
  await rowOf("Fictive Peak");
  expect(asked.toSorted()).toEqual(["", "2025-2026"]);
  expect(seasonSelect().value).toBe("this");
});

test.each(["/areas", "/areas?season=this"])("a plan without all time gets this season on %s, and never a switch", async (path) => {
  const { promise, release } = held();
  const { asked } = show((season) => (season ? Response.json([area(1, "Pass only", { last_visit: null, lifts: { ridden: 0, total: 1 }, pistes: { ridden: 0, total: 0 } })]) : promise), path);
  // While the plan is unknown there are no controls
  await vi.waitFor(() => expect(asked).toContain(""));
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.queryByRole("combobox")).toBeNull();
  release(planLimit());
  expect((await rowOf("Pass only")).textContent).toContain(t("areas.notVisitedSeason", { when: "this season" }));
  expect(asked.toSorted()).toEqual(["", "2025-2026"]);
  expect(screen.queryByRole("button")).toBeNull();
  expect(order()).toBeDefined();
});

test("a failed refetch keeps the list", async () => {
  let failing = false;
  const { client, asked } = show(() => (failing ? Response.json({}, { status: 400 }) : Response.json([area(1, "Fictive Peak")])));
  await rowOf("Fictive Peak");
  failing = true;
  await act(() => client.refetchQueries());
  await vi.waitFor(() => expect(client.getQueryState(["areas", "all"])?.status).toBe("error"));
  // The page has drawn the failure by now
  await act(() => new Promise((resolve) => setTimeout(resolve)));
  expect(asked).toHaveLength(2);
  expect(screen.getByText("Fictive Peak")).toBeDefined();
  expect(screen.queryByRole("alert")).toBeNull();
});

/*
 * When may rows of the other period stand in for those of the period shown? Only right after a switch on this page.
 * In each case the request of the shown period is held, and the other one has its answer where it can.
 */
const THIS = { pathname: "/areas", search: "?season=this", state: { switched: true } };
const ALL = { pathname: "/areas", state: { switched: true } };
type Case = [name: string, period: "this season" | "all time", rows: string | null, run: () => Promise<void>];

/** All time answers, the season is held. */
const seasonHeld = () => {
  const { promise } = held();
  return (season: string) => (season ? promise : Response.json([area(1, "All row")]));
};
/** The season answers, all time is held. */
const allHeld = () => {
  const { promise } = held();
  return (season: string) => (season ? Response.json([area(2, "Season row")]) : promise);
};
/** The period fails once and is then held. */
const failsOnce = (failing: "this season" | "all time") => {
  const { promise } = held();
  let tries = 0;
  return (season: string) => {
    if ((failing === "all time") === Boolean(season)) return Response.json([area(season ? 2 : 1, season ? "Season row" : "All row")]);
    return ++tries === 1 ? Response.json({}, { status: 400 }) : promise;
  };
};
const press = (name: "app.retry") => fireEvent.click(screen.getByRole("button", { name: t(name) }));

const CASES: Case[] = [
  ["a load", "this season", null, async () => void show(seasonHeld(), "/areas?season=this")],
  ["a load", "all time", null, async () => void show(allHeld(), "/areas")],
  // The browser keeps the state of the entry through a reload
  ["a reload", "this season", null, async () => void show(seasonHeld(), [THIS])],
  ["a reload", "all time", null, async () => void show(allHeld(), [ALL])],
  ...(["Back", "Forward"] as const).flatMap((way): Case[] => {
    const go = async (answer: ReturnType<typeof seasonHeld>, from: typeof ALL, to: typeof ALL) => {
      const { router, asked } = way === "Back" ? show(answer, [to, from], 1) : show(answer, [from, to], 0);
      await vi.waitFor(() => expect(asked).toContain(""));
      await act(() => router.navigate(way === "Back" ? -1 : 1));
    };
    return [
      [way, "this season", null, () => go(seasonHeld(), ALL, THIS)],
      [way, "all time", null, () => go(allHeld(), THIS, ALL)],
    ];
  }),
  [
    "a retry",
    "this season",
    null,
    async () => {
      show(failsOnce("this season"));
      await rowOf("All row");
      choose("this");
      await screen.findByRole("alert");
      press("app.retry");
    },
  ],
  [
    "a retry",
    "all time",
    null,
    async () => {
      show(failsOnce("all time"));
      await screen.findByRole("alert");
      choose("this");
      await rowOf("Season row");
      choose("");
      await screen.findByRole("alert");
      press("app.retry");
    },
  ],
  [
    "a switch",
    "this season",
    "All row",
    async () => {
      show(seasonHeld());
      await rowOf("All row");
      choose("this");
    },
  ],
  [
    "a switch and a change of the order",
    "this season",
    "All row",
    async () => {
      show(seasonHeld());
      await rowOf("All row");
      choose("this");
      fireEvent.change(order(), { target: { value: "name" } });
    },
  ],
  // All time is always asked first, so a switch to it finds its own rows
  [
    "a switch",
    "all time",
    "All row",
    async () => {
      show((season) => Response.json([area(season ? 2 : 1, season ? "Season row" : "All row")]), "/areas?season=this");
      await rowOf("Season row");
      choose("");
    },
  ],
];

test.each(CASES)("after %s to %s the rows are %o", async (_name, _period, rows, run) => {
  await run();
  // Until every answer that isn't held is there and drawn
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  expect(names()).toEqual(rows ? [rows] : []);
  expect(screen.queryByText(t("app.loading")) === null).toBe(rows !== null);
});

test("each switch of the season is announced once, with the number of areas", async () => {
  show((season) => Response.json(season ? [area(1, "One")] : [area(1, "One"), area(2, "Two")]));
  await rowOf("Two");
  const status = document.querySelector("[data-count]") as HTMLOutputElement;
  expect(status.textContent).toBe("");
  // Every text the element had: a screen reader may read each one
  const texts: string[] = [];
  const observer = new MutationObserver(() => texts.push(status.textContent ?? ""));
  // Without act, which would draw both changes of a switch at once; a browser draws them one by one
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", false);
  observer.observe(status, { childList: true, characterData: true, subtree: true });
  choose("this");
  await vi.waitFor(() => expect(status.textContent).toBe("1 area this season"));
  choose("");
  await vi.waitFor(() => expect(status.textContent).toBe("2 areas, all time"));
  observer.disconnect();
  vi.unstubAllGlobals();
  expect(texts.filter(Boolean)).toEqual(["1 area this season", "2 areas, all time"]);
});

test.each([
  ["/areas", t("areas.empty")],
  ["/areas?season=this", t("areas.emptySeason")],
])("with no areas %s says so and leads to the import", async (path, text) => {
  show(list(), path);
  expect(await screen.findByText(text)).toBeDefined();
  expect(screen.getByRole("link", { name: t("days.import") }).getAttribute("href")).toBe("/import");
});

test("loads under the heading", () => {
  show(() => new Promise<Response>(() => {}));
  expect(screen.getByRole("heading", { level: 1, name: t("areas.title") })).toBeDefined();
  expect(screen.getByText(t("app.loading"))).toBeDefined();
});

test.each([400, 404, 403])("a %i says that something went wrong, not something about a day", async (status) => {
  let failing = true;
  show(() => (failing ? Response.json({}, { status }) : Response.json([area(1, "Fictive Peak")])));
  expect((await screen.findByRole("alert")).textContent).toContain(t("app.error"));
  failing = false;
  fireEvent.click(screen.getByRole("button", { name: t("app.retry") }));
  expect(await rowOf("Fictive Peak")).toBeDefined();
});

const ROWS = [area(1, "Able"), area(2, "Bravo"), area(3, "Charlie", unridden)];
const PASSES = [pass("Fictive Pass", [1, 3]), pass("Nowhere Pass", [], figures(0, 0), figures(0, 0)), pass("Other Pass", [2])];
const TOTALS = totalsOf({ lifts: figures(2, 9), pistes: figures(3, 1210), passes: PASSES });
const whole = () => Response.json(TOTALS);
const sentence = () => document.querySelector("[data-totals] > div")?.textContent;
const card = (name: string) => screen.getByRole("button", { name: new RegExp(`^${name}`) }) as HTMLButtonElement;
const cards = () => [...document.querySelectorAll("button[aria-pressed] [data-name]")].map((e) => e.textContent);
const status = () => document.querySelector("[data-count]")!.textContent;

test("above the list: what is ridden altogether, and a card per pass with a covered area", async () => {
  show(list(...ROWS), "/areas", 0, whole);
  await rowOf("Able");
  expect(sentence()).toBe("2 lifts and 3 pistes riddenof 9 lifts and 1210 pistes");
  expect(cards()).toEqual(["Fictive Pass", "Other Pass"]);
  // The mark of a chosen card is drawn only then, and not read
  expect(card("Fictive Pass").textContent).toBe("Fictive Pass1 of 4 lifts · 2 of 8 pistes");
  expect(card("Fictive Pass").title).toBe("Fictive Pass");
  expect(parseFloat(card("Fictive Pass").querySelector<HTMLElement>("[data-bar] > span")!.style.width)).toBeCloseTo(25, 2);
  expect(seasonSelect().value).toBe("");
});

test.each([
  [figures(1, 1), figures(1, 1), "1 lift and 1 piste ridden", "of 1 lift and 1 piste"],
  [figures(0, 2), figures(0, 0), "0 lifts ridden", "of 2 lifts"],
  [figures(0, 0), figures(2, 2), "2 pistes ridden", "of 2 pistes"],
])("the totals of %o lifts and %o pistes", async (lifts, pistes, said, of) => {
  show(list(...ROWS), "/areas", 0, () => Response.json(totalsOf({ lifts, pistes })));
  await rowOf("Able");
  expect(sentence()).toBe(`${said}${of}`);
});

test("with nothing mapped there are no totals, and without a pass no cards", async () => {
  show(list(...ROWS));
  await rowOf("Able");
  expect(sentence()).toBeUndefined();
  expect(screen.queryByText(t("passes.title"))).toBeNull();
});

test("a pass card says when all is ridden, and when nothing is mapped", async () => {
  const passes = [pass("Done", [1], figures(2, 2), figures(3, 3)), pass("Empty", [2], figures(0, 0), figures(0, 0))];
  show(list(...ROWS), "/areas", 0, () => Response.json(totalsOf({ passes })));
  await rowOf("Able");
  expect(card("Done").textContent).toContain(t("areas.allRidden"));
  // In the colour of what is ridden
  expect(within(card("Done")).getByText(t("areas.allRidden")).classList.contains("bg-ridden")).toBe(true);
  expect(card("Empty").textContent).toContain(t("areas.nothingMapped"));
  expect(card("Empty").querySelector("[data-bar]")).toBeNull();
});

test("a tap on a pass shows only its areas, in their groups; a second shows all", async () => {
  const { router } = show(list(...ROWS), "/areas?sort=name", 0, whole);
  await rowOf("Able");
  fireEvent.click(card("Fictive Pass"));
  await vi.waitFor(() => expect(names()).toEqual(["Able", "Charlie"]));
  expect(headings()).toEqual([t("areas.visited"), t("areas.onPass")]);
  expect(router.state.location.search).toBe("?sort=name&pass=Fictive+Pass");
  expect(router.state.historyAction).toBe("REPLACE");
  expect(card("Fictive Pass").getAttribute("aria-pressed")).toBe("true");
  expect(card("Other Pass").getAttribute("aria-pressed")).toBe("false");
  // The totals are still those of all areas
  expect(sentence()).toContain("2 lifts and 3 pistes ridden");
  expect(status()).toBe("2 areas on Fictive Pass, all time");
  fireEvent.change(order(), { target: { value: "recent" } });
  expect(status()).toBe("2 areas on Fictive Pass, all time");
  fireEvent.click(card("Other Pass"));
  await vi.waitFor(() => expect(names()).toEqual(["Bravo"]));
  expect(status()).toBe("1 area on Other Pass, all time");
  fireEvent.click(card("Other Pass"));
  await vi.waitFor(() => expect(names()).toHaveLength(3));
  expect(router.state.location.search).toBe("");
  expect(status()).toBe("3 areas, all time");
});

test.each([
  ["?pass=Fictive+Pass", ""],
  ["?season=this&pass=Fictive+Pass", "2025-2026"],
])("%s opens filtered, says nothing, and asks for the totals of its period only", async (search, period) => {
  const { askedTotals } = show(list(...ROWS), `/areas${search}`, 0, whole);
  await rowOf("Able");
  expect(askedTotals).toEqual([period]);
  expect(names()).toEqual(["Able", "Charlie"]);
  expect(card("Fictive Pass").getAttribute("aria-pressed")).toBe("true");
  expect(status()).toBe("");
});

test.each(["Unknown", "Nowhere Pass", ""])("?pass=%s shows all", async (name) => {
  show(list(...ROWS), `/areas?pass=${name}`, 0, whole);
  await rowOf("Able");
  expect(names()).toHaveLength(3);
  expect(seasonSelect().value).toBe("");
});

test("passes of the same name are chosen together", async () => {
  const passes = [pass("Twin", [1]), pass("Twin", [2])];
  show(list(...ROWS), "/areas?pass=Twin", 0, () => Response.json(totalsOf({ passes })));
  await rowOf("Able");
  expect(names()).toEqual(["Able", "Bravo"]);
  expect(document.querySelectorAll("button[aria-pressed=true]")).toHaveLength(2);
});

const seasonTotals = totalsOf({ lifts: figures(1, 4), passes: [pass("Season Pass", [2])] });
const byPeriod = (season: string) => Response.json(season ? seasonTotals : TOTALS);

test("under this season the totals, the cards and the announcement are of the season", async () => {
  const { askedTotals } = show(list(...ROWS), "/areas?pass=Fictive+Pass", 0, byPeriod);
  await rowOf("Able");
  // Only the shown period is asked for
  expect(askedTotals).toEqual([""]);
  choose("this");
  await vi.waitFor(() => expect(sentence()).toBe("1 lift riddenof 4 lifts this season"));
  expect(askedTotals).toEqual(["", "2025-2026"]);
  // The season has no such pass: all are shown, and said so
  expect(names()).toHaveLength(3);
  expect(cards()).toEqual(["Season Pass"]);
  await vi.waitFor(() => expect(status()).toBe("3 areas this season"));
  fireEvent.click(card("Season Pass"));
  await vi.waitFor(() => expect(status()).toBe("1 area on Season Pass this season"));
});

test("the rows of a period come only with its totals", async () => {
  const { promise, release } = held();
  show((season) => Response.json([area(1, season ? "Season row" : "All row")]), "/areas", 0, (season) => (season ? promise : whole()));
  await rowOf("All row");
  choose("this");
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  // The season's rows are there, its totals aren't: all time stays, under its own name
  expect(names()).toEqual(["All row"]);
  expect(sentence()).not.toContain("this season");
  expect(status()).toBe("");
  release(byPeriod("2025-2026"));
  await rowOf("Season row");
  expect(sentence()).toContain("this season");
  expect(status()).toBe("1 area this season");
});

test("on a load the list waits a moment for the totals", async () => {
  const { promise, release } = held();
  const { asked } = show(list(...ROWS), "/areas?pass=Fictive+Pass", 0, () => promise);
  await vi.waitFor(() => expect(asked).toEqual([""]));
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  expect(names()).toEqual([]);
  expect(screen.getByText(t("app.loading"))).toBeDefined();
  release(whole());
  await rowOf("Able");
  expect(names()).toEqual(["Able", "Charlie"]);
});

test("totals that fail leave the list, and can be asked for again", async () => {
  let failing = true;
  const { promise, release } = held();
  let retried = false;
  show(list(...ROWS), "/areas?pass=Fictive+Pass", 0, () => (failing ? Response.json({}, { status: 400 }) : ((retried = true), promise)));
  await rowOf("Able");
  expect(names()).toHaveLength(3);
  expect(screen.getByRole("alert").textContent).toContain(t("totals.failed"));
  expect(sentence()).toBeUndefined();
  failing = false;
  fireEvent.click(screen.getByRole("button", { name: t("app.retry") }));
  await vi.waitFor(() => expect(retried).toBe(true));
  // The list stays while the totals load
  expect(names()).toHaveLength(3);
  expect(screen.getByText(t("app.loading"))).toBeDefined();
  release(whole());
  await vi.waitFor(() => expect(names()).toEqual(["Able", "Charlie"]));
  expect(screen.queryByRole("alert")).toBeNull();
});

test("totals that can't be refreshed say so under the old ones", async () => {
  let failing = false;
  const { client } = show(list(...ROWS), "/areas", 0, () => (failing ? Response.json({}, { status: 400 }) : whole()));
  await rowOf("Able");
  expect(screen.queryByText(t("totals.stale"))).toBeNull();
  failing = true;
  await act(() => client.refetchQueries());
  expect(await screen.findByText(t("totals.stale"))).toBeDefined();
  // In the room of the second line, which stays there unseen: nothing moves
  expect(screen.getByText("of 9 lifts and 1210 pistes").className).toBe("invisible");
  expect(screen.getByText(t("totals.stale")).parentElement).toBe(screen.getByText("of 9 lifts and 1210 pistes").parentElement);
  expect(sentence()).toContain("2 lifts and 3 pistes ridden");
  expect(cards()).toHaveLength(2);
  failing = false;
  fireEvent.click(screen.getByRole("button", { name: t("app.retry") }));
  await vi.waitFor(() => expect(screen.queryByText(t("totals.stale"))).toBeNull());
});

test("a list that fails shows no totals", async () => {
  show(() => Response.json({}, { status: 400 }), "/areas", 0, whole);
  await screen.findByRole("alert");
  expect(sentence()).toBeUndefined();
  expect(screen.queryByText(t("passes.title"))).toBeNull();
});

test("a plan without all time gets the totals of the season", async () => {
  const { askedTotals } = show(
    (season) => (season ? Response.json(ROWS) : planLimit()),
    "/areas",
    0,
    (season) => (season ? Response.json(seasonTotals) : planLimit()),
  );
  await rowOf("Able");
  expect(sentence()).toContain("this season");
  expect(askedTotals).toContain("2025-2026");
  expect(screen.queryByRole("alert")).toBeNull();
});

test("under the cards one group of rows has a heading, so that it isn't taken for a card", async () => {
  show(list(area(1, "Able"), area(2, "Bravo")), "/areas", 0, () => Response.json(totalsOf({ passes: [pass("Fictive Pass", [1])] })));
  await rowOf("Able");
  expect(headings()).toEqual([t("areas.yours")]);
  fireEvent.click(card("Fictive Pass"));
  await vi.waitFor(() => expect(headings()).toEqual([t("areas.onThisPass")]));
});

/** Every text the announcement had. */
const announced = () => {
  const texts: string[] = [];
  const element = document.querySelector("[data-count]")!;
  new MutationObserver(() => texts.push(element.textContent ?? "")).observe(element, { childList: true, characterData: true, subtree: true });
  return texts;
};
const wait = (ms: number) => act(() => new Promise((resolve) => setTimeout(resolve, ms)));

test("totals that take long don't hold the list back: it shows after a second, the wait above it", async () => {
  const { promise, release } = held();
  show(list(...ROWS), "/areas?pass=Fictive+Pass", 0, () => promise);
  await wait(500);
  expect(names()).toEqual([]);
  await vi.waitFor(() => expect(names()).toHaveLength(3), { timeout: 1500 });
  expect(screen.getByText(t("app.loading"))).toBeDefined();
  release(whole());
  await vi.waitFor(() => expect(names()).toEqual(["Able", "Charlie"]));
  expect(screen.queryByText(t("app.loading"))).toBeNull();
});

test("after the first failed attempt the list shows, while the totals are tried again", async () => {
  const { askedTotals } = show(list(...ROWS), "/areas", 0, () => Response.json({}, { status: 500 }));
  // Well before the second that a slow answer is waited for
  await vi.waitFor(() => expect(names()).toHaveLength(3), { timeout: 700 });
  expect(askedTotals).toHaveLength(1);
  expect(screen.getByText(t("app.loading"))).toBeDefined();
});

test("with a pass chosen, a season whose totals take long is announced once, when they are there", async () => {
  const { promise, release } = held();
  show((season) => Response.json(season ? ROWS.slice(1) : ROWS), "/areas?pass=Other+Pass", 0, (season) => (season ? promise : whole()));
  await rowOf("Bravo");
  const texts = announced();
  choose("this");
  // The season's rows are there; the pass stays chosen, by the areas it last had
  await vi.waitFor(() => expect(document.querySelector("[data-totals][aria-busy]")).not.toBeNull(), { timeout: 1500 });
  expect(names()).toEqual(["Bravo"]);
  await wait(20);
  expect(status()).toBe("");
  release(Response.json(totalsOf({ passes: [pass("Other Pass", [2])] })));
  await vi.waitFor(() => expect(status()).toBe("1 area on Other Pass this season"));
  expect(texts.filter(Boolean)).toEqual(["1 area on Other Pass this season"]);
});

test("a switch before the first totals are there keeps the rows that were shown", async () => {
  const { promise } = held();
  show((season) => (season ? held().promise : Response.json(ROWS)), "/areas", 0, () => promise);
  await vi.waitFor(() => expect(names()).toHaveLength(3), { timeout: 1500 });
  choose("this");
  await wait(20);
  expect(names()).toHaveLength(3);
});

/** What can be seen of an element: without what only keeps the room of a figure. */
const seen = (element: Element) => {
  const copy = element.cloneNode(true) as Element;
  copy.querySelectorAll(".invisible").forEach((hidden) => hidden.remove());
  return copy.textContent;
};
const seasonCards = totalsOf({
  lifts: figures(1, 1),
  passes: [pass("Fictive Pass", [1, 3], figures(1, 1), figures(0, 0)), pass("Other Pass", [2])],
});

test("after a switch with slow totals the headline and the cards stay, without the figures of the other period", async () => {
  const { promise, release } = held();
  show(list(...ROWS), "/areas?pass=Fictive+Pass", 0, (season) => (season ? promise : whole()));
  await rowOf("Able");
  expect(document.querySelector("[aria-busy]")).toBeNull();
  choose("this");
  await vi.waitFor(() => expect(document.querySelector("[data-totals][aria-busy]")).not.toBeNull(), { timeout: 1500 });
  expect(seen(document.querySelector("[data-totals] > div")!)).toBe(t("app.loading"));
  expect(cards()).toEqual(["Fictive Pass", "Other Pass"]);
  expect(seen(card("Fictive Pass"))).toBe("Fictive Pass");
  expect(card("Fictive Pass").querySelector("[data-bar]")).toBeNull();
  expect(card("Fictive Pass").closest("ul")!.getAttribute("aria-busy")).toBe("true");
  expect(card("Fictive Pass").getAttribute("aria-pressed")).toBe("true");
  expect(names()).toEqual(["Able", "Charlie"]);
  expect(status()).toBe("");
  release(Response.json(seasonCards));
  await vi.waitFor(() => expect(seen(card("Fictive Pass"))).toBe("Fictive PassAll ridden1 of 1 lift"));
  expect(seen(document.querySelector("[data-totals] > div")!)).toBe("1 lift riddenof 1 lift this season");
  expect(document.querySelector("[aria-busy]")).toBeNull();
  await vi.waitFor(() => expect(status()).toBe("2 areas on Fictive Pass this season"));
});

test("after a switch with totals that fail, their room says so, and the cards stay", async () => {
  let failing = true;
  show(list(...ROWS), "/areas?pass=Fictive+Pass", 0, (season) =>
    season && failing ? Response.json({}, { status: 400 }) : season ? Response.json(seasonCards) : whole(),
  );
  await rowOf("Able");
  choose("this");
  expect((await screen.findByRole("alert")).textContent).toBe(t("totals.failed") + t("app.retry"));
  expect(screen.getByRole("alert").closest("[data-totals]")).not.toBeNull();
  expect(cards()).toEqual(["Fictive Pass", "Other Pass"]);
  expect(seen(card("Fictive Pass"))).toBe("Fictive Pass");
  expect(document.querySelector("[aria-busy]")).toBeNull();
  // Which areas are on the pass this season isn't known: no count is said
  expect(status()).toBe("");
  failing = false;
  fireEvent.click(screen.getByRole("button", { name: t("app.retry") }));
  await vi.waitFor(() => expect(seen(card("Fictive Pass"))).toBe("Fictive PassAll ridden1 of 1 lift"));
});

test("the wait for one period's totals doesn't count for the other's", async () => {
  show((season) => Response.json(season ? [area(1, "Season row")] : [area(1, "All row")]), "/areas", 0, () => held().promise);
  await vi.waitFor(() => expect(names()).toEqual(["All row"]), { timeout: 1500 });
  choose("this");
  await wait(500);
  expect(names()).toEqual(["All row"]);
  await vi.waitFor(() => expect(names()).toEqual(["Season row"]), { timeout: 1500 });
});

const length = (ridden: number, all: number, share: number | null) => ({ ...figures(ridden, all), share });

test("a row and the totals say the share of the piste length, the count beside it", async () => {
  const totals = totalsOf({ lifts: figures(1, 4), pistes: length(1, 4, 51), passes: [pass("Fictive Pass", [1, 2])] });
  show(
    list(area(1, "Able", { pistes: length(1, 4, 58) }), area(2, "Bravo", { pistes: length(0, 4, 0), last_visit: null })),
    "/areas",
    0,
    () => Response.json(totals),
  );
  expect((await rowOf("Able")).textContent).toBe("Able1 of 4 lifts · 1 of 4 pistes58 % of the piste lengthLast visit 10 Jan 2026");
  // At 0 a row says nothing about the length; the totals and the area's page do
  expect((await rowOf("Bravo")).textContent).not.toContain("piste length");
  await vi.waitFor(() => expect(document.querySelector("[data-totals]")?.textContent).toContain("51 % of the piste length"));
  expect(document.querySelector<HTMLElement>("[data-length] > span")!.style.width).toBe("51%");
  // The card of a pass has none
  expect(screen.getByRole("button", { name: /Fictive Pass/ }).textContent).not.toContain("piste length");
});

test("an answer stored before the share, and pistes that are none, show no share", async () => {
  show(list(area(1, "Stored"), area(2, "No pistes", { pistes: length(0, 0, null) })), "/areas", 0, () =>
    Response.json(totalsOf({ lifts: figures(1, 4), pistes: figures(1, 4) })),
  );
  expect((await rowOf("Stored")).textContent).toBe("Stored1 of 4 lifts · 1 of 4 pistesLast visit 10 Jan 2026");
  expect((await rowOf("No pistes")).textContent).not.toContain("piste length");
  await vi.waitFor(() => expect(sentence()).toBeDefined());
  expect(sentence()).not.toContain("piste length");
  expect(document.querySelector("[data-length]")).toBeNull();
});

test.each([
  ["/areas", "/areas/most-ridden"],
  ["/areas?season=this", "/areas/most-ridden?season=this"],
])("on %s the foot of the totals leads to the most ridden of the same period", async (path, to) => {
  show(list(area(1, "Able")), path, 0, () => Response.json(totalsOf({ lifts: figures(1, 4) })));
  const entry = await screen.findByRole("link", { name: t("most.entry") });
  expect(entry.getAttribute("href")).toBe(to);
  // Beside it, all time whatever the period
  // In the totals: the row of places has its own
  const totals = within(document.querySelector<HTMLElement>("[data-totals]")!);
  expect(totals.getByRole("link", { name: "Badges" }).getAttribute("href")).toBe("/areas/badges");
});

// Any season: the rows name it by their number of ridden lifts
const RIDDEN_IN: Record<string, number> = { "": 4, "2025-2026": 3, "2024-2025": 2, "2023-2024": 1, "2019-2020": 0 };
const ofSeason = (season: string) =>
  Response.json(season === "2019-2020" ? [] : [area(1, "Able", { lifts: figures(RIDDEN_IN[season]!, 4) }), area(2, "Pass only", unridden)]);
const lifts = () => document.querySelector("li a")?.textContent?.match(/(\d) of 4 lifts/)?.[1];
/** All the page says, without the choices of the select */
const said = () => {
  const main = document.querySelector("main")!.cloneNode(true) as HTMLElement;
  main.querySelectorAll("select").forEach((select) => select.remove());
  return main.textContent!;
};

test("a past season is asked for, said everywhere, and kept on the way to an area and to the most ridden", async () => {
  const { asked, askedTotals } = show(ofSeason, "/areas?season=2024-2025", 0, () =>
    Response.json(totalsOf({ lifts: figures(2, 8), pistes: figures(1, 4) })),
  );
  await vi.waitFor(() => expect(said()).toContain("of 8 lifts and 4 pistes in 2024/25"));
  expect(asked.toSorted()).toEqual(["", "2024-2025"]);
  expect(askedTotals).toEqual(["2024-2025"]);
  expect(seasonSelect().value).toBe("2024-2025");
  expect(headings()).toEqual([t("areas.visited"), "On your pass, not visited in 2024/25"]);
  expect(said()).not.toContain("this season");
  expect((await rowOf("Able")).getAttribute("href")).toBe("/areas/1?season=2024-2025");
  expect(screen.getByRole("link", { name: t("most.entry") }).getAttribute("href")).toBe("/areas/most-ridden?season=2024-2025");
});

test("a season without a day stays chosen and says so", async () => {
  show(ofSeason, "/areas?season=2019-2020");
  await screen.findByText("No ski areas in 2019/20.");
  expect(seasonSelect().value).toBe("2019-2020");
});

test.each(["2024-2026", "nonsense"])("?season=%s is all time", async (season) => {
  const { asked } = show(ofSeason, `/areas?season=${season}`);
  await vi.waitFor(() => expect(lifts()).toBe("4"));
  expect(seasonSelect().value).toBe("");
  expect(asked).toEqual([""]);
});

test("the running season's label is this season", async () => {
  show(ofSeason, "/areas?season=2025-2026");
  await vi.waitFor(() => expect(lifts()).toBe("3"));
  expect(seasonSelect().value).toBe("this");
});

test("only the season shown before stands in while another loads", async () => {
  const older = held();
  const oldest = held();
  const { router } = show((season) => (season === "2024-2025" ? older.promise.then((response) => response.clone()) : season === "2023-2024" ? oldest.promise : ofSeason(season)));
  await vi.waitFor(() => expect(lifts()).toBe("4"));
  // Neither has come yet: all time, which was shown, stays
  choose("2024-2025");
  choose("2023-2024");
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  expect(lifts()).toBe("4");
  expect(router.state.location.search).toBe("?season=2023-2024");
  choose("this");
  await vi.waitFor(() => expect(lifts()).toBe("3"));
  // Now this season was shown: not all time
  choose("2024-2025");
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  expect(lifts()).toBe("3");
  expect(said()).toContain("not visited this season");
  older.release(ofSeason("2024-2025"));
  await vi.waitFor(() => expect(lifts()).toBe("2"));
  expect(said()).toContain("not visited in 2024/25");
});

const FROM = "/areas?from=statistics";
const note = () => document.querySelector<HTMLElement>("[data-moved]");
const noteText = `${moved("moved.statistics")}${moved("moved.season")}${moved("moved.most")}`;
const noteSaid = () => vi.waitFor(() => expect(note()?.textContent).toBe(noteText));
/** Long enough for a note to have been filled. */
const settled = () => act(() => new Promise((resolve) => setTimeout(resolve, 20)));
const heading = () => screen.getByRole("heading", { level: 1 });

test("the sentence leads to what is left, and speaks of the areas of the period, not of the chosen pass", async () => {
  const near = area(1, "Musterberg", { lifts: figures(9, 12), pistes: figures(0, 0) });
  const passes = [pass("Other Pass", [2])];
  const found = (season: string) => Response.json(season ? [near, area(2, "Probehorn")] : [area(2, "Probehorn"), area(3, "Testalp")]);
  show(found, "/areas?season=this&pass=Other+Pass", 0, () => Response.json(totalsOf({ passes })));
  const link = await screen.findByRole("link", { name: "Only 3 left to ride in Musterberg this season" });
  expect(link.getAttribute("href")).toBe("/areas/1?season=this&show=left");
  expect(document.querySelector("[data-lead]")!.contains(link)).toBe(true);
  expect(names()).toEqual(["Probehorn"]);
});

test("from an old statistics address a note says where to look, and the address forgets it", async () => {
  const { router } = show(list(area(1, "Fictive Peak")), `${FROM}&season=this&sort=name&pass=Any&q=`);
  // The region is there before its text, so that the text is announced
  const region = note()!.querySelector("output")!;
  expect(region.textContent).toBe("");
  await noteSaid();
  expect(note()!.querySelector("output")).toBe(region);
  expect(screen.getByRole("link", { name: moved("moved.season") }).getAttribute("href")).toBe("/season");
  expect(within(note()!).getByRole("link", { name: moved("moved.most") }).getAttribute("href")).toBe("/areas/most-ridden");
  expect(router.state.location.search).toBe("?season=this&sort=name&pass=Any&q=");
  expect(router.state.historyAction).toBe("REPLACE");
  expect(document.activeElement).toBe(heading());
  // Between the opening sentence and what can be chosen
  expect(note()!.previousElementSibling?.querySelector("[data-lead]")).not.toBeNull();
});

test("the note is gone after Back, and after a reload", async () => {
  const { router } = show(list(area(1, "Fictive Peak")), FROM);
  await noteSaid();
  fireEvent.click(screen.getByRole("link", { name: moved("moved.season") }));
  await vi.waitFor(() => expect(router.state.location.pathname).toBe("/season"));
  await act(() => router.navigate(-1));
  await rowOf("Fictive Peak");
  await settled();
  expect(note()).toBeNull();
  const { search } = router.state.location;
  cleanup();
  show(list(area(1, "Fictive Peak")), `/areas${search}`);
  await rowOf("Fictive Peak");
  await settled();
  expect(note()).toBeNull();
});

test.each(["from=other", "from=", "from", "from=statistics&from=statistics", "from=statistics&from=", "from=Statistics"])(
  "?%s shows no note and is removed",
  async (marker) => {
    const { router } = show(list(area(1, "Fictive Peak")), `/areas?sort=name&${marker}&season=this`);
    await rowOf("Fictive Peak");
    await settled();
    expect(note()).toBeNull();
    expect(router.state.location.search).toBe("?sort=name&season=this");
  },
);

test("closed, it stays away on this device until a sign-out", async () => {
  show(list(area(1, "Fictive Peak")), FROM);
  await noteSaid();
  fireEvent.click(screen.getByRole("button", { name: moved("moved.close") }));
  expect(note()).toBeNull();
  expect(document.activeElement).toBe(heading());
  expect(localStorage.getItem("slopelog-statistics-note")).toBe("closed");
  cleanup();
  const { router } = show(list(area(1, "Fictive Peak")), FROM);
  await rowOf("Fictive Peak");
  await settled();
  expect(note()).toBeNull();
  expect(router.state.location.search).toBe("");
  cleanup();
  vi.stubGlobal("caches", { keys: async () => [], delete: async () => true });
  await wipe();
  show(list(area(1, "Fictive Peak")), FROM);
  await noteSaid();
});

test("without storage the note shows and closes", async () => {
  for (const method of ["getItem", "setItem"] as const) {
    vi.spyOn(Storage.prototype, method).mockImplementation(() => {
      throw new Error("no storage");
    });
  }
  show(list(area(1, "Fictive Peak")), FROM);
  await noteSaid();
  fireEvent.click(screen.getByRole("button", { name: moved("moved.close") }));
  expect(note()).toBeNull();
});

test("right after the note, a switch of season keeps the rows while it loads, and a pass can be chosen", async () => {
  const { promise, release } = held();
  const { router } = show((season) => (season ? promise : Response.json(ROWS)), `${FROM}&sort=name`, 0, byPeriod);
  await noteSaid();
  await rowOf("Able");
  choose("this");
  await settled();
  expect(names()).toEqual(["Able", "Bravo", "Charlie"]);
  expect(screen.queryByText(t("app.loading"))).toBeNull();
  release(Response.json(ROWS));
  await vi.waitFor(() => expect(cards()).toEqual(["Season Pass"]));
  fireEvent.click(card("Season Pass"));
  await vi.waitFor(() => expect(names()).toEqual(["Bravo"]));
  expect(router.state.location.search).toBe("?sort=name&season=this&pass=Season+Pass");
  // It is still there, and said nothing again
  expect(note()?.textContent).toBe(noteText);
});

test.each([
  ["without a ski day", list(), t("areas.empty")],
  ["after a failure", () => Response.json({}, { status: 400 }), t("app.error")],
  ["without a signal", () => Promise.reject(new ApiError(0, { code: "offline", message: "", fields: [] })), t("app.offline")],
] as const)("%s the note stands above the screen as it is", async (_name, answer, text) => {
  show(answer, FROM);
  await noteSaid();
  const below = await screen.findByText(text, { exact: false }, { timeout: 5000 });
  expect(note()!.compareDocumentPosition(below) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

const wideMain = () => document.querySelector("main")!.classList.contains("side:@container");

test("a season without areas keeps the width of all time, so the choice stays where it is", async () => {
  show((season) => Response.json(season ? [] : ROWS), "/areas", 0, whole);
  await rowOf("Able");
  expect(wideMain()).toBe(true);
  choose("this");
  await screen.findByText(t("areas.emptySeason"));
  expect(wideMain()).toBe(true);
});

test.each([
  ["without any area", list(), whole],
  ["without totals and passes, the list alone", list(...ROWS), () => Response.json(totalsOf())],
])("%s the page is one column of the usual width", async (_name, answer, totals) => {
  show(answer, "/areas", 0, totals);
  await vi.waitFor(() => expect(wideMain()).toBe(false));
});
