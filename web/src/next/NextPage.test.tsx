import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { AreaMap, Next, Ridden } from "../api/areas";
import { createQueryClient } from "../app/queryClient";
import { areaMap, ridden } from "../areas/fixtures";
import { t } from "../messages";
import { NextPage } from "./NextPage";
import type { NextArea } from "./rank";

const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} };
const CARD = "Alpina Card";

const area = (id: number, name: string, lifts: [number, number], pistes: [number, number], change: Partial<NextArea> = {}): NextArea => ({
  id,
  name,
  lifts: { ridden: lifts[0], total: lifts[1] },
  pistes: { ridden: pistes[0], total: pistes[1] },
  last_visit: lifts[0] + pistes[0] ? "2026-01-10" : null,
  passes: [{ name: CARD, max_days: null }],
  ...change,
});

const HOHWALD = area(1, "Hohwald Arena", [9, 24], [20, 86]);
const BIRKEN = area(2, "Birkenspitz", [0, 14], [0, 60]);
const STARTED = area(3, "Seealp", [2, 4], [3, 6]);
const DONE = area(4, "Kleinfeld", [3, 3], [5, 5]);
const next = (areas: NextArea[] = [HOHWALD, BIRKEN, STARTED, DONE], change: Partial<Next> = {}): Next => ({
  on_pass: true,
  areas,
  upcoming: null,
  unmapped: 0,
  ...change,
});

const map = areaMap(
  [
    [1, "Gratbahn", "gondola"],
    [2, "Seeboden", "chair_lift"],
  ],
  [
    [10, 10, "Talabfahrt", "easy", { ref: "4" }],
    [11, 11, "Nordhang", "intermediate", { ref: "12" }],
  ],
);

/** A response that arrives when the test says so. */
function held() {
  const waiting: ((response: Response) => void)[] = [];
  const promise = new Promise<Response>((resolve) => waiting.push(resolve));
  return { promise, release: (response: Response) => waiting.forEach((resolve) => resolve(response)) };
}
const planLimit = () => Response.json({ error: { code: "plan_limit", message: "", fields: [] } }, { status: 403 });

type Answers = {
  next?: (date: string, season: string) => Response | Promise<Response>;
  map?: () => Response | Promise<Response>;
  ridden?: (season: string) => Response | Promise<Response>;
};

function show(path = "/next", answers: Answers = {}) {
  const asked: [string, string][] = [];
  const paths: string[] = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname, searchParams } = new URL(request.url);
    const season = searchParams.get("season") ?? "";
    paths.push(pathname + new URL(request.url).search);
    if (pathname === "/api/v1/me") return Response.json(me);
    if (pathname === "/api/v1/areas/next") {
      const date = searchParams.get("date")!;
      asked.push([date, season]);
      return (answers.next ?? (() => Response.json(next())))(date, season);
    }
    if (pathname.endsWith("/map")) return (answers.map ?? (() => Response.json(map satisfies AreaMap)))();
    return (answers.ridden ?? (() => Response.json(ridden() satisfies Ridden)))(season);
  });
  const router = createMemoryRouter(
    [
      { path: "/next", element: <NextPage /> },
      { path: "/areas/:id", element: <h1>{t("area.title")}</h1> },
    ],
    { initialEntries: [path] },
  );
  const client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { asked, paths, router };
}

// 23:30 in Zurich on 31 Dec 2025 is 22:30 UTC: tomorrow is the next year's first day either way
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(2025, 11, 31, 23, 30));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllEnvs();
});

const card = () =>
  vi.waitFor(() => {
    const found = document.querySelector<HTMLElement>("[data-card]");
    if (!found) throw new Error("no card yet");
    return found;
  });
const cardName = () => document.querySelector("[data-card] h2")?.textContent;
const rows = () => [...document.querySelectorAll("ol li")].map((row) => row.textContent);
const dayField = () => screen.getByLabelText<HTMLInputElement>(t("next.day"));
const button = (name: string) => screen.getByRole("button", { name });
const main = () => document.querySelector("main")!.textContent!;

