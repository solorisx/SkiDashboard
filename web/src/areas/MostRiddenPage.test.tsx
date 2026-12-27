import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { MostRidden } from "../api/areas";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { MostRiddenPage } from "./MostRiddenPage";

type Lift = MostRidden["lifts"]["items"][number];
type Piste = MostRidden["pistes"]["items"][number];

const peak = { id: 3, name: "Fictive Peak" };
const lift = (id: number, count: number, days = 2, change: Partial<Lift> = {}): Lift => ({
  id,
  name: `Lift ${id}`,
  type: "chair_lift",
  area: peak,
  gone: false,
  count,
  days,
  ...change,
});
const piste = (id: number, count: number, days = 2, change: Partial<Piste> = {}): Piste => ({
  id,
  name: `Run ${id}`,
  ref: null,
  difficulty: "easy",
  lon: 8,
  lat: 47,
  area: peak,
  gone: false,
  count,
  days,
  metres: count * 1000,
  ...change,
});
const most = (lifts: Lift[] = [], pistes: Piste[] = [], unnamed = { lifts: false, pistes: false }): MostRidden => ({
  lifts: { items: lifts, unnamed: unnamed.lifts },
  pistes: { items: pistes, unnamed: unnamed.pistes },
});
const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} };
const error = (status: number, code = "") => Response.json({ error: { code, message: "", fields: [] } }, { status });

function show(answer: (season: string) => Response | Promise<Response>, path = "/areas/most-ridden") {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname, searchParams } = new URL(request.url);
    if (pathname === "/api/v1/me") return Response.json(me);
    if (pathname === "/api/v1/seasons") return Response.json({ seasons: ["2024-2025", "2023-2024", "2019-2020"] });
    const season = searchParams.get("season") ?? "";
    asked.push(season);
    return answer(season);
  });
  const router = createMemoryRouter([{ path: "/areas/most-ridden", element: <MostRiddenPage /> }], { initialEntries: [path] });
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { asked, router };
}

const seasonSelect = () => screen.getByRole<HTMLSelectElement>("combobox", { name: t("season.period") });
/** A choice in the select: "" is all time, "this" the running season. */
const choose = (value: string) => fireEvent.change(seasonSelect(), { target: { value } });
const found = (body: MostRidden) => () => Response.json(body);
const lists = async () => {
  await screen.findByRole("heading", { level: 2, name: "Lifts" });
  return screen.getAllByRole("list");
};
const items = (list: HTMLElement) => within(list).getAllByRole("listitem");

afterEach(cleanup);

test("the first is large, the others have a place that equal counts share", async () => {
  show(found(most([lift(1, 128, 31), lift(2, 81, 24), lift(3, 81, 17), lift(4, 1, 1)], [piste(11, 1, 1)])));
  const [lifts, pistes] = await lists();
  expect(items(lifts!).map((item) => item.textContent)).toEqual([
    "Lift 1chairlift · Fictive Peak128 rides on 31 days",
    "2Lift 2chairlift, Fictive Peak81 rides24 days",
    "2Lift 3chairlift, Fictive Peak81 rides17 days",
    "4Lift 4chairlift, Fictive Peak1 ride1 day",
  ]);
  expect(items(pistes!)[0]!.textContent).toBe("Run 11blue piste · Fictive Peak1.0 km, 1 run on 1 day");
});

const far = (id: number, metres: number, runs: number) => piste(id, runs, 3, { metres });

test("pistes say how far and in how many runs, and have their places by the metres", async () => {
  show(found(most([], [far(11, 1_234_500, 21), far(12, 38_600, 64), far(13, 12_340, 9), far(14, 12_310, 9), far(15, 12_310, 2), far(16, 130, 1)])));
  await screen.findByRole("heading", { level: 2, name: "Pistes" });
  const [pistes] = screen.getAllByRole("list");
  // As the server sends them. Equal metres share a place, whatever the runs; the same "12.3 km" is not the same place
  expect(items(pistes!).map((item) => item.textContent)).toEqual([
    "Run 11blue piste · Fictive Peak1\u202f234.5 km, 21 runs on 3 days",
    "2Run 12blue piste, Fictive Peak38.6 km, 64 runs",
    "3Run 13blue piste, Fictive Peak12.3 km, 9 runs",
    "4Run 14blue piste, Fictive Peak12.3 km, 9 runs",
    "4Run 15blue piste, Fictive Peak12.3 km, 2 runs",
    "6Run 16blue piste, Fictive Peak0.1 km, 1 run",
  ]);
});

