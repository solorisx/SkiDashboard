import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { type PisteCheck, pisteCheckQuery } from "../api/days";
import { createQueryClient } from "../app/queryClient";
import { fixDay } from "../fix/fixtures";
import { t, tn } from "../messages/whyNot";
import type { CheckData } from "./drawCheck";
import { CheckPage } from "./CheckPage";
import { dayLines, eachReason, limits, manyPistes, piste, ridden, run, unnamedArea, way } from "./fixtures";

// The map has its own tests (drawCheck.test.ts, e2e)
type Props = { data: CheckData | undefined; chosen: number | undefined; onTap: (way: number) => void; onFail: (failed: boolean) => void };
const map = vi.hoisted(() => ({ props: undefined as unknown, fails: false, made: 0 }));
vi.mock("./CheckMap", async () => {
  const { useEffect } = await import("react");
  return {
    CheckMap: (props: Props) => {
      map.props = props;
      const { onFail } = props;
      useEffect(() => onFail(map.fails), [onFail]);
      useEffect(() => void (map.made += 1), []);
      return null;
    },
  };
});
const shownOnMap = () => map.props as Props;

type Answers = { check?: PisteCheck | number | (() => Promise<Response>); staff?: boolean; processed?: boolean; track?: boolean };
function show({ check = eachReason(), staff = true, processed = true, track = true }: Answers = {}) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    asked.push(pathname);
    if (pathname.endsWith("/me")) return Response.json({ id: 1, flags: { beta_tester: false, staff } });
    if (pathname.endsWith("/map")) return Response.json(track ? dayLines() : { track: [], lifts: [], pistes: [] });
    if (!pathname.endsWith("/piste-check")) return Response.json(fixDay({ processed }));
    if (typeof check === "function") return check();
    return typeof check === "number" ? Response.json({}, { status: check }) : Response.json(check);
  });
  const client = createQueryClient();
  const router = createMemoryRouter([{ path: "/days/:id/pistes", element: <CheckPage id={7} /> }], { initialEntries: ["/days/7/pistes"] });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { client, asked };
}

const card = async () => within(await vi.waitFor(() => document.querySelector<HTMLElement>("[data-card]") ?? Promise.reject(new Error("no card"))));
const cardText = () => document.querySelector("[data-card]")!.textContent;
const name = () => document.querySelector("[data-card] h2")?.textContent;
/** The rows of the page's two lists, without those of the card. */
const rows = () => [...document.querySelectorAll<HTMLElement>("section:not([data-card]) li button")];
const marked = () => rows().filter((row) => row.getAttribute("aria-current") === "true").map((row) => row.querySelector(".font-semibold")!.textContent);
const row = (text: string) => rows().find((one) => one.textContent.includes(text))!;
const type = (text: string) => fireEvent.change(screen.getByRole("searchbox"), { target: { value: text } });
const scroll = vi.fn<() => void>();

beforeEach(() => {
  map.fails = false;
  scroll.mockReset();
  vi.stubGlobal("scrollTo", scroll);
});
afterEach(cleanup);

test("opens with what was ridden and doesn't count; the heading keeps the focus", async () => {
  show();
  await card();
  expect(name()).toBe("Lower Meadow");
  expect(document.querySelector("[data-reason]")?.textContent).toBe("Not counted: you were on Glade beside it");
  expect([marked(), shownOnMap().chosen]).toEqual([["Lower Meadow"], 2]);
  expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: t("why.title") }));
  expect(screen.getByRole("link", { name: t("fix.back") }).getAttribute("href")).toBe("/days/7");
  // Filled and hollow in words, by the limit of the answer
  expect(screen.getByText("within 50 m of a run")).toBeDefined();
  expect(screen.getByText(t("why.far"))).toBeDefined();
});

/** What the card, the lists and the map show as chosen, and that the card has the focus. */
const same = (text: string, id: number) => {
  expect([name(), marked(), shownOnMap().chosen]).toEqual([text, [text], id]);
  expect(document.activeElement?.textContent).toBe(text);
};