test("asks for tomorrow by the phone's date", async () => {
  const { asked } = show();
  await card();
  expect(asked).toEqual([["2026-01-01", ""]]);
  expect(dayField().value).toBe("2026-01-01");
});

test("the first screen: the area, what is left, why, some of it by name, and the rows after it", async () => {
  show();
  const first = await card();
  expect(cardName()).toBe("Hohwald Arena");
  expect(first.textContent).toContain("81left to ride: 15 lifts, 66 pistes");
  expect(first.textContent).toContain("The most of the 3 areas with something left on your Alpina Card.");
  expect(first.textContent).toContain("9 of 24 lifts ridden");
  expect(first.querySelectorAll("[data-box='ridden']")).toHaveLength(9);
  expect(first.querySelectorAll("[data-box]")).toHaveLength(24);
  const see = within(first).getByRole("link", { name: "See all 81" });
  expect(see.getAttribute("href")).toBe("/areas/1");
  await within(first).findByText("Gratbahn");
  expect([...first.querySelectorAll("[data-lines] li")].map((line) => line.textContent)).toEqual([
    "gondola Gratbahn",
    "chairlift Seeboden",
    "4blue Talabfahrt",
    "12red Nordhang",
  ]);
  expect(rows()).toEqual(["2BirkenspitzNever visited74 left", "3SeealpLast visit 10 Jan 20265 left"]);
  expect(main()).toContain("1 area is all ridden.");
  expect(main()).toContain(t("next.notOpen"));
  expect(main()).not.toContain("nothing to count");
});

test.each([
  ["", "Most left", "Hohwald Arena", "The most of the 3 areas with something left on your Alpina Card.", ["Birkenspitz", "Seealp"]],
  ["?order=never", "Never visited", "Birkenspitz", "Never visited.", []],
  ["?order=nearly", "Nearly done", "Seealp", "Only 5 left: finish it.", ["Hohwald Arena"]],
  ["?order=nonsense", "Most left", "Hohwald Arena", "The most of the 3 areas with something left on your Alpina Card.", ["Birkenspitz", "Seealp"]],
])("in order %o card, reason and rows agree", async (query, chosen, first, reason, others) => {
  show(`/next${query}`);
  expect((await card()).textContent).toContain(reason);
  expect(cardName()).toBe(first);
  expect(button(chosen).getAttribute("aria-pressed")).toBe("true");
  expect(rows()).toHaveLength(others.length);
  others.forEach((name, i) => expect(rows()[i]).toContain(name));
});

test("never visited names the largest of several", async () => {
  show("/next?order=never", { next: () => Response.json(next([BIRKEN, area(5, "Small", [0, 2], [0, 2])])) });
  expect((await card()).textContent).toContain("Never visited, and the largest of 2.");
});

test("an order and a day go into the address, replaced, and the default order out of it", async () => {
  const { router, asked } = show();
  await card();
  fireEvent.click(button("Nearly done"));
  expect(router.state.location.search).toBe("?order=nearly");
  expect(router.state.historyAction).toBe("REPLACE");
  fireEvent.change(dayField(), { target: { value: "2026-02-07" } });
  await card();
  expect(router.state.location.search).toBe("?order=nearly&date=2026-02-07");
  expect(asked.at(-1)).toEqual(["2026-02-07", ""]);
  fireEvent.click(button("Most left"));
  expect(router.state.location.search).toBe("?date=2026-02-07");
  expect(dayField().value).toBe("2026-02-07");
});

test.each(["2026-02-30", "soon", "0026-01-01", ""])("the date %o in the address is tomorrow", async (date) => {
  const { asked } = show(`/next?date=${date}`);
  await card();
  expect(asked).toEqual([["2026-01-01", ""]]);
});

test("a half typed or emptied day asks for nothing, and leaving the field restores the day", async () => {
  const { asked } = show("/next?date=2026-02-07");
  await card();
  fireEvent.change(dayField(), { target: { value: "0002-03-01" } });
  expect(dayField().value).toBe("0002-03-01");
  fireEvent.change(dayField(), { target: { value: "" } });
  fireEvent.blur(dayField());
  expect(dayField().value).toBe("2026-02-07");
  expect(asked).toEqual([["2026-02-07", ""]]);
});

