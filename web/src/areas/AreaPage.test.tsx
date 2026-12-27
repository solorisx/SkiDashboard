import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { Profiler } from "react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { AreaMap, Ridden } from "../api/areas";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { AreaMap as TheMap, type Point } from "./AreaMap";
import { AreaPage } from "./AreaPage";
import { areaMap, ridden } from "./fixtures";

// The map has its own tests; here: what the page gives it and does with its answer
vi.mock("./AreaMap", () => ({ AreaMap: vi.fn<(props: Parameters<typeof TheMap>[0]) => null>(() => null) }));
const given = () => vi.mocked(TheMap).mock.lastCall![0];

const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} };
const error = (status: number, code = "x") => Response.json({ error: { code, message: "", fields: [] } }, { status });
const planLimit = () => error(403, "plan_limit");

// 5 lifts, one of them unnamed; 6 pistes of 7 ways and a connection
const MAP = areaMap(
  [
    [1, "Chair 10", "chair_lift"],
    [2, "Chair 2", "chair_lift"],
    [3, null, "chair_lift"],
    [4, "Cabin", "gondola"],
    [5, "Rope", "funicular"],
  ],
  [
    [11, 11, "Blue Run", "easy"],
    [12, 11, "Blue Run", "easy"],
    [13, 13, "Red Run", "intermediate", { ref: "A-12" }],
    [14, 14, null, "advanced", { ref: "4" }],
    [15, 15, null, "expert"],
    [16, 16, "Odd", "constructor"],
    [17, 17, null, "easy"],
    [18, 18, "Link", null, { counted: false }],
  ],
);
// All time: 2 lifts and 2 pistes. This season: 1 lift
const ALL = ridden({ 1: "2024-12-01", 4: "2025-01-02" }, { 11: "2025-02-03", 14: "2024-12-01" });
const SEASON = ridden({ 1: "2026-01-10" });

/** A response that arrives when the test says so. */
function held() {
  const waiting: ((response: Response) => void)[] = [];
  const promise = new Promise<Response>((resolve) => waiting.push(resolve));
  return { promise, release: (response: Response) => waiting.forEach((resolve) => resolve(response)) };
}

type Answers = {
  map?: () => Response | Promise<Response>;
  all?: () => Response | Promise<Response>;
  season?: () => Response | Promise<Response>;
};
const json = (body: AreaMap | Ridden) => () => Response.json(body);

function show(
  answers: Answers = {},
  path: string | { pathname: string; search?: string; state?: unknown }[] = "/areas/3",
  index = 0,
  rendered: () => void = () => {},
) {
  const asked: string[] = [];
  const { map = json(MAP), all = json(ALL), season = json(SEASON) } = answers;
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname, searchParams } = new URL(request.url);
    if (pathname === "/api/v1/me") return Response.json(me);
    if (pathname === "/api/v1/seasons") return Response.json({ seasons: ["2024-2025", "2023-2024", "2019-2020"] });
    const what = pathname.endsWith("/map") ? "map" : (searchParams.get("season") ?? "all");
    asked.push(what);
    return what === "map" ? map() : what === "all" ? all() : season();
  });
  const router = createMemoryRouter([{ path: "/areas/:id", element: <AreaPage /> }], {
    initialEntries: typeof path === "string" ? [path] : path,
    initialIndex: index,
  });
  const client = createQueryClient();
  const { container } = render(
    <QueryClientProvider client={client}>
      {/* Told of every render of anything on the page */}
      <Profiler id="page" onRender={rendered}>
        <RouterProvider router={router} />
      </Profiler>
    </QueryClientProvider>,
  );
  return { asked, router, client, container };
}

const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 20)));
const texts = (selector: string) => [...document.querySelectorAll(selector)].map((e) => e.textContent);
const titles = () => texts("h2:not(.sr-only)");
const rows = () => texts("li[data-row] > a > span:last-of-type > span:first-child");
const groups = () => texts("h3");
const listed = () => texts("main section:has(> h3)");
const pressed = () => screen.queryAllByRole("button", { pressed: true }).map((button) => button.textContent);
const select = () => screen.getByRole<HTMLSelectElement>("combobox", { name: t("area.show") });
const filter = (value: string) => fireEvent.change(select(), { target: { value } });
const seasonSelect = () => screen.getByRole<HTMLSelectElement>("combobox", { name: t("season.period") });
/** A choice in the select: "" is all time, "this" the running season. */
const choose = (value: string) => fireEvent.change(seasonSelect(), { target: { value } });
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const loaded = () => screen.findByRole("heading", { level: 1, name: "Fictive Peak" });

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