test("each leads to its own page, unless it is gone or in no area", async () => {
  show(
    found(
      most(
        [lift(1, 9), lift(2, 8, 2, { gone: true }), lift(3, 7, 2, { area: null }), lift(4, 6, 2, { gone: true, area: null })],
        [piste(11, 9), piste(12, 8, 2, { name: null, ref: "7a", gone: true }), piste(13, 7, 2, { ref: "A-12" })],
      ),
    ),
  );
  const [lifts, pistes] = await lists();
  expect(within(lifts!).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/areas/3/lifts/1"]);
  expect(items(lifts!)[1]!.textContent).toContain("Fictive Peak · no longer on the map");
  expect(items(lifts!)[2]!.textContent).not.toContain("Fictive Peak");
  expect(items(lifts!)[3]!.textContent).toContain("no longer on the map");
  expect(within(pistes!).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/areas/3/pistes/11", "/areas/3/pistes/13"]);
  expect(items(pistes!)[1]!.textContent).toContain("Piste 7a");
  expect(items(pistes!)[2]!.textContent).toContain("Fictive Peak · Piste A-12");
});

test("says when one without a name would have been listed, and when nothing is ridden", async () => {
  show(found(most([], [], { lifts: true, pistes: true })));
  await screen.findByText(t("most.noLifts"));
  expect(screen.getByText(t("most.noPistes"))).toBeDefined();
  expect(screen.getByText(t("most.unnamedLifts"))).toBeDefined();
  expect(screen.getByText(t("most.unnamedPistes"))).toBeDefined();
  expect(screen.queryByRole("list")).toBeNull();
});

test("says nothing about unnamed ones otherwise", async () => {
  show(found(most([lift(1, 2)])));
  await lists();
  expect(screen.queryByText(t("most.unnamedLifts"))).toBeNull();
  expect(screen.queryByText(t("most.unnamedPistes"))).toBeNull();
});

test("this season is its own list, kept in the address", async () => {
  const { asked, router } = show((season) => Response.json(most([lift(1, season ? 3 : 30)])));
  await lists();
  choose("this");
  await vi.waitFor(() => expect(document.body.textContent).toContain("3 rides on 2 days"));
  expect(router.state.location.search).toBe("?season=this");
  expect(asked).toEqual(["", "2025-2026"]);
});

test("an empty season says so", async () => {
  show(found(most()), "/areas/most-ridden?season=this");
  await screen.findByText(t("most.noLiftsSeason", { when: "this season" }));
  expect(screen.getByText(t("most.noPistesSeason", { when: "this season" }))).toBeDefined();
});

test("a plan without all time gets this season, without the choice", async () => {
  const { asked } = show((season) => (season ? Response.json(most([lift(1, 2)])) : error(403, "plan_limit")));
  await lists();
  expect(screen.getByText(t("area.planLimit"))).toBeDefined();
  expect(screen.queryByRole("combobox")).toBeNull();
  expect(asked).toEqual(["", "2025-2026"]);
});

test("loading, then a failure that can be tried again", async () => {
  let fail = true;
  show(() => (fail ? error(400) : Response.json(most([lift(1, 2)]))));
  expect(screen.getByRole("heading", { level: 1, name: "Most ridden" })).toBeDefined();
  expect(screen.getByRole("status").textContent).toBe(t("app.loading"));
  await screen.findByRole("alert");
  fail = false;
  fireEvent.click(screen.getByRole("button", { name: t("app.retry") }));
  await lists();
});

test("a past season is its own list, and its rows lead to the pages of that season", async () => {
  const { asked, router } = show((season) => Response.json(most([lift(1, season ? 3 : 30)], [piste(11, 2)])));
  await lists();
  await screen.findByRole("option", { name: "2024/25" });
  choose("2024-2025");
  await vi.waitFor(() => expect(document.body.textContent).toContain("3 rides on 2 days"));
  expect(router.state.location.search).toBe("?season=2024-2025");
  expect(asked).toEqual(["", "2024-2025"]);
  // Without the row of places
  expect(screen.getAllByRole("link").filter((a) => !a.closest("nav")).map((a) => a.getAttribute("href"))).toEqual([
    "/areas/3/lifts/1?season=2024-2025",
    "/areas/3/pistes/11?season=2024-2025",
  ]);
});

test("an empty past season says so", async () => {
  show(found(most()), "/areas/most-ridden?season=2024-2025");
  await screen.findByText("No lift rides in 2024/25.");
  expect(screen.getByText("No piste runs in 2024/25.")).toBeDefined();
  expect(seasonSelect().value).toBe("2024-2025");
});