test("a slow answer for an earlier day never shows under a later one", async () => {
  const first = held();
  const second = held();
  show("/next?date=2026-02-07", { next: (date) => (date === "2026-02-07" ? first.promise : second.promise) });
  expect(await screen.findByText(t("app.loading"))).toBeDefined();
  fireEvent.change(dayField(), { target: { value: "2026-02-08" } });
  await act(async () => first.release(Response.json(next([HOHWALD]))));
  expect(cardName()).toBeUndefined();
  expect(screen.getByText(t("app.loading"))).toBeDefined();
  await act(async () => second.release(Response.json(next([BIRKEN]))));
  expect((await card()).textContent).toContain("Birkenspitz");
  expect(main()).not.toContain("Hohwald");
});

test("a failed request leaves the controls and offers another try", async () => {
  let fail = true;
  show("/next", { next: () => (fail ? Response.json({}, { status: 400 }) : Response.json(next())) });
  expect((await screen.findByRole("alert")).textContent).toContain(t("app.error"));
  expect(dayField()).toBeDefined();
  expect(button("Most left")).toBeDefined();
  fail = false;
  fireEvent.click(button(t("app.retry")));
  await card();
});

test("no pass that day: the areas known, a link to add a pass, and no never visited", async () => {
  const known = [area(1, "Hohwald Arena", [9, 24], [20, 86], { passes: [] })];
  show("/next?date=2026-01-10&order=never", { next: () => Response.json(next(known, { on_pass: false, unmapped: 1 })) });
  expect((await card()).textContent).toContain("The only area you know with something left.");
  expect(main()).toContain("No pass of yours is valid on 10 Jan 2026. These are areas you know.");
  expect(screen.getByRole("link", { name: t("next.addPass") }).getAttribute("href")).toBe("/passes/new");
  expect(screen.queryByRole("button", { name: "Never visited" })).toBeNull();
  expect(button("Most left").getAttribute("aria-pressed")).toBe("true");
  expect(main()).toContain("1 area you know has nothing to count here yet.");
});

test("several areas that are known, but have nothing to count", async () => {
  show("/next", { next: () => Response.json(next([HOHWALD], { on_pass: false, unmapped: 2 })) });
  await card();
  expect(main()).toContain("2 areas you know have nothing to count here yet.");
});

test("a later pass: says when it starts, and goes there", async () => {
  const { router, asked } = show("/next", {
    next: (date) =>
      Response.json(
        date < "2026-11-01" ? next([], { on_pass: false, upcoming: { name: CARD, valid_from: "2026-11-01" } }) : next(),
      ),
  });
  expect(await screen.findByText("Alpina Card starts on 1 Nov 2026.")).toBeDefined();
  expect(main()).not.toContain(t("next.areasKnown"));
  fireEvent.click(button("Go to 1 Nov 2026"));
  await card();
  expect(router.state.location.search).toBe("?date=2026-11-01");
  expect(asked.at(-1)).toEqual(["2026-11-01", ""]);
});

test("no pass and no days: what to do, with both links", async () => {
  show("/next", { next: () => Response.json(next([], { on_pass: false })) });
  expect(await screen.findByText(t("next.start"))).toBeDefined();
  expect(screen.getByRole("link", { name: t("next.addPass") }).getAttribute("href")).toBe("/passes/new");
  expect(screen.getByRole("link", { name: t("days.import") }).getAttribute("href")).toBe("/import");
  expect(main()).not.toContain(t("next.notOpen"));
});