test("says how much is ridden, with a box per lift and a bar per grade", async () => {
  const { container, asked } = show();
  await loaded();
  expect(titles()).toEqual(["2 of 5 lifts ridden", "2 of 6 pistes ridden"]);
  expect(container.querySelectorAll("[data-box=ridden]")).toHaveLength(2);
  expect(container.querySelectorAll("[data-box=left]")).toHaveLength(3);
  expect(texts("li.col-span-3")).toEqual(["blue1 of 2 ridden", "red0 of 1 ridden", "black1 of 2 ridden", "No grade0 of 1 ridden"]);
  const widths = [...container.querySelectorAll<HTMLElement>("[data-grade]")].map((bar) => (bar.firstElementChild as HTMLElement | null)?.style.width);
  expect(widths).toEqual(["50%", undefined, "50%", undefined]);
  expect(container.querySelector("[data-box=new], .bg-new")).toBeNull();
  // Ridden has its own colour, not that of text or of a black piste
  for (const part of container.querySelectorAll("[data-box=ridden], [data-grade] > span")) expect(part.classList.contains("bg-ridden")).toBe(true);
  expect(document.title).toBe("Fictive Peak – Slopelog");
  expect(screen.getByText(t("day.osm"))).toBeDefined();
  expect(asked.toSorted()).toEqual(["all", "map"]);
});

test("the colours of the grades are those of the place", async () => {
  show({ map: json(areaMap([], [[1, 1, "Run", "easy"]], [-106, 39])) });
  await loaded();
  expect(groups()).toEqual(["Green pistes 1"]);
});

test("pistes called after a lift are listed under that with their length; the count is of the rest", async () => {
  const unnamed = { place: { kind: "from" as const, lift: "Sonnbahn" }, length: 2100 };
  show({ map: json(areaMap([], [[11, 11, null, "easy", unnamed], [12, 12, null, "easy", { length: 800 }]])), all: json(ridden({}, {})) });
  await loaded();
  expect(listed()).toEqual(["Blue pistes 2Piste from Sonnbahn2.1 km longand 1 without a name"]);
});

test("lists what is left, lifts by type and pistes by grade, by name inside, unnamed ones at the end", async () => {
  show();
  await loaded();
  expect(seasonSelect().value).toBe("");
  expect(pressed()).toEqual(["Left 7"]);
  expect(screen.getByRole("button", { name: "Ridden 4" })).toBeDefined();
  expect(listed()).toEqual([
    "Chairlifts 2Chair 2and 1 without a name",
    "Other lifts 1Rope",
    "Blue pistes 11 without a name",
    "Red pistes 1Red RunPiste A-12",
    "Black pistes 11 without a name",
    "Pistes without a grade 1Odd",
  ]);
  expect(screen.queryByText("Link")).toBeNull();
});

test("lists what is ridden with its first day, a piste of two ways once", async () => {
  show();
  await loaded();
  press("Ridden 4");
  await vi.waitFor(() => expect(groups()[0]).toBe("Gondolas 1"));
  expect(listed()).toEqual([
    "Gondolas 1CabinFirst ridden 2 Jan 2025",
    "Chairlifts 1Chair 10First ridden 1 Dec 2024",
    "Blue pistes 1Blue RunFirst ridden 3 Feb 2025",
    "Black pistes 14Piste 4First ridden 1 Dec 2024",
  ]);
});

test("a started piste stays in what is left, with how much of it was ridden, and isn't counted", async () => {
  const all = ridden({}, { 11: { share: 30, started: "2025-02-03" }, 13: { share: 50, started: "2025-02-03" } });
  const { container } = show({ all: json(all) });
  await loaded();
  expect(titles()).toEqual(["0 of 5 lifts ridden", "0 of 6 pistes ridden"]);
  expect(pressed()).toContain("Left 11");
  expect(listed()).toContain("Blue pistes 2Blue Run30 % riddenand 1 without a name");
  expect(listed()).toContain("Red pistes 1Red RunPiste A-12 · 50 % ridden");
  const bars = [...container.querySelectorAll<HTMLElement>("[data-share] > span")];
  expect(bars.every((bar) => bar.classList.contains("bg-ridden"))).toBe(true);
  expect(bars.map((bar) => bar.style.width)).toEqual(["30%", "50%"]);
});

test("under this season the figures, the list and the dates speak of the season", async () => {
  show({}, "/areas/3?season=this&show=ridden");
  await loaded();
  await screen.findByRole("button", { name: "Ridden 1" });
  expect(titles()).toEqual(["1 of 5 lifts ridden this season", "0 of 6 pistes ridden this season"]);
  expect(listed()).toEqual(["Chairlifts 1Chair 10First this season 10 Jan 2026"]);
});

test("numbers in names are ordered by their value", async () => {
  show({ all: json(ridden()) });
  await loaded();
  expect(rows().slice(0, 3)).toEqual(["Cabin", "Chair 2", "Chair 10"]);
});