test("a choice in the list or on the map: card, list and map show the same, and the card takes the focus", async () => {
  show();
  await card();
  fireEvent.click(row("Chamois Run"));
  same("Chamois Run", 1);
  expect(scroll).toHaveBeenCalledWith(0, 0);
  scroll.mockReset();
  act(() => shownOnMap().onTap(3));
  same("Glade", 3);
  expect(document.querySelector("[data-reason]")?.textContent).toBe("Counted: 100 % ridden, 80 % needed");
  // The map is in view already
  expect(scroll).not.toHaveBeenCalled();
});

test("the figures, the hint and the bar with its text", async () => {
  show();
  await card();
  fireEvent.click(row("Chamois Run"));
  expect(cardText()).toContain("red · 1.9 km · your run at 10:42");
  expect([...document.querySelectorAll("[data-card] dl > div")].map((line) => line.textContent)).toContain("Within 50 m of this run71 % needs 80 %");
  expect(document.querySelector("[data-hint]")?.textContent).toBe("Not a matter of distance: even within 100 m it is only 74 %.");
  expect(screen.getByText("Near a run, from the top: 0 % to 72 %")).toBeDefined();
  expect(document.querySelector<HTMLElement>("[data-bar] span")!.style.width).toBe("71.5%");
  expect(screen.queryByText(t("why.allRuns"))).toBeNull();
});

test("of two runs the bar says that it is of both", async () => {
  const both = ridden(1, 0, 0.6, "share", { together: 1, spans: [[0, 1]], runs: [run("share", { share: 0.6 }), run("share", { share: 0.4 })] });
  show({ check: { limits, pistes: [piste("Fictive Run", [both])] } });
  await card();
  expect(screen.getByText(t("why.allRuns"))).toBeDefined();
  expect(document.querySelector("[data-hint]")?.textContent).toBe(t("why.hint.together"));
});

/** The first list of the card. */
const parts = () => [...document.querySelectorAll<HTMLElement>("[data-card] ul:first-of-type button")];

test("a counted piste of 59 parts: three groups, what a rule missed first, and a tap chooses the part", async () => {
  show({ check: unnamedArea() });
  await card();
  const counted = row(t("day.unnamedPiste"));
  // Not those that were ridden but have no name, nor the areas
  expect(counted.textContent).toContain(tn("why.partsLeft", 4));
  fireEvent.click(counted);
  const groups = [...document.querySelectorAll("[data-card] h3")].map((one) => one.textContent);
  expect(groups).toEqual([`${t("why.partsNot")} 4`, `${t("why.unlisted")} 33`, `${t("why.partsCounted")} 6`]);
  expect(cardText()).toContain(tn("why.partsFar", 6));
  expect(cardText()).toContain(tn("why.areas", 10));
  expect(parts()).toHaveLength(4);
  // What tells the rows apart comes first, the missing name small
  expect(parts()[1]!.textContent).toMatch(/^\d+ m · \d\d:\d\dNo name on the map · 80 % needed79 %$/);
  const unlisted = [...document.querySelectorAll<HTMLElement>("[data-card] ul")[1]!.querySelectorAll("button")];
  expect(unlisted).toHaveLength(10);
  expect(unlisted.some((one) => /^\d+ m · \d\d:\d\dNo name and no number on the map100 %$/i.test(one.textContent))).toBe(true);
  fireEvent.click(unlisted.find((one) => one.textContent.includes("no name and no number"))!);
  expect(document.querySelector("[data-reason]")?.textContent).toBe("Ridden: 100 %. Not in the day's list, because it has no name and is short");
  fireEvent.click(parts()[2]!);
  expect(cardText()).toContain(t("why.partOf", { part: 3, count: 59 }));
  expect(cardText()).toContain(t("why.byAnother"));
  expect(cardText()).toContain("Not counted: 62 % ridden, 80 % needed");
  expect(parts()[2]!.getAttribute("aria-current")).toBe("true");
  expect(marked()).toEqual([t("day.unnamedPiste")]);
  // The links are those of the part, and nothing of the day goes along
  const id = 900_000 + shownOnMap().chosen!;
  const links = [t("why.osm"), t("why.edit")].map((text) => screen.getByRole("link", { name: `${text} ${t("osm.newTab")}` }));
  expect(links.map((link) => link.getAttribute("href"))).toEqual([`https://www.openstreetmap.org/way/${id}`, `https://www.openstreetmap.org/edit?way=${id}`]);
  for (const link of links) expect([link.getAttribute("rel"), link.getAttribute("target")]).toEqual(["noreferrer", "_blank"]);
  // One that lies far down the list, or in none, as a tap on the map can choose it
  act(() => shownOnMap().onTap(107));
  expect(cardText()).toContain("On the map: Valley Link");
  expect(document.querySelectorAll('[data-card] li [aria-current="true"]')).toHaveLength(1);
  act(() => shownOnMap().onTap(108));
  expect(cardText()).toContain(`Not counted: ${t("why.no_run")}`);
  // An area: the length of its outline says nothing
  act(() => shownOnMap().onTap(104));
  expect(cardText()).toContain(`Not checked: ${t("why.area")}`);
  expect(cardText()).not.toContain("2.4 km");
});

