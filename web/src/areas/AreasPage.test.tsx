import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { Area } from "../api/areas";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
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

/** `answer` gets the season asked for, "" for all time. */
function show(
  answer: (season: string) => Response | Promise<Response>,
  path: string | { pathname: string; search?: string; state?: unknown }[] = "/areas",
  index = 0,
) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname, searchParams } = new URL(request.url);
    if (pathname === "/api/v1/me") return Response.json(me);
    const season = searchParams.get("season") ?? "";
    asked.push(season);
    return answer(season);
  });
  const router = createMemoryRouter([{ path: "/areas", element: <AreasPage /> }], {
    initialEntries: typeof path === "string" ? [path] : path,
    initialIndex: index,
  });
  const client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { asked, router, client };
}

const list = (...areas: Area[]) => () => Response.json(areas);
const names = () => [...document.querySelectorAll("li a > span:first-child > span:first-child > span:first-child")].map((e) => e.textContent);
const rowOf = async (name: string) => (await screen.findByText(name)).closest("a") as HTMLAnchorElement;
const headings = () => screen.queryAllByRole("heading", { level: 2 }).map((heading) => heading.textContent);
const order = () => screen.getByRole<HTMLSelectElement>("combobox", { name: t("areas.order") });
const pressed = () => screen.queryAllByRole("button", { pressed: true }).map((button) => button.textContent);

afterEach(cleanup);

test("a row says what is ridden, and opens the area's page", async () => {
  show(list(area(3, "Fictive Peak", { country: "CH", lifts: { ridden: 9, total: 15 }, pistes: { ridden: 12, total: 40 } })));
  const row = await rowOf("Fictive Peak");
  expect(row.getAttribute("href")).toBe("/areas/3");
  expect(row.textContent).toBe("Fictive PeakSwitzerland9 of 15 lifts · 12 of 40 pistesLast visit 10 Jan 2026");
  expect(parseFloat(row.querySelector<HTMLElement>("[data-bar] > span")!.style.width)).toBeCloseTo((21 / 55) * 100, 2);
  expect(row.querySelector("[data-bar]")?.getAttribute("aria-hidden")).toBe("true");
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
  expect(headings()).toEqual([t("areas.visited"), t("areas.onPassSeason")]);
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
  expect(pressed()).toEqual([t("areas.allTime")]);
  fireEvent.click(screen.getByRole("button", { name: t("areas.thisSeason") }));
  await vi.waitFor(() => expect(asked).toEqual(["", "2025-2026"]));
  expect(pressed()).toEqual([t("areas.thisSeason")]);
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
  expect(pressed()).toEqual([t("areas.thisSeason")]);
});

test.each(["/areas", "/areas?season=this"])("a plan without all time gets this season on %s, and never a switch", async (path) => {
  const { promise, release } = held();
  const { asked } = show((season) => (season ? Response.json([area(1, "Pass only", { last_visit: null, lifts: { ridden: 0, total: 1 }, pistes: { ridden: 0, total: 0 } })]) : promise), path);
  // While the plan is unknown there are no controls
  await vi.waitFor(() => expect(asked).toContain(""));
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.queryByRole("combobox")).toBeNull();
  release(planLimit());
  expect((await rowOf("Pass only")).textContent).toContain(t("areas.notVisitedSeason"));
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
const press = (name: "areas.allTime" | "areas.thisSeason" | "app.retry") => fireEvent.click(screen.getByRole("button", { name: t(name) }));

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
      press("areas.thisSeason");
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
      press("areas.thisSeason");
      await rowOf("Season row");
      press("areas.allTime");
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
      press("areas.thisSeason");
    },
  ],
  [
    "a switch and a change of the order",
    "this season",
    "All row",
    async () => {
      show(seasonHeld());
      await rowOf("All row");
      press("areas.thisSeason");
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
      press("areas.allTime");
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
  screen.getByRole("button", { name: t("areas.thisSeason") }).click();
  await vi.waitFor(() => expect(status.textContent).toBe("1 area this season"));
  screen.getByRole("button", { name: t("areas.allTime") }).click();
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
  expect(screen.getByRole("link", { name: t("days.import") }).getAttribute("href")).toBe("/activities/");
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