test.each([
  ["lifts", "Left 3", ["Chairlifts 2", "Other lifts 1"]],
  ["pistes", "Left 4", ["Blue pistes 1", "Red pistes 1", "Black pistes 1", "Pistes without a grade 1"]],
  ["chair_lift", "Left 2", ["Chairlifts 2"]],
  ["black", "Left 1", ["Black pistes 1"]],
  ["", "Left 7", ["Chairlifts 2", "Other lifts 1", "Blue pistes 1", "Red pistes 1", "Black pistes 1", "Pistes without a grade 1"]],
])("the filter %o", async (kind, button, expected) => {
  const { router } = show({}, "/areas/3?kind=gondola");
  await loaded();
  filter(kind);
  await vi.waitFor(() => expect(groups()).toEqual(expected));
  expect(screen.getByRole("button", { name: button })).toBeDefined();
  expect(router.state.location.search).toBe(kind ? `?kind=${kind}` : "");
  // The figures are the area's, whatever is listed
  expect(titles()).toEqual(["2 of 5 lifts ridden", "2 of 6 pistes ridden"]);
});

test("the filter offers what the area has", async () => {
  show();
  await loaded();
  expect([...select().options].map((option) => option.textContent)).toEqual([
    "Everything",
    "Lifts",
    "Pistes",
    "Gondolas",
    "Chairlifts",
    "Other lifts",
    "Blue pistes",
    "Red pistes",
    "Black pistes",
    "Pistes without a grade",
  ]);
});

test.each(["constructor", "platter"])("a filter the area doesn't have (%s) is none", async (kind) => {
  show({}, `/areas/3?kind=${kind}`);
  await loaded();
  expect(select().value).toBe("");
  expect(screen.getByRole("button", { name: "Left 7" })).toBeDefined();
});

test.each([
  ["?kind=gondola", "Nothing left to ride under “Gondolas”."],
  ["?kind=red&show=ridden", "Nothing ridden under “Red pistes” yet."],
  ["?kind=gondola&season=this&show=ridden", "Nothing ridden under “Gondolas” this season."],
])("an empty list on %s names the filter", async (search, text) => {
  show({}, `/areas/3${search}`);
  await loaded();
  expect(await screen.findByText(text)).toBeDefined();
  expect(listed()).toEqual([]);
});

test.each([
  ["lifts", "Nothing left to ride under “Lifts” this season."],
  ["gondola", "Nothing left to ride under “Gondolas” this season."],
])("nothing left this season under %s", async (kind, text) => {
  const all5 = ridden({ 1: "2026-01-01", 2: "2026-01-01", 3: "2026-01-01", 4: "2026-01-01", 5: "2026-01-01" });
  show({ season: json(all5) }, `/areas/3?season=this&kind=${kind}`);
  expect(await screen.findByText(text)).toBeDefined();
});

test.each([
  ["", t("area.noneRidden")],
  ["&season=this", t("area.noneRiddenSeason", { when: "this season" })],
])("without a filter an empty list speaks of the area (%o)", async (season, text) => {
  show({ all: json(ridden()), season: json(ridden()) }, `/areas/3?show=ridden${season}`);
  expect(await screen.findByText(text)).toBeDefined();
});

test("with nothing ridden the list of it is empty", async () => {
  const { container } = show({ all: json(ridden()) }, "/areas/3?show=ridden");
  await loaded();
  expect(titles()).toEqual(["0 of 5 lifts ridden", "0 of 6 pistes ridden"]);
  expect(screen.getByText(t("area.noneRidden"))).toBeDefined();
  expect(pressed()).toContain("Ridden 0");
  expect(container.querySelectorAll("[data-box=left]")).toHaveLength(5);
});

test("with nothing left there is only what is ridden, whatever the address says", async () => {
  const map = areaMap([[1, "Chair", "chair_lift"]], [[2, 2, "Run", "easy"]]);
  show({ map: json(map), all: json(ridden({ 1: "2026-01-01" }, { 2: "2026-01-01" })) }, "/areas/3?show=left");
  await loaded();
  expect(titles()).toEqual(["1 of 1 lift ridden", "1 of 1 piste ridden", "Ridden 2All ridden"]);
  expect(screen.queryByRole("button", { name: /^(Left|Ridden)/ })).toBeNull();
  expect(rows()).toEqual(["Chair", "Run"]);
});

test.each([
  [areaMap([], [[2, 2, "Run", "easy"]]), t("area.noLifts"), "Lift types", "Lifts"],
  [areaMap([[1, "Chair", "chair_lift"]], []), t("area.noPistes"), "Grades", "Pistes"],
])("an area with one kind of line only: %#", async (map, text, group, option) => {
  show({ map: json(map), all: json(ridden()) });
  await loaded();
  expect(titles()).toContain(text);
  expect([...select().options].map((o) => o.textContent)).not.toContain(option);
  expect(select().querySelector(`optgroup[label="${group}"]`)).toBeNull();
});

test("an area with nothing mapped says so", async () => {
  show({ map: json(areaMap([], [])), all: json(ridden()) });
  await loaded();
  expect(screen.getByText(t("areas.nothingMapped"))).toBeDefined();
  expect(screen.queryByRole("combobox", { name: t("area.show") })).toBeNull();
});