test("a piste of one way has no list of parts, and says its own name on the map", async () => {
  show();
  await card();
  expect(document.querySelectorAll("[data-card] ul")).toHaveLength(0);
  expect(cardText()).toContain(t("why.noName"));
  fireEvent.click(row("Chamois Run"));
  expect(cardText()).toContain("On the map: Chamois Run · 12");
});

const missed = () => rows().filter((one) => one.closest("section")!.querySelector("h2")!.textContent.startsWith(t("why.notCounted")));

test("a piste that was ridden but isn't listed stands in a list of its own, with what a rule missed of it", async () => {
  const ways = [ridden(1, 0, 1, "unnamed", { metres: 80 }), ridden(2, 0.001, 0.7, "share", { metres: 300 })];
  show({ check: { limits, pistes: [piste(null, ways, { reason: "unnamed" })] } });
  await card();
  const titles = [...document.querySelectorAll("section:not([data-card]) h2")].map((one) => one.textContent);
  expect(titles).toEqual([`${t("why.unlisted")} 1`]);
  expect(rows()[0]!.textContent).toContain(`380 m · ${t("why.unnamed")} · ${tn("why.partsLeft", 1)}`);
  // Not every piste counts
  expect(screen.queryByText(t("why.allCount"))).toBeNull();
});

test("a piste of areas only shows no length", async () => {
  const ring = [[8, 47], [8.01, 47], [8.01, 47.01], [8, 47]];
  const areas = [1, 2].map((id) => way(id, { metres: 13_200, coordinates: ring, runs: [run("area", { share: 0 })] }));
  show({ check: { limits, pistes: [piste("Fictive Area", areas, { reason: "area" })] } });
  await card();
  expect(document.body.textContent).not.toContain("km");
  // Both can be chosen
  expect(parts()).toHaveLength(2);
});

test("150 pistes: ten rows, then ten more with the focus on the first of them; the chosen one always shows", async () => {
  show({ check: manyPistes() });
  await card();
  expect(missed()).toHaveLength(10);
  fireEvent.click(screen.getAllByRole("button", { name: t("fix.showMore", { count: 10 }) })[0]!);
  expect(missed()).toHaveLength(20);
  expect(document.activeElement).toBe(missed()[10]);
  const shares = missed().map((one) => Number(/(\d+) %$/.exec(one.textContent)![1]));
  expect(shares).toEqual(shares.toSorted((a, b) => b - a));
  const last = manyPistes().pistes.filter(({ counted }) => !counted).toSorted((a, b) => a.ways[0]!.together - b.ways[0]!.together)[0]!;
  act(() => shownOnMap().onTap(last.ways[0]!.id));
  expect(missed()).toHaveLength(21);
  expect(missed()[20]!.getAttribute("aria-current")).toBe("true");
});

test("two pistes of one name are two rows, told apart by length and share", async () => {
  show({ check: { limits, pistes: [piste("Twin", [ridden(1, 0, 0.7, "share")]), piste("Twin", [ridden(2, 0, 0.3, "share", { metres: 640 })])] } });
  await card();
  expect(rows().map((one) => one.textContent)).toEqual(["redTwin1.9 km · 80 % needed70 %", "redTwin640 m · 80 % needed30 %"]);
  fireEvent.click(rows()[1]!);
  expect(shownOnMap().chosen).toBe(2);
});

