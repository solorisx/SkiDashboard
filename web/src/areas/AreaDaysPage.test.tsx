import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { DayRow } from "../api/days";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { AreaDaysPage } from "./AreaDaysPage";
import { areaMap, ridden } from "./fixtures";

const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} };
const error = (status: number, code = "x") => Response.json({ error: { code, message: "", fields: [] } }, { status });

const day = (id: number, date = "2026-01-10"): DayRow => ({
  id,
  date,
  season: "2025-2026",
  area: { id: 3, name: "Fictive Peak" },
  processed: true,
  lift_rides: 4,
  descent: 100,
  new: { lifts: 0, pistes: 0 },
  device: "Suunto",
});
const total = (rows: number, count = rows) => () => Response.json({ items: Array.from({ length: rows }, (_, i) => day(i + 1)), count });
const skied = (days: number) => () => Response.json(ridden({}, {}, [], null, days));

type Answer = () => Response | Promise<Response>;
type Answers = { map?: Answer; all?: Answer; season?: Answer; days?: (query: URLSearchParams) => Response };

function show(path = "/areas/3/days", answers: Answers = {}) {
  // Two recordings on one of the dates: three rows are two days
  const { map = () => Response.json(areaMap([], [])), all = skied(2), season = skied(1), days = total(3) } = answers;
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname, searchParams } = new URL(request.url);
    if (pathname === "/api/v1/me") return Response.json(me);
    if (pathname === "/api/v1/days") {
      asked.push(`${searchParams}`);
      return days(searchParams);
    }
    if (pathname.endsWith("/map")) return map();
    return searchParams.has("season") ? season() : all();
  });
  const router = createMemoryRouter(
    [
      { path: "/areas/:id/days", element: <AreaDaysPage /> },
      { path: "/areas/:id", element: <p /> },
    ],
    { initialEntries: [path] },
  );
  const client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { asked, router, client };
}

const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 20)));
const loaded = async () => {
  await screen.findByRole("heading", { level: 1, name: "Your ski days in Fictive Peak" });
  await settle();
};
const figures = () => document.querySelector("[data-figures]")?.textContent;
const rows = () => document.querySelectorAll("li a[href^='/days/']");
const link = (name: string) => screen.queryByRole("link", { name });
const allTime = () => link(t("line.allTime"));

afterEach(cleanup);

test("says the number of days, not of recordings, and lists them by season", async () => {
  const { asked } = show();
  await loaded();
  expect(figures()).toBe("2 ski days");
  expect(rows()).toHaveLength(3);
  // The date leads, and the area, which the title names, isn't repeated
  expect(rows()[0]!.textContent).toBe("10 Jan 2026100 m downSuunto4 lift rides");
  expect(screen.getByRole("heading", { level: 2 }).textContent).toBe("Season 2025/26");
  expect(asked).toEqual(["page=1&page_size=50&area_id=3"]);
  expect(allTime()).toBeNull();
  expect(link("Fictive Peak")!.getAttribute("href")).toBe("/areas/3");
  expect(document.title).toBe("Your ski days in Fictive Peak – Slopelog");
});

test("a season has its own days, keeps it on the way up and leads to all time", async () => {
  for (const [asked, sent, sentence] of [
    ["this", "2025-2026", "1 ski day this season"],
    ["2024-2025", "2024-2025", "1 ski day in 2024/25"],
  ] as const) {
    const shown = show(`/areas/3/days?season=${asked}`, { days: total(1) });
    await loaded();
    expect(figures()).toBe(sentence);
    expect(shown.asked).toEqual([`page=1&page_size=50&area_id=3&season=${sent}`]);
    expect(link("Fictive Peak")!.getAttribute("href")).toBe(`/areas/3?season=${asked}`);
    fireEvent.click(allTime()!);
    await settle();
    expect(shown.router.state.location.search).toBe("");
    expect(figures()).toBe("2 ski days");
    cleanup();
  }
});

test("anything that isn't a season is all time", async () => {
  const { asked } = show("/areas/3/days?season=2024");
  await loaded();
  expect(figures()).toBe("2 ski days");
  expect(asked).toEqual(["page=1&page_size=50&area_id=3"]);
});

test("without a day the page says so, and a season leads to all time", async () => {
  show("/areas/3/days?season=2024-2025", { season: skied(0), days: total(0) });
  await loaded();
  expect(figures()).toBe("No ski day here in 2024/25.");
  expect(allTime()).not.toBeNull();
  cleanup();
  show("/areas/3/days", { all: skied(0), days: total(0) });
  await loaded();
  expect(figures()).toBe("No ski day here yet.");
  expect(link(t("area.see"))!.getAttribute("href")).toBe("/areas/3");
});

test("a limited plan has this season, whatever the address says", async () => {
  const { asked } = show("/areas/3/days?season=2019-2020", { all: () => error(403, "plan_limit"), days: total(1) });
  await loaded();
  expect(figures()).toBe("1 ski day this season");
  expect(screen.getByText(t("area.planLimit"))).toBeDefined();
  expect(allTime()).toBeNull();
  expect(link("Fictive Peak")!.getAttribute("href")).toBe("/areas/3");
  expect(asked).toEqual(["page=1&page_size=50&area_id=3"]);
});

test("an area the app doesn't cover says so, as its page does", async () => {
  show("/areas/3/days", { map: () => error(404), all: () => error(404), days: total(0) });
  expect(await screen.findByText(t("area.notCovered"))).toBeDefined();
});

test("a failed list can be asked again", async () => {
  let broken = true;
  show("/areas/3/days", { days: () => (broken ? error(400) : total(3)()) });
  const retry = await screen.findByRole("button", { name: t("app.retry") });
  broken = false;
  fireEvent.click(retry);
  await loaded();
  expect(rows()).toHaveLength(3);
});

test("more than 50 days load on request", async () => {
  const { asked } = show("/areas/3/days", {
    all: skied(60),
    days: (query) => {
      const from = (Number(query.get("page")) - 1) * 50;
      return Response.json({ items: Array.from({ length: Math.min(50, 60 - from) }, (_, i) => day(from + i + 1)), count: 60 });
    },
  });
  await loaded();
  expect(rows()).toHaveLength(50);
  screen.getByRole("button", { name: t("days.more") }).focus();
  fireEvent.click(screen.getByRole("button", { name: t("days.more") }));
  await settle();
  expect(rows()).toHaveLength(60);
  expect(document.activeElement).toBe(rows()[50]);
  expect(asked.at(-1)).toBe("page=2&page_size=50&area_id=3");
});

test("follows an import or a deleted day without a reload", async () => {
  let days = 2;
  const { client } = show("/areas/3/days", { all: () => skied(days)(), days: () => total(days)() });
  await loaded();
  days = 1;
  // As after an import, a correction or a deleted day
  await act(async () => {
    for (const key of ["days", "areas"]) await client.invalidateQueries({ queryKey: [key] });
  });
  await settle();
  expect(figures()).toBe("1 ski day");
  expect(rows()).toHaveLength(1);
});

test("an id that is none has no page", () => {
  show("/areas/x/days");
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("This page doesn't exist.");
});