test("each choice replaces the address and keeps the others", async () => {
  const { router, asked } = show();
  await loaded();
  press("Ridden 4");
  await vi.waitFor(() => expect(router.state.location.search).toBe("?show=ridden"));
  filter("chair_lift");
  await vi.waitFor(() => expect(router.state.location.search).toBe("?show=ridden&kind=chair_lift"));
  choose("this");
  await vi.waitFor(() => expect(router.state.location.search).toBe("?show=ridden&kind=chair_lift&season=this"));
  expect(router.state.historyAction).toBe("REPLACE");
  await vi.waitFor(() => expect(rows()).toEqual(["Chair 10"]));
  choose("");
  press(/^Left/);
  await vi.waitFor(() => expect(router.state.location.search).toBe("?kind=chair_lift"));
  expect(asked.toSorted()).toEqual(["2025-2026", "all", "map"]);
});

test("choices made before the address has followed are all kept", async () => {
  const { router } = show({ season: () => new Promise<Response>(() => {}) });
  await loaded();
  // In one go: nothing is drawn between them
  await act(async () => {
    choose("this");
    screen.getByRole("button", { name: /^Ridden/ }).click();
    filter("lifts");
  });
  await settle();
  expect(router.state.location.search).toBe("?season=this&show=ridden&kind=lifts");
  // The mark of the switch too: the figures of all time stay while the season loads
  expect(titles()[0]).toBe("2 of 5 lifts ridden");
});

test("a choice builds on the address shown, not on an earlier choice", async () => {
  const { router } = show();
  await loaded();
  filter("lifts");
  await vi.waitFor(() => expect(router.state.location.search).toBe("?kind=lifts"));
  await act(() => router.navigate("/areas/3?kind=gondola"));
  press(/^Ridden/);
  await vi.waitFor(() => expect(router.state.location.search).toBe("?kind=gondola&show=ridden"));
});

const announced = () => document.querySelector("[data-count]")?.textContent;

test("another area starts without the choice made on the one before", async () => {
  const { router } = show();
  await loaded();
  filter("lifts");
  await vi.waitFor(() => expect(announced()).toBe("3 left to ride, all time"));
  await act(() => router.navigate("/areas/4?kind=lifts"));
  await loaded();
  await settle();
  expect(announced()).toBe("");
});

test("with all time on the plan there is no word about it", async () => {
  show();
  await loaded();
  expect(screen.queryByText(t("area.planLimit"))).toBeNull();
});

test("the focus stays on the filter after a change", async () => {
  show();
  await loaded();
  select().focus();
  filter("lifts");
  await vi.waitFor(() => expect(groups()).toHaveLength(2));
  expect(document.activeElement).toBe(select());
});

test.each(["map", "all"] as const)("an area the app doesn't cover (404 of %s) says so and links only up", async (what) => {
  show({ [what]: () => error(404) });
  expect(await screen.findByRole("heading", { level: 1, name: t("area.title") })).toBeDefined();
  expect(screen.getByText(t("area.notCovered"))).toBeDefined();
  expect(screen.getAllByRole("link").map((found) => found.textContent)).toEqual([t("areas.title")]);
  expect(screen.queryByRole("button")).toBeNull();
});

test("an address that is no id is no page", () => {
  show({}, "/areas/x");
  expect(screen.getByRole("heading", { level: 1, name: t("app.notFound") })).toBeDefined();
});

test("loads until the map and the plan are known", async () => {
  const map = held();
  const all = held();
  const { asked } = show({ map: () => map.promise, all: () => all.promise });
  await vi.waitFor(() => expect(asked).toHaveLength(2));
  expect(screen.getByText(t("app.loading"))).toBeDefined();
  map.release(Response.json(MAP));
  await settle();
  // No switch that could go again
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.getByText(t("app.loading"))).toBeDefined();
  all.release(Response.json(ALL));
  await loaded();
});

test("a failed map says so, and can be asked again", async () => {
  let failing = true;
  show({ map: () => (failing ? error(400) : Response.json(MAP)) });
  expect((await screen.findByRole("alert")).textContent).toContain(t("app.error"));
  expect(screen.queryByText(/ridden/i)).toBeNull();
  failing = false;
  press(t("app.retry"));
  await loaded();
});

test("failed rides leave the name, and can be asked again", async () => {
  let failing = true;
  const { asked } = show({ all: () => (failing ? error(400) : Response.json(ALL)) });
  await loaded();
  expect(screen.getByRole("alert").textContent).toContain(t("app.error"));
  expect(screen.queryByText(/ridden/i)).toBeNull();
  failing = false;
  press(t("app.retry"));
  await vi.waitFor(() => expect(titles()).toHaveLength(2));
  expect(asked.filter((what) => what === "map")).toHaveLength(1);
});

test("a failed refetch keeps what is there", async () => {
  let failing = false;
  const { client, asked } = show({
    map: () => (failing ? error(404) : Response.json(MAP)),
    all: () => (failing ? error(400) : Response.json(ALL)),
  });
  await loaded();
  failing = true;
  await act(() => client.refetchQueries());
  await settle();
  expect(asked).toHaveLength(4);
  expect(titles()).toHaveLength(2);
  expect(screen.queryByRole("alert")).toBeNull();
});