const names = () => rows().map((one) => one.querySelector(".font-semibold")!.textContent);

test("one search over both lists, by name or number", async () => {
  show();
  await card();
  type("GLADE");
  expect(names()).toEqual(["Old Glade", "Glade"]);
  expect(document.querySelector("[data-found]")?.textContent).toBe(tn("fix.pisteFound", 2));
  type("12");
  expect(names()).toEqual(["Chamois Run"]);
  type("nowhere");
  expect(names()).toEqual([]);
  expect(document.querySelector("[data-found]")?.textContent).toBe(t("fix.pisteNoMatch"));
  // The card stays
  expect(name()).toBe("Lower Meadow");
});

test("a chosen piste that is gone after a refetch: the first one again", async () => {
  const { client } = show();
  await card();
  fireEvent.click(row("Chamois Run"));
  const { pistes } = eachReason();
  act(() => client.setQueryData(pisteCheckQuery(7).queryKey, { limits, pistes: pistes.slice(1) }));
  await vi.waitFor(() => expect(name()).toBe("Lower Meadow"));
  expect([marked(), shownOnMap().chosen]).toEqual([["Lower Meadow"], 2]);
});

test.each([
  ["a map that gave up before the answer gets another try with it", true, 1],
  ["a map that still waits is kept", false, 0],
])("%s", async (_, gaveUp, more) => {
  const answers: ((answer: Response) => void)[] = [];
  map.fails = gaveUp;
  show({ check: () => new Promise((resolve) => void answers.push(resolve)) });
  await screen.findByText(t("why.wait"));
  const before = map.made;
  map.fails = false;
  answers[0]!(Response.json(eachReason()));
  await card();
  expect(map.made).toBe(before + more);
  expect(screen.queryByText(t("map.failed"))).toBeNull();
});

test("without a map the card and the lists work", async () => {
  map.fails = true;
  show();
  await card();
  expect(screen.getByText(t("map.failed"))).toBeDefined();
  expect(screen.queryByText(t("why.track"))).toBeNull();
  fireEvent.click(row("Chamois Run"));
  expect(name()).toBe("Chamois Run");
});

test("not staff: as an address that isn't there, and nothing is asked for", async () => {
  const { asked } = show({ staff: false });
  await screen.findByRole("heading", { name: t("app.notFound") });
  expect(asked).toEqual(["/api/v1/me"]);
});

test("while it is worked out it says how long", async () => {
  show({ check: () => new Promise<Response>(() => {}) });
  expect(await screen.findByText(t("why.wait"))).toBeDefined();
});

test("a failure and no signal: another try brings it", async () => {
  let works = false;
  show({
    check: async () => {
      if (!works) throw new TypeError("Failed to fetch");
      return Response.json(eachReason());
    },
  });
  const again = await screen.findByRole("button", { name: t("app.retry") }, { timeout: 8000 });
  expect(screen.getByText(t("app.error"))).toBeDefined();
  works = true;
  fireEvent.click(again);
  await card();
}, 15_000);

test("a day still being analysed isn't checked", async () => {
  const { asked } = show({ processed: false });
  expect(await screen.findByText(t("why.processing"))).toBeDefined();
  expect(asked.some((path) => path.endsWith("/piste-check"))).toBe(false);
});

test.each([
  ["no track", false, "why.noTrack"],
  ["nothing nearby", true, "why.nothing"],
] as const)("%s", async (_, track, text) => {
  show({ check: { limits, pistes: [] }, track });
  expect(await screen.findByText(t(text))).toBeDefined();
  expect(document.querySelector("[data-card]")).toBeNull();
});

test("every piste counts", async () => {
  show({ check: { limits, pistes: eachReason().pistes.filter(({ counted }) => counted) } });
  await card();
  expect(name()).toBe("Glade");
  expect(screen.getByText(t("why.allCount"))).toBeDefined();
});

test("a way that no run was near, without any run on the day, has no figures", async () => {
  show({ check: { limits, pistes: [piste("Fictive Run", [way(1, { farthest: null })], { reason: "no_run" })] } });
  await card();
  expect(document.querySelectorAll("[data-card] dl > div")).toHaveLength(0);
  expect(screen.getByText(t("why.barNone"))).toBeDefined();
});