test.each([
  ["all ridden", "", [DONE], t("next.allRidden")],
  ["all visited", "?order=never", [HOHWALD], t("next.noneNever")],
  ["none started", "?order=nearly", [BIRKEN], t("next.noneNearly")],
  ["all ridden, in another order", "?order=nearly", [DONE], t("next.allRidden")],
])("%s: says so", async (_, query, areas, text) => {
  show(`/next${query}`, { next: () => Response.json(next(areas)) });
  expect(await screen.findByText(text)).toBeDefined();
  expect(cardName()).toBeUndefined();
  // With nothing left anywhere there is nothing to order
  expect(screen.queryByRole("button", { name: "Most left" }) === null).toBe(areas[0] === DONE);
  // Not said twice
  expect(main()).not.toContain("is all ridden");
});

test("only areas with nothing to count: a card says so, once, without order buttons", async () => {
  show("/next", { next: () => Response.json(next([], { unmapped: 2 })) });
  const said = await screen.findByText("2 areas on your passes have nothing to count here yet.");
  expect(said.closest("[data-note]")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Most left" })).toBeNull();
  expect(dayField()).toBeDefined();
});

test("next to a ridden area, the others are not started", async () => {
  show("/next?order=nearly", { next: () => Response.json(next([DONE, BIRKEN])) });
  expect(await screen.findByText(t("next.noneNearlyOther"))).toBeDefined();
  expect(main()).toContain("1 area is all ridden.");
});

test.each([
  [10, "Only 10 left: finish it."],
  [11, "The closest to done."],
])("nearly done with %i left says %o", async (left, reason) => {
  show("/next?order=nearly", { next: () => Response.json(next([area(1, "Seealp", [20 - left, 20], [0, 0])])) });
  expect((await card()).textContent).toContain(reason);
});

test("tomorrow is that of the phone's zone, not of UTC", async () => {
  // 00:30 on 1 January in Zurich, still 31 December in UTC
  vi.stubEnv("TZ", "Europe/Zurich");
  vi.setSystemTime(new Date("2025-12-31T23:30:00Z"));
  const { asked } = show();
  await card();
  expect(asked).toEqual([["2026-01-02", ""]]);
});

test("another day doesn't keep the rows of the loaded one while it loads", async () => {
  const later = held();
  show("/next?date=2026-02-07", { next: (date) => (date === "2026-02-07" ? Response.json(next()) : later.promise) });
  await card();
  fireEvent.change(dayField(), { target: { value: "2026-02-08" } });
  await screen.findByText(t("app.loading"));
  expect(cardName()).toBeUndefined();
  expect(rows()).toEqual([]);
  // The buttons stay while loading
  expect(button("Most left")).toBeDefined();
});

test("under a plan limit: this season's figures, lines and links, and the sentence that says so", async () => {
  const { asked, paths } = show("/next", { next: (_, season) => (season ? Response.json(next()) : planLimit()) });
  const first = await card();
  expect(asked).toEqual([
    ["2026-01-01", ""],
    ["2026-01-01", "2025-2026"],
  ]);
  expect(main()).toContain(t("area.planLimit"));
  expect(button("Not this season")).toBeDefined();
  expect(screen.queryByRole("button", { name: "Never visited" })).toBeNull();
  expect(first.textContent).toContain("left to ride this season: 15 lifts");
  expect(within(first).getByRole("link", { name: "See all 81" }).getAttribute("href")).toBe("/areas/1?season=this");
  expect(rows()[0]).toContain(t("areas.notVisitedSeason"));
  await within(first).findByText("Gratbahn");
  expect(paths).toContain("/api/v1/areas/1/ridden?season=2025-2026");
  expect(paths).not.toContain("/api/v1/areas/1/ridden");
});

test("several passes: each row names its own, and the limit of days with it", async () => {
  const areas = [
    area(1, "Hohwald Arena", [9, 24], [20, 86], { passes: [{ name: CARD, max_days: 4 }] }),
    area(2, "Birkenspitz", [0, 14], [0, 60], { passes: [{ name: "Snow Pass", max_days: null }] }),
    area(3, "Seealp", [2, 4], [3, 6], { passes: [{ name: CARD, max_days: 1 }, { name: "Snow Pass", max_days: null }] }),
  ];
  show("/next", { next: () => Response.json(next(areas)) });
  const first = await card();
  expect(first.textContent).toContain("The most of the 3 areas with something left on your passes.");
  expect(first.textContent).toContain("Alpina Card, 4 days at most");
  expect(rows()[0]).toContain("Never visited · Snow Pass");
  expect(rows()[1]).toContain("Alpina Card, 1 day at most · Snow Pass");
});

test("one pass with a limit of days, and a pass of one area", async () => {
  const single = area(1, "Hohwald Arena", [9, 24], [20, 86], { passes: [{ name: "Hohwald Arena", max_days: 4 }] });
  show("/next", { next: () => Response.json(next([single])) });
  const first = await card();
  expect(first.textContent).toContain("The only area on your pass with something left.");
  expect(first.textContent).toContain("4 days at most on this pass");
});

test("room is kept while the lines load, and they are left out if that fails", async () => {
  const slow = held();
  show("/next", { map: () => slow.promise });
  const first = await card();
  expect(first.querySelector("[data-room]")?.children).toHaveLength(4);
  await act(async () => slow.release(Response.json({}, { status: 400 })));
  await vi.waitFor(() => expect(first.querySelector("[data-room]")).toBeNull());
  expect(first.querySelector("[data-lines]")).toBeNull();
  expect(within(first).getByRole("link", { name: "See all 81" })).toBeDefined();
});

test.each([1, 11, 12, 23, 150])("with %i areas: the card, ten rows, then all of them", async (count) => {
  const areas = Array.from({ length: count }, (_, i) => area(i + 1, `Area ${i + 1}`, [0, 200], [0, 0]));
  show("/next", { next: () => Response.json(next(areas)) });
  await card();
  expect(rows()).toHaveLength(Math.min(count - 1, 10));
  expect(screen.queryByRole("button", { name: /^Show all/ }) !== null).toBe(count > 11);
});

test.each([12, 23, 150])("with %i areas, Show all shows the rest and moves the focus there", async (count) => {
  const areas = Array.from({ length: count }, (_, i) => area(i + 1, `Area ${i + 1}`, [0, 200], [0, 0]));
  show("/next", { next: () => Response.json(next(areas)) });
  await card();
  fireEvent.click(button(`Show all ${count}`));
  await vi.waitFor(() => expect(rows()).toHaveLength(count - 1));
  // The focus goes to the first of the new rows
  expect(document.activeElement).toBe(document.querySelectorAll("ol li a")[10]);
});

test("an area without pistes has no pistes in its figure, and 200 lifts a box each", async () => {
  show("/next", { next: () => Response.json(next([area(1, "Lifts only", [50, 200], [0, 0])])) });
  const first = await card();
  expect(first.textContent).toContain("150left to ride: 150 lifts");
  expect(first.textContent).not.toContain("pistes");
  expect(first.querySelectorAll("[data-box]")).toHaveLength(200);
  expect(first.textContent).toContain("50 of 200 lifts ridden");
});

test("a choice is announced, the first load is not", async () => {
  show();
  await card();
  expect(document.querySelector("[data-count]")!.textContent).toBe("");
  fireEvent.click(button("Nearly done"));
  expect(document.querySelector("[data-count]")!.textContent).toBe("Seealp, 5 left to ride");
});

const fills = () => screen.getByRole("main").classList.contains("side:@container");
const beside = () => document.querySelector("section[data-card]")!.parentElement!.classList.contains("@min-[56rem]:grid");

test("two columns with a second area", async () => {
  show();
  // While loading already, so that the choice above keeps its width
  expect(fills()).toBe(true);
  await vi.waitFor(() => expect(beside()).toBe(true));
  expect(fills()).toBe(true);
});

test("one column with one area", async () => {
  show("/next", { next: () => Response.json(next([HOHWALD])) });
  await vi.waitFor(() => expect(fills()).toBe(false));
  expect(beside()).toBe(false);
});

test("an order that shows one area keeps the two columns", async () => {
  show("/next?order=never");
  await vi.waitFor(() => expect(beside()).toBe(true));
  expect(screen.queryByRole("heading", { level: 2, name: t("next.then") })).toBeNull();
  expect(fills()).toBe(true);
});