test.each(["/areas/3", "/areas/3?season=this", "/areas/3?season=2024-2025"])("a plan without all time gets this season on %s, and no select", async (path) => {
  show({ all: planLimit }, path);
  await loaded();
  await vi.waitFor(() => expect(titles()[0]).toBe("1 of 5 lifts ridden this season"));
  expect(screen.queryByRole("combobox", { name: t("season.period") })).toBeNull();
  expect(screen.getByRole("heading", { level: 1 }).nextElementSibling?.textContent).toBe(t("area.planLimit"));
  press("Ridden 1");
  await vi.waitFor(() => expect(rows()).toEqual(["Chair 10"]));
});

/*
 * The figures of the other period may stand in only right after a switch on this page, with their own words.
 * In each case the request of the period asked for is held.
 */
const THIS = { pathname: "/areas/3", search: "?season=this", state: { switched: true } };
const ALL_TIME = { pathname: "/areas/3", state: { switched: true } };
const never = () => new Promise<Response>(() => {});

test.each([
  ["a load of this season", { season: never }, ["/areas/3?season=this"]],
  ["a reload of this season", { season: never }, [THIS]],
  ["a load of all time", { all: never }, ["/areas/3"]],
])("%s shows no figures of another period", async (_name, answers, path) => {
  const { asked } = show(answers as Answers, path as unknown as string);
  await vi.waitFor(() => expect(asked).toContain("map"));
  await settle();
  expect(titles()).toEqual([]);
  expect(rows()).toEqual([]);
});

test.each([
  ["Back", [THIS, ALL_TIME], 1, -1],
  ["Forward", [ALL_TIME, THIS], 0, 1],
])("%s to this season shows no figures of all time", async (_name, entries, index, by) => {
  const { router } = show({ season: never }, entries, index);
  await loaded();
  await act(() => router.navigate(by));
  await settle();
  expect(router.state.location.search).toBe("?season=this");
  expect(titles()).toEqual([]);
});

test("a retry of this season shows no figures of all time", async () => {
  let tries = 0;
  show({ season: () => (++tries === 1 ? error(400) : never()) });
  await loaded();
  choose("this");
  await screen.findByRole("alert");
  expect(titles()).toEqual([]);
  press(t("app.retry"));
  await settle();
  expect(titles()).toEqual([]);
  expect(screen.getByText(t("app.loading"))).toBeDefined();
});

test("after a switch the old figures stay, in their own words, until the new ones are there", async () => {
  const season = held();
  show({ season: () => season.promise });
  await loaded();
  choose("this");
  await settle();
  expect(seasonSelect().value).toBe("this");
  expect(titles()[0]).toBe("2 of 5 lifts ridden");
  filter("lifts");
  await settle();
  expect(titles()[0]).toBe("2 of 5 lifts ridden");
  season.release(Response.json(SEASON));
  await vi.waitFor(() => expect(titles()[0]).toBe("1 of 5 lifts ridden this season"));
});

const click = (name: string | RegExp) => () => screen.getByRole("button", { name }).click();

test("each choice is announced once, and nothing outdated", async () => {
  show();
  await loaded();
  const status = document.querySelector("[data-count]") as HTMLOutputElement;
  expect(status.textContent).toBe("");
  const said: string[] = [];
  const observer = new MutationObserver(() => said.push(status.textContent ?? ""));
  // Without act, which would draw both changes of a choice at once; a browser draws them one by one
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", false);
  observer.observe(status, { childList: true, characterData: true, subtree: true });
  const next = async (make: () => void, text: string) => {
    make();
    await vi.waitFor(() => expect(status.textContent).toBe(text));
  };
  await next(() => choose("this"), "10 left to ride this season");
  await next(() => choose(""), "7 left to ride, all time");
  await next(click(/^Ridden/), "4 ridden, all time");
  await next(() => filter("lifts"), "2 ridden, all time");
  await next(() => choose("this"), "1 ridden this season");
  observer.disconnect();
  vi.unstubAllGlobals();
  expect(said.filter(Boolean)).toEqual([
    "10 left to ride this season",
    "7 left to ride, all time",
    "4 ridden, all time",
    "2 ridden, all time",
    "1 ridden this season",
  ]);
});

test("each row is one link to the page of its lift or piste, a piste of two ways by its id", async () => {
  show();
  await loaded();
  press("Ridden 4");
  await vi.waitFor(() => expect(groups()[0]).toBe("Gondolas 1"));
  const links = [...document.querySelectorAll("li[data-row]")].map((row) => [...row.children].map((a) => a.getAttribute("href")));
  expect(links).toEqual([["/areas/3/lifts/4"], ["/areas/3/lifts/1"], ["/areas/3/pistes/11"], ["/areas/3/pistes/14"]]);
  // The link's name is what the row says
  expect(screen.getByRole("link", { name: /^Cabin\s*First ridden 2 Jan 2025$/ })).toBeDefined();
});

