import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { type Area, searched } from "../api/areas";
import { createQueryClient } from "../app/queryClient";
import { t, tn } from "../messages";
import { AreasPage } from "./AreasPage";

const area = (id: number, name: string, change: Partial<Area> = {}): Area => ({
  id,
  name,
  country: null,
  lifts: { ridden: 0, total: 4 },
  pistes: { ridden: 0, total: 4 },
  last_visit: null,
  on_pass: false,
  ...change,
});
const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} };
const mine = area(1, "Home Hill", { last_visit: "2026-01-10", lifts: { ridden: 2, total: 4 } });
const error = (status: number, code = "") => Response.json({ error: { code, message: "", fields: [] } }, { status });

type Ask = { q: string; season: string };

/** `find` answers a search; the list without `q` is `mine`. */
function show(find: (ask: Ask) => Response | Promise<Response>, path = "/areas", limited = false) {
  const asked: Ask[] = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname, searchParams } = new URL(request.url);
    if (pathname === "/api/v1/me") return Response.json(me);
    if (pathname === "/api/v1/seasons") return Response.json({ seasons: [] });
    const q = searchParams.get("q");
    const season = searchParams.get("season") ?? "";
    if (q === null) {
      if (limited && !season) return error(403, "plan_limit");
      if (pathname === "/api/v1/areas/totals") return Response.json({ lifts: mine.lifts, pistes: mine.pistes, passes: [] });
      return Response.json([mine]);
    }
    asked.push({ q, season });
    return find({ q, season });
  });
  const router = createMemoryRouter(
    [
      { path: "/areas", element: <AreasPage /> },
      { path: "/before", element: null },
    ],
    { initialEntries: ["/before", path], initialIndex: 1 },
  );
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { asked, router };
}

const many = (count: number) => Array.from({ length: count }, (_, i) => area(i + 1, `Peak ${i + 1}`));
const hits = (...areas: Area[]) => () => Response.json(areas);
const field = () => screen.getByRole<HTMLInputElement>("searchbox", { name: t("search.label") });
const type = (text: string) => fireEvent.change(field(), { target: { value: text } });
const address = (router: ReturnType<typeof show>["router"]) => router.state.location.search;
const rows = () => [...document.querySelectorAll("li a")].map((row) => row.textContent);
const status = () => document.querySelector("output[data-found]")!.textContent;
const sleep = (ms: number) => act(() => new Promise((resolve) => setTimeout(resolve, ms)));
// The search comes in a chunk of its own, after the page
const listed = async () => {
  await screen.findByRole("searchbox", { name: t("search.label") });
  await screen.findByText("Home Hill");
};

/** A response that arrives when the test says so. */
function held() {
  let release!: (response: Response) => void;
  const promise = new Promise<Response>((resolve) => (release = resolve));
  return { promise, release };
}

afterEach(cleanup);

test("a search starts at two characters, without the spaces around them", () => {
  expect(searched("a")).toBe("");
  expect(searched("  a  ")).toBe("");
  expect(searched("   ")).toBe("");
  expect(searched(" al ")).toBe("al");
  // Counted as the server counts: one character of two code units is one
  expect(searched("𝔸")).toBe("");
  expect(searched("x".repeat(101))).toHaveLength(100);
});

test("searches a moment after the last key, and puts the results in place of totals and list", async () => {
  const { asked, router } = show(hits(area(7, "Alpha")));
  await listed();
  type("a");
  await sleep(400);
  expect(asked).toEqual([]);
  type("al");
  await sleep(200);
  type(" alp ");
  await sleep(200);
  // Not yet 300 ms after the last key
  expect(asked).toEqual([]);
  expect(address(router)).toBe("");
  await screen.findByText("Alpha");
  expect(asked).toEqual([{ q: "alp", season: "" }]);
  expect(address(router)).toBe("?q=alp");
  expect(screen.queryByText("Home Hill")).toBeNull();
  expect(document.querySelector("[data-totals]")).toBeNull();
  expect(screen.queryByRole("combobox", { name: t("areas.order") })).toBeNull();
  // The field keeps what was typed
  expect(field().value).toBe(" alp ");
  expect(rows()).toEqual(["Alpha0 of 4 lifts · 0 of 4 pistesNot visited yet"]);
  expect(document.querySelector("li a")!.getAttribute("href")).toBe("/areas/7");
});

test("the text replaces the address, so that Back leaves the page", async () => {
  const { router } = show(hits(area(7, "Alpha")), "/areas?sort=name&season=this");
  await listed();
  type("al");
  await screen.findByText("Alpha");
  expect(address(router)).toBe("?sort=name&season=this&q=al");
  await act(() => router.navigate(-1));
  expect(router.state.location.pathname).toBe("/before");
});

test("a text in the address is searched at once, and Forward and Back keep it", async () => {
  const { asked, router } = show(hits(area(7, "Alpha")), "/areas?q=al");
  await screen.findByText("Alpha");
  expect(field().value).toBe("al");
  expect(asked).toEqual([{ q: "al", season: "" }]);
  // As on a tap on the Areas tab
  await act(() => router.navigate("/areas"));
  await listed();
  expect(field().value).toBe("");
  await sleep(400);
  expect(address(router)).toBe("");
});

test("Back, Forward and a link set the field", async () => {
  const { router } = show(hits(area(7, "Alpha")), "/areas?q=al");
  await screen.findByText("Alpha");
  await act(() => router.navigate("/areas?q=be"));
  expect(field().value).toBe("be");
  await act(() => router.navigate(-1));
  expect(field().value).toBe("al");
  await act(() => router.navigate(1));
  expect(field().value).toBe("be");
});

