import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { createQueryClient } from "../app/queryClient";
import { mistakes } from "../messages/check";
import { MostRiddenPage } from "./MostRiddenPage";

const german = vi.hoisted(() => ({
  "most.ridesOn.one": "Fahrt {onDays}",
  "most.ridesOn.other": "Fahrten {onDays}",
  "most.runsOn.one": "Abfahrt {onDays}",
  "most.runsOn.other": "Abfahrten {onDays}",
  "most.runs.one": "Abfahrt",
  "most.runs.other": "Abfahrten",
  "onDays.one": "an {count} Tag",
  "onDays.other": "an {count} Tagen",
  "line.days.one": "{count} Tag",
  "line.days.other": "{count} Tage",
  "line.grade.green": "Grüne Piste",
  "line.grade.blue": "Blaue Piste",
  "line.grade.red": "Rote Piste",
  "line.grade.black": "Schwarze Piste",
  "line.grade.freeride": "Freeride-Piste",
}));
vi.mock("../messages/en/app", async (original) => {
  const { app } = await original<typeof import("../messages/en/app")>();
  return { app: { ...app, ...german } };
});

afterEach(cleanup);

const line = (id: number, count: number, change: object) => ({
  id,
  name: `Line ${id}`,
  area: null,
  gone: false,
  count,
  days: count,
  ...change,
});
const lift = (id: number, count: number) => line(id, count, { type: "chair_lift" });
const piste = (id: number, count: number, difficulty: string) =>
  line(id, count, { metres: count * 1000, difficulty, ref: null, lon: 8, lat: 47 });

async function show(lifts: object[], pistes: object[]) {
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (pathname === "/api/v1/me") return Response.json({ current_season: "2025-2026", flags: {} });
    if (pathname === "/api/v1/seasons") return Response.json({ seasons: [] });
    return Response.json({ lifts: { items: lifts, unnamed: false }, pistes: { items: pistes, unnamed: false } });
  });
  const router = createMemoryRouter([{ path: "/", element: <MostRiddenPage /> }]);
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  await screen.findByText(/Line 1\b/);
  return [...document.querySelectorAll("ol > li")].map((li) => li.textContent);
}

test("the made-up catalogue could be a real one", async () => {
  const { app } = await vi.importActual<typeof import("../messages/en/app")>("../messages/en/app");
  expect(mistakes(app, german, "de")).toEqual([]);
});

test.each([
  [0, "0 Fahrten an 0 Tagen"],
  [1, "1 Fahrt an 1 Tag"],
  [3, "3 Fahrten an 3 Tagen"],
])("the first lift, ridden %i times", async (count, text) => {
  const [first] = await show([lift(1, count)], []);
  expect(first).toContain(text);
});

test.each([
  [0, "0 Abfahrten an 0 Tagen"],
  [1, "1 Abfahrt an 1 Tag"],
  [3, "3 Abfahrten an 3 Tagen"],
])("the first piste, ridden %i times", async (count, text) => {
  const [first] = await show([], [piste(1, count, "easy")]);
  expect(first).toContain(text);
});

test("each grade is a sentence of its own", async () => {
  const grades = ["intermediate", "easy", "advanced", "freeride"];
  const rows = await show([], grades.map((difficulty, i) => piste(i + 1, 3, difficulty)));
  expect(rows[0]).toContain("Rote Piste");
  expect(rows[1]).toContain("Blaue Piste, ");
  expect(rows[2]).toContain("Schwarze Piste, ");
  expect(rows[3]).toContain("Freeride-Piste, ");
  // A row below the first says its distance and runs alone
  expect(rows[1]).toContain("3.0 km, 3 Abfahrten");
  expect(rows[1]).not.toContain("Tage");
});

test("green, where the colours are those of North America", async () => {
  const [first] = await show([], [{ ...piste(1, 3, "easy"), lon: -106, lat: 39 }]);
  expect(first).toContain("Grüne Piste");
});