const row = (name: RegExp) => screen.getByRole("link", { name });
/** What the page gives the map to light. */
const lit = vi.fn<Point>();
/** Where the map stands beside the list, or not; which element shows the keyboard's focus. */
function pointing({ beside = true, visible = true } = {}) {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: beside && query === "(width >= 1100px)", addEventListener() {}, removeEventListener() {} }));
  vi.restoreAllMocks();
  const matches = Element.prototype.matches;
  vi.spyOn(Element.prototype, "matches").mockImplementation(function (this: Element, selector: string) {
    return selector === ":focus-visible" ? visible && this === document.activeElement : matches.call(this, selector);
  });
  (given().ref as { current: Point | null }).current = lit;
  lit.mockReset();
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
}
const rest = () => act(() => vi.advanceTimersByTime(50));
const over = (element: Element, pointerType = "mouse") => fireEvent.pointerOver(element, { pointerType });
const out = (pointerType = "mouse") => fireEvent.pointerOut(document.querySelector("li[data-line]")!.closest("ul")!, { pointerType, relatedTarget: document.body });

test("a mouse or pen resting on a row lights its line after 50 ms; the list's other parts and leaving it put it out", async () => {
  show();
  await loaded();
  pointing();
  over(row(/^Chair 2/).querySelector("span")!);
  act(() => vi.advanceTimersByTime(49));
  over(row(/^Rope/), "pen");
  expect(lit).not.toHaveBeenCalled();
  await rest();
  expect(lit.mock.calls).toEqual([["lift-5"]]);
  over(document.querySelector("h3")!);
  expect(lit).toHaveBeenLastCalledWith(null);
  over(row(/Red Run/));
  await rest();
  expect(lit).toHaveBeenLastCalledWith("piste-13");
  out();
  expect(lit).toHaveBeenLastCalledWith(null);
  // A row left before the 50 ms are over lights nothing
  lit.mockReset();
  over(row(/^Chair 2/));
  out();
  await rest();
  expect(lit.mock.calls).toEqual([[null]]);
});

test("a finger lights nothing, and nothing lights where the map doesn't stand beside the list", async () => {
  show();
  await loaded();
  pointing();
  over(row(/^Chair 2/), "touch");
  out("touch");
  await rest();
  expect(lit).not.toHaveBeenCalled();
  pointing({ beside: false });
  over(row(/^Chair 2/));
  await rest();
  act(() => row(/^Rope/).focus());
  expect(lit.mock.calls.flat().filter(Boolean)).toEqual([]);
});

test("the keyboard's focus lights at once, the last of focus and mouse counts, and the focus comes back", async () => {
  show();
  await loaded();
  pointing();
  act(() => row(/^Chair 2/).focus());
  expect(lit).toHaveBeenLastCalledWith("lift-2");
  act(() => row(/^Rope/).focus());
  expect(lit).toHaveBeenLastCalledWith("lift-5");
  over(row(/Red Run/));
  await rest();
  expect(lit).toHaveBeenLastCalledWith("piste-13");
  out();
  expect(lit).toHaveBeenLastCalledWith("lift-5");
  act(() => select().focus());
  expect(lit).toHaveBeenLastCalledWith(null);
});

test("the line goes dark when the keyboard leaves the row, also for nothing that could take the focus", async () => {
  show();
  await loaded();
  pointing();
  act(() => row(/^Chair 2/).focus());
  expect(lit).toHaveBeenLastCalledWith("lift-2");
  // No focus event follows: only the blur can put it out
  act(() => row(/^Chair 2/).blur());
  expect(lit).toHaveBeenLastCalledWith(null);
});

test("a list of hundreds renders no row for the light, and only the rows rested on are lit", async () => {
  const ids = Array.from({ length: 800 }, (_, i) => i + 100);
  const rendered = vi.fn<() => void>();
  show({ map: json(areaMap([[1, "Chair", "chair_lift"]], ids.map((id) => [id, id, `Run ${id}`, "easy"]))), all: json(ridden({}, {})) }, undefined, undefined, rendered);
  await loaded();
  await settle();
  pointing();
  rendered.mockReset();
  const many = [...document.querySelectorAll("li[data-line]")].slice(0, 50);
  expect(many).toHaveLength(50);
  for (const item of many) {
    over(item.firstElementChild!);
    act(() => vi.advanceTimersByTime(10));
  }
  await rest();
  expect(lit.mock.calls).toEqual([["piste-148"]]);
  expect(rendered).not.toHaveBeenCalled();
});

test("a focus that doesn't show, as after a tap, lights nothing", async () => {
  show();
  await loaded();
  pointing({ visible: false });
  act(() => row(/^Chair 2/).focus());
  expect(lit.mock.calls.flat().filter(Boolean)).toEqual([]);
});

const matching = () => [...given().data!.matching].toSorted();