test("the field's own writes to the address don't undo what was typed since", async () => {
  const { router } = show(hits(area(7, "Alpha")), "/areas?q=al");
  await screen.findByText("Alpha");
  type("alps");
  // As the write for an earlier text, which arrives late
  await act(() => router.navigate("/areas?q=alp", { replace: true }));
  expect(field().value).toBe("alps");
});

test("clearing brings the list back at once, and the focus stays in the field", async () => {
  const { router } = show(hits(area(7, "Alpha")), "/areas?q=al");
  await screen.findByText("Alpha");
  fireEvent.click(screen.getByRole("button", { name: t("search.clear") }));
  await sleep(10);
  expect(address(router)).toBe("");
  expect(screen.getByText("Home Hill")).toBeDefined();
  expect(field().value).toBe("");
  expect(document.activeElement).toBe(field());
  expect(screen.queryByRole("button", { name: t("search.clear") })).toBeNull();
});

test("one character left brings the list back and keeps the character", async () => {
  const { router } = show(hits(area(7, "Alpha")), "/areas?q=al");
  await screen.findByText("Alpha");
  type("a");
  await listed();
  expect(address(router)).toBe("");
  expect(field().value).toBe("a");
});

test("the phone's search key searches at once and closes the keyboard", async () => {
  const { asked, router } = show(hits(area(7, "Alpha")));
  await listed();
  field().focus();
  type("al");
  fireEvent.submit(field().closest("form")!);
  await sleep(10);
  expect(address(router)).toBe("?q=al");
  expect(asked).toEqual([{ q: "al", season: "" }]);
  expect(document.activeElement).not.toBe(field());
  expect(field().getAttribute("enterkeyhint")).toBe("search");
  expect(field().type).toBe("search");
});

test("results show all time, also where the list shows this season", async () => {
  const { asked } = show(hits(area(7, "Alpha")), "/areas?season=this&q=al");
  await screen.findByText("Alpha");
  expect(asked).toEqual([{ q: "al", season: "" }]);
  expect(document.querySelector("li a")!.getAttribute("href")).toBe("/areas/7");
});

test("under a plan limit results and their links are of this season", async () => {
  const { asked } = show(hits(area(7, "Alpha")), "/areas?q=al", true);
  await screen.findByText("Alpha");
  expect(asked).toEqual([{ q: "al", season: "2025-2026" }]);
  expect(document.querySelector("li a")!.getAttribute("href")).toBe("/areas/7?season=this");
  expect(rows()[0]).toContain(t("areas.notVisitedSeason", { when: "this season" }));
});

test("an area ridden from next door is not called unvisited", async () => {
  show(hits(area(7, "Alpha", { lifts: { ridden: 1, total: 4 } })), "/areas?q=al");
  await screen.findByText("Alpha");
  expect(rows()[0]).not.toContain(t("areas.notVisited"));
});

test("says when only the first 25 are shown", async () => {
  show(({ q }) => Response.json(many(q === "pe" ? 24 : 25)), "/areas?q=pe");
  await screen.findByText("Peak 1");
  expect(rows()).toHaveLength(24);
  expect(screen.queryByText(t("search.more", { count: 25 }))).toBeNull();
  expect(status()).toBe(tn("search.count", 24));
  type("pea");
  await screen.findByText(t("search.more", { count: 25 }));
  expect(status()).toBe(tn("search.count", 25));
});

test("says when no covered area has the name, with a link to the covered ones", async () => {
  show(hits(), "/areas?q=zz");
  const link = await screen.findByRole("link", { name: t("day.coverage") });
  expect(link.getAttribute("href")).toBe("/coverage/");
  expect(screen.getAllByText(t("search.none"))).toHaveLength(2); // on the page and announced
  expect(status()).toBe(t("search.none"));
});

test("a failed search says so and can be tried again", async () => {
  let failing = true;
  show(() => (failing ? error(400) : Response.json([area(7, "Alpha")])), "/areas?q=al");
  await screen.findByRole("alert");
  expect(status()).toBe("");
  failing = false;
  fireEvent.click(screen.getByRole("button", { name: t("app.retry") }));
  await screen.findByText("Alpha");
});

test("a slow answer to an earlier text never replaces a later one", async () => {
  const slow = held();
  const { asked } = show(({ q }) => (q === "al" ? slow.promise : Response.json([area(8, "Later")])), "/areas?q=al");
  await waitFor(() => expect(asked).toHaveLength(1));
  type("alp");
  await screen.findByText("Later");
  await act(async () => slow.release(Response.json([area(7, "Earlier")])));
  await sleep(50);
  expect(screen.queryByText("Earlier")).toBeNull();
  expect(screen.getByText("Later")).toBeDefined();
});

test("the results stay while the next text is asked for, and only the answer to it is announced", async () => {
  const slow = held();
  show(({ q }) => (q === "alp" ? slow.promise : Response.json([area(7, "Alpha")])), "/areas?q=al");
  await screen.findByText("Alpha");
  type("alp");
  await waitFor(() => expect(document.querySelector("[aria-busy]")).not.toBeNull());
  expect(screen.getByText("Alpha")).toBeDefined();
  expect(document.querySelector("[aria-busy]")!.className).toContain("opacity-");
  expect(status()).toBe("");
  await act(async () => slow.release(Response.json([area(8, "Alpina"), area(9, "Alpspitz")])));
  await screen.findByText("Alpina");
  expect(status()).toBe(tn("search.count", 2));
  expect(document.querySelector("[aria-busy]")).toBeNull();
});

test("an empty answer to the text before is not said of the next one", async () => {
  const slow = held();
  show(({ q }) => (q === "zzz" ? slow.promise : Response.json([])), "/areas?q=zz");
  await screen.findByRole("link", { name: t("day.coverage") });
  type("zzz");
  await screen.findByText(t("app.loading"));
  expect(screen.queryByText(t("search.none"))).toBeNull();
});
