import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { type TripRow, tripName } from "../api/trips";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { t as trips } from "../messages/trips";
import { tripRow } from "./fixtures";
import { TripsPage } from "./TripsPage";

const text = (node: Element) => node.textContent!.replace(/[\u00a0\u202f]/g, " ");
const area = (name: string, id: number) => ({ id, name });

function show(answer: () => Response, path = "/trips") {
  vi.stubGlobal("fetch", async () => answer());
  const router = createMemoryRouter([{ path: "/trips", element: <TripsPage /> }], { initialEntries: [path] });
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const list: TripRow[] = [
  tripRow({ id: 1, start: "2026-12-13", end: "2026-12-13", season: "2026-2027", days: 1 }),
  tripRow({ id: 2, name: "Ten years of us", areas: [area("Fictive Peak", 3), area("Musterberg", 4)], days: 6, descent: 31_480 }),
  tripRow({ id: 3, name: "First turns", start: "2025-03-09", end: "2025-03-09", season: "2024-2025", days: 1, descent: null }),
];

const rows = () => screen.queryAllByRole("link").filter((link) => link.getAttribute("href") !== "/more").map((link) => [link.getAttribute("href"), text(link)]);
const headings = () => screen.queryAllByRole("heading", { level: 2 }).map((heading) => heading.textContent);

test("lists trips by season in the server's order; single days only with a name, or behind the switch", async () => {
  const router = show(() => Response.json(list));
  await screen.findByRole("heading", { level: 1, name: trips("trips.title") });
  expect(headings()).toEqual(["Season 2025/2026", "Season 2024/2025"]);
  expect(rows()).toEqual([
    ["/trips/2", "Ten years of usFictive Peak, Musterberg14–15 Feb 202631 480 m down6 days"],
    // Renamed, so shown though it is one day; without metres
    ["/trips/3", "First turnsFictive Peak9 Mar 20251 day"],
  ]);
  const only = screen.getByRole("button", { name: "Trips 2" });
  expect(only.getAttribute("aria-pressed")).toBe("true");

  fireEvent.click(screen.getByRole("button", { name: "With single days 3" }));
  expect(headings()).toEqual(["Season 2026/2027", "Season 2025/2026", "Season 2024/2025"]);
  // An automatic name is the areas, which then aren't said again
  expect(rows()[0]).toEqual(["/trips/1", "Fictive Peak13 Dec 20269 160 m down1 day"]);
  expect(router.state.location.search).toBe("?days=all");
  fireEvent.click(only);
  expect(router.state.location.search).toBe("");
});

test("no trip yet: says how one comes about, with the switch over the single days", async () => {
  show(() => Response.json([tripRow({ days: 1 })]));
  expect(await screen.findByRole("heading", { level: 2, name: trips("trips.empty") })).toBeDefined();
  expect(screen.getByText(trips("trips.emptyText"))).toBeDefined();
  expect(screen.getByRole("button", { name: "Trips 0" })).toBeDefined();
  fireEvent.click(screen.getByRole("button", { name: "With single days 1" }));
  expect(screen.queryByText(trips("trips.emptyText"))).toBeNull();
  expect(rows()).toHaveLength(1);
});

test("without any day there is nothing to switch", async () => {
  show(() => Response.json([]), "/trips?days=all");
  expect(await screen.findByText(trips("trips.emptyText"))).toBeDefined();
  expect(screen.queryByRole("button")).toBeNull();
});

test("a failure says so and offers another try", async () => {
  let fails = true;
  // 400 is not retried
  show(() => (fails ? Response.json({}, { status: 400 }) : Response.json(list)));
  const retry = await screen.findByRole("button", { name: t("app.retry") });
  fails = false;
  fireEvent.click(retry);
  expect(await screen.findByRole("button", { name: "Trips 2" })).toBeDefined();
});

test.each([
  [[], "Ski trip"],
  [["A"], "A"],
  [["A", "B"], "A and B"],
  [["A", "B", "C"], "A, B and 1 more"],
  [["A", "B", "C", "D"], "A, B and 2 more"],
])("the automatic name of %j is %s", (names, expected) => {
  expect(tripName({ name: null, areas: names.map(area) })).toBe(expected);
  expect(tripName({ name: "Own", areas: names.map(area) })).toBe("Own");
});

const fills = () => screen.getByRole("main").classList.contains("side:@container");

test("fills the window with a trip to show, and keeps to one column with none", async () => {
  show(() => Response.json([tripRow({ days: 1 })]));
  expect(await screen.findByText(trips("trips.emptyText"))).toBeDefined();
  expect(fills()).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "With single days 1" }));
  expect(fills()).toBe(true);
});