test("the map gets every line, with those of the filter told apart, and the chosen period", async () => {
  const { router } = show();
  await screen.findByRole("heading", { level: 1 });
  await settle();
  expect(matching()).toHaveLength(given().data!.lines.length);
  expect(given().period).toBe("");
  await act(() => router.navigate("/areas/3?kind=gondola&show=ridden"));
  // Left or ridden is a choice of the list only
  expect(matching()).toEqual(["lift-4"]);
  await act(() => router.navigate("/areas/3?season=this&kind=lifts"));
  await settle();
  expect(matching()).toEqual(["lift-1", "lift-2", "lift-3", "lift-4", "lift-5"]);
  expect(given().period).toBe("this");
});

test("a legend stands under the map, and without a map one sentence stands there instead", async () => {
  show();
  await screen.findByRole("heading", { level: 1 });
  await settle();
  expect(screen.getByText(t("map.ridden"))).toBeDefined();
  expect(screen.getByText(t("map.left"))).toBeDefined();
  expect(screen.queryByText(t("map.failed"))).toBeNull();
  await act(async () => given().onFail(true));
  expect(screen.getByText(t("map.failed"))).toBeDefined();
  expect(screen.queryByText(t("map.left"))).toBeNull();
  // The page is all there
  expect(titles().length).toBeGreaterThan(0);
});

test("an area with nothing mapped has no legend", async () => {
  show({ map: json(areaMap([], [])), all: json(ridden()) });
  await screen.findByText(t("areas.nothingMapped"));
  expect(screen.queryByText(t("map.left"))).toBeNull();
});

test("only a row that isn't ridden shows how far it got", async () => {
  const all = ridden({}, { 11: { share: 80, started: "2025-02-03", first: "2025-02-07" } });
  const { container } = show({ all: json(all) }, "/areas/3?show=ridden");
  await screen.findByRole("heading", { level: 1 });
  await settle();
  expect(rows()).toEqual(["Blue Run"]);
  expect(container.querySelector("[data-share]")).toBeNull();
});

test("a season that fails after the map was drawn keeps the map, and the page says what failed", async () => {
  show({ season: () => error(400) });
  await screen.findByRole("heading", { level: 1 });
  await settle();
  expect(given().queries).toHaveLength(1);
  choose("this");
  await screen.findByRole("alert");
  // The map gets no new data and no failed request: it stays as it was
  expect(given().queries).toHaveLength(1);
  expect(given().data).toBeUndefined();
  expect(screen.getByText(t("map.left"))).toBeDefined();
});

test("until the map was drawn, a failed request for the rides counts for it", async () => {
  show({ all: () => error(400) });
  await screen.findByRole("alert");
  expect(given().queries).toHaveLength(2);
});

const osmLinks = () =>
  screen
    .queryAllByRole("link")
    .map((a) => a.getAttribute("href")!)
    .filter((href) => href.startsWith("https://www.openstreetmap.org/"));

test("something missing: a note at the middle of the area, once the list is there, and also when the rides fail", async () => {
  // Under a plan limit the page is up while this season's rides are still on their way
  const season = held();
  show({ all: planLimit, season: () => season.promise });
  await screen.findByRole("heading", { level: 1 });
  await settle();
  expect(osmLinks()).toEqual([]);
  season.release(Response.json(SEASON));
  await screen.findByText(t("osm.missing"));
  expect(osmLinks()).toEqual(["https://www.openstreetmap.org/note/new#map=14/47.05000/8.10000"]);
  cleanup();
  show({ all: () => error(400) });
  await screen.findByText(t("osm.missing"));
  expect(screen.getByRole("button", { name: t("app.retry") })).toBeDefined();
  expect(osmLinks()).toHaveLength(1);
});

test("an area that isn't covered has no block", async () => {
  show({ map: () => error(404) });
  await screen.findByRole("heading", { name: t("area.title") });
  expect(osmLinks()).toEqual([]);
});

test("says the share of the piste length under the count of pistes", async () => {
  show({ all: json({ ...ALL, piste_share: 58 }) });
  await loaded();
  const heading = screen.getByRole("heading", { name: "2 of 6 pistes ridden" });
  expect(heading.nextElementSibling?.textContent).toBe("58 % of the piste length");
});

test.each([null, undefined])("a share of %s says nothing about the length", async (piste_share) => {
  show({ all: json({ days: 0, lifts: ALL.lifts, pistes: ALL.pistes, excluded_lift_types: [], ...(piste_share === null && { piste_share }) }) });
  await loaded();
  expect(document.body.textContent).not.toContain("piste length");
});

const PAST = "/areas/3?season=2024-2025";
const legend = () => screen.queryByText(t("map.notRidden"));
/** All the page says, without the choices of the selects */
const said = () => {
  const main = document.querySelector("main")!.cloneNode(true) as HTMLElement;
  main.querySelectorAll("select").forEach((element) => element.remove());
  return main.textContent!;
};

