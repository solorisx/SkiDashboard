import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { Ridden } from "../api/areas";
import { createQueryClient } from "../app/queryClient";
import { mistakes } from "../messages/check";
import { areaMap } from "./fixtures";
import { LinePage } from "./LinePage";

const german = vi.hoisted(() => ({
  "when.thisSeason": "diese Saison",
  "onDays.one": "an {count} Tag",
  "onDays.other": "an {count} Tagen",
  "line.rides.one": "{count} Fahrt",
  "line.rides.other": "{count} Fahrten",
  "line.firstLift": "{first} · {rides} {onDays}",
  "line.firstPiste": "{first} · {onDays}",
  "line.riddenOnDays": "Gefahren {onDays}",
  "line.riddenOnDaysSeason": "Gefahren {when} {onDays}",
  "line.sharePiste": "{share} · {onDays}",
  "line.sharePisteSeason": "{share} {when} · {onDays}",
  "line.none": "Noch nicht gefahren",
  "line.grade.red": "Rote Piste",
  "area.first": "Zuerst am {date}",
  "area.firstSeason": "Diese Saison zuerst am {date}",
  "area.share": "{share} % gefahren",
}));
vi.mock("../messages/en/app", async (original) => {
  const { app } = await original<typeof import("../messages/en/app")>();
  return { app: { ...app, ...german } };
});

afterEach(cleanup);

const MAP = areaMap([[1, "Chair 10", "chair_lift"]], [[11, 11, "Red Run", "intermediate"]]);
const piste = (share: number, first_ridden: string | null): Ridden["pistes"][number] => ({
  id: 11,
  share,
  started: first_ridden ?? "2025-02-03",
  first_ridden,
});

/** The sentence of the figures, of a line ridden on `count` days. */
async function sentence(path: string, count: number, known: Partial<Ridden> = {}) {
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (pathname === "/api/v1/me") return Response.json({ current_season: "2025-2026", flags: {} });
    if (pathname === "/api/v1/areas/3/map") return Response.json(MAP);
    if (pathname === "/api/v1/areas/3/ridden") {
      return Response.json({ days: 0, lifts: [], pistes: [], excluded_lift_types: [], piste_share: null, ...known });
    }
    return Response.json({ items: [], count });
  });
  const router = createMemoryRouter(
    [
      { path: "/areas/:id/lifts/:line", element: <LinePage kind="lift" /> },
      { path: "/areas/:id/pistes/:line", element: <LinePage kind="piste" /> },
    ],
    { initialEntries: [path] },
  );
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  const found = await vi.waitFor(() => {
    const element = document.querySelector("[data-figures]");
    if (!element) throw new Error("Not there yet");
    return element;
  });
  // The parts wrap on their own, so their spaces stand between the elements
  return found.textContent;
}

test("the made-up catalogue could be a real one", async () => {
  const { app } = await vi.importActual<typeof import("../messages/en/app")>("../messages/en/app");
  expect(mistakes(app, german, "de")).toEqual([]);
});

const LIFT = "/areas/3/lifts/1";
const PISTE = "/areas/3/pistes/11";

test("never ridden", async () => {
  expect(await sentence(LIFT, 0)).toBe("Noch nicht gefahren");
});

test.each([
  [1, "an 1 Tag"],
  [3, "an 3 Tagen"],
])("a lift ridden on %i days", async (count, days) => {
  const lifts = [{ id: 1, first_ridden: "2025-01-10", rides: count }];
  const rides = count === 1 ? "1 Fahrt" : "3 Fahrten";
  expect(await sentence(LIFT, count, { lifts })).toBe(`Zuerst am 10 Jan 2025 · ${rides} ${days}`);
  cleanup();
  expect(await sentence(`${LIFT}?season=this`, count)).toBe(`Gefahren diese Saison ${days}`);
  cleanup();
  expect(await sentence(LIFT, count)).toBe(`Gefahren ${days}`);
});

test.each([
  [1, "an 1 Tag"],
  [3, "an 3 Tagen"],
])("a piste ridden on %i days", async (count, days) => {
  expect(await sentence(PISTE, count, { pistes: [piste(100, "2025-02-03")] })).toBe(`Zuerst am 3 Feb 2025 · ${days}`);
  expect(document.body.textContent).toContain("Rote Piste");
  cleanup();
  expect(await sentence(PISTE, count, { pistes: [piste(40, null)] })).toBe(`40 % gefahren · ${days}`);
  cleanup();
  expect(await sentence(`${PISTE}?season=this`, count, { pistes: [piste(40, null)] })).toBe(`40 % gefahren diese Saison · ${days}`);
});