test("a season that is over opens on what was ridden, and speaks of it", async () => {
  const { asked, router } = show({}, PAST);
  await loaded();
  await vi.waitFor(() => expect(titles()[0]).toBe("1 of 5 lifts ridden in 2024/25"));
  expect(asked.toSorted()).toEqual(["2024-2025", "all", "map"]);
  expect(seasonSelect().value).toBe("2024-2025");
  expect(pressed()).toEqual(["Ridden 1"]);
  expect(listed()).toEqual(["Chairlifts 1Chair 10First in 2024/25 on 10 Jan 2026"]);
  expect(legend()).not.toBeNull();
  expect(screen.queryByText(t("map.left"))).toBeNull();
  expect(given().period).toBe("2024-2025");
  expect(said()).not.toContain("this season");

  press(/^Left/);
  await vi.waitFor(() => expect(router.state.location.search).toBe("?season=2024-2025&show=left"));
  expect(pressed()).toEqual(["Left 10"]);
  await vi.waitFor(() => expect(announced()).toBe("10 not ridden in 2024/25"));
  press(/^Ridden/);
  await vi.waitFor(() => expect(router.state.location.search).toBe("?season=2024-2025"));
});

test("what is left can be chosen in a past season and is there after a reload", async () => {
  show({}, `${PAST}&show=left`);
  await loaded();
  await vi.waitFor(() => expect(pressed()).toEqual(["Left 10"]));
});

test("all time and this season still open on what is left", async () => {
  show({}, "/areas/3?season=this");
  await loaded();
  await vi.waitFor(() => expect(pressed()).toEqual(["Left 10"]));
  expect(legend()).toBeNull();
});

test.each([
  ["", "Nothing ridden here in 2024/25."],
  ["&kind=gondola", "Nothing ridden under “Gondolas” in 2024/25."],
])("a season without a day there says so%s", async (query, text) => {
  show({ season: json(ridden()) }, PAST + query);
  expect(await screen.findByText(text)).toBeDefined();
});

test.each([
  ["lifts", "Everything under “Lifts” was ridden in 2024/25."],
  ["gondola", "Everything under “Gondolas” was ridden in 2024/25."],
])("nothing was left in a past season under %s", async (kind, text) => {
  const lifts = ridden({ 1: "2025-01-10", 2: "2025-01-10", 3: "2025-01-10", 4: "2025-01-10", 5: "2025-01-10" });
  show({ season: json(lifts) }, `${PAST}&kind=${kind}&show=left`);
  expect(await screen.findByText(text)).toBeDefined();
});

test.each(["2024-2025", "this"])("the rows of %s lead to the lines' pages of the same season", async (season) => {
  show({}, `/areas/3?season=${season}&show=ridden`);
  await loaded();
  await vi.waitFor(() => expect(groups()).toEqual(["Chairlifts 1"]));
  expect(document.querySelector("li[data-row] a")?.getAttribute("href")).toBe(`/areas/3/lifts/1?season=${season}`);
});

/** The first thing in the page that the Tab key reaches. */
const firstControl = () => document.querySelector("main a[href], main button, main input, main select");

test("the link to the areas is the first control of the page, and the heading has the focus", async () => {
  show();
  await loaded();
  expect(firstControl()).toBe(screen.getByRole("link", { name: t("areas.title") }));
  expect(firstControl()!.getAttribute("href")).toBe("/areas");
  expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1 }));
});

test("a failed page has the link to the areas", async () => {
  show({ map: () => error(400) });
  await screen.findByRole("alert");
  expect(firstControl()).toBe(screen.getByRole("link", { name: t("areas.title") }));
});

const daysRow = () => document.querySelector("a[data-days]");

test("leads to the ski days of the area, in the period that is shown", async () => {
  show({ all: json(ridden({ 1: "2024-12-01" }, {}, [], null, 12)), season: json(ridden({ 1: "2026-01-10" }, {}, [], null, 1)) });
  await loaded();
  expect(daysRow()!.textContent).toBe("12 ski days here");
  expect(daysRow()!.getAttribute("href")).toBe("/areas/3/days");
  choose("this");
  await settle();
  expect(daysRow()!.textContent).toBe("1 ski day here this season");
  expect(daysRow()!.getAttribute("href")).toBe("/areas/3/days?season=this");
  choose("2024-2025");
  await settle();
  expect(daysRow()!.textContent).toBe("1 ski day here in 2024/25");
  expect(daysRow()!.getAttribute("href")).toBe("/areas/3/days?season=2024-2025");
});

test("no row without a ski day, also with an answer from before the field", async () => {
  const older: Partial<Ridden> = ridden();
  delete older.days;
  show({ all: json(older as Ridden), season: json(ridden()) });
  await loaded();
  expect(daysRow()).toBeNull();
  choose("this");
  await settle();
  expect(daysRow()).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a limited plan's row is that of this season, without one in the address", async () => {
  show({ all: planLimit, season: json(ridden({}, {}, [], null, 3)) });
  await loaded();
  await settle();
  expect(daysRow()!.textContent).toBe("3 ski days here this season");
  expect(daysRow()!.getAttribute("href")).toBe("/areas/3/days");
});
