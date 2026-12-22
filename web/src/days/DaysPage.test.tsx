import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { DayRow } from "../api/days";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { DaysPage } from "./DaysPage";

const row = (id: number, change: Partial<DayRow> = {}): DayRow => ({
  id,
  date: "2026-01-10",
  season: "2025-2026",
  area: { id: 1, name: `Area ${id}` },
  processed: true,
  lift_rides: 4,
  new: { lifts: 0, pistes: 0 },
  ...change,
});

/** Answers each request for the list with the next response. */
function show(...responses: Response[]) {
  const fetch = vi.fn<(request: Request) => Promise<Response>>(async () => responses.shift() ?? Response.error());
  vi.stubGlobal("fetch", fetch);
  const router = createMemoryRouter([{ path: "/", element: <DaysPage /> }]);
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return fetch;
}

const page = (items: DayRow[], count = items.length) => Response.json({ items, count });
const rowOf = async (name: string) => (await screen.findByText(name)).closest("a") as HTMLAnchorElement;

afterEach(cleanup);

test("groups by season and links each day", async () => {
  show(page([row(1), row(2, { date: "2025-02-08", season: "2024-2025" })]));
  const first = await rowOf("Area 1");
  expect(first.getAttribute("href")).toBe("/days/1");
  expect(within(first).getByText("10 Jan 2026")).toBeDefined();
  expect(screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent)).toEqual([
    "Season 2025/2026",
    "Season 2024/2025",
  ]);
});

test("says what was new on each day", async () => {
  show(
    page([
      row(1, { new: { lifts: 1, pistes: 3 } }),
      row(2),
      row(3, { area: null, lift_rides: 0 }),
      row(4, { processed: false, lift_rides: 0 }),
      row(5, { area: null, processed: false, lift_rides: 0 }),
    ]),
  );
  const fresh = await rowOf("Area 1");
  expect(within(fresh).getByText("3 new pistes")).toBeDefined();
  expect(within(fresh).getByText("1 new lift")).toBeDefined();
  expect(within(await rowOf("Area 2")).getByText(t("days.nothingNew"))).toBeDefined();
  expect((await rowOf(t("day.uncoveredShort"))).textContent).toBe(`${t("day.uncoveredShort")}10 Jan 2026`);
  expect(within(await rowOf("Area 4")).getByText(t("days.processing"))).toBeDefined();
  expect(within(await rowOf(t("days.noArea"))).getByText(t("days.processing"))).toBeDefined();
});

test("an empty list links to the current app", async () => {
  show(page([]));
  expect(await screen.findByText(t("days.empty"))).toBeDefined();
  expect(screen.getByRole("link", { name: t("days.import") }).getAttribute("href")).toBe("/activities/");
});

test("loads older days and keeps each day once", async () => {
  const fetch = show(page([row(1), row(2)], 51), page([row(2), row(3)], 51));
  fireEvent.click(await screen.findByRole("button", { name: t("days.more") }));
  await screen.findByText("Area 3");
  expect(screen.getAllByRole("link")).toHaveLength(3);
  expect(fetch.mock.calls.map(([request]) => new URL(request.url).search)).toEqual([
    "?page=1&page_size=50",
    "?page=2&page_size=50",
  ]);
  expect(screen.queryByRole("button", { name: t("days.more") })).toBeNull();
});

test("a failed further page keeps the list and offers a retry", async () => {
  // 400 is not retried on its own
  show(page([row(1)], 51), Response.json({}, { status: 400 }), page([row(2)], 51));
  fireEvent.click(await screen.findByRole("button", { name: t("days.more") }));
  const retry = await screen.findByRole("button", { name: t("app.retry") });
  expect(screen.getByText("Area 1")).toBeDefined();
  expect(screen.queryByRole("button", { name: t("days.more") })).toBeNull();
  fireEvent.click(retry);
  expect(await screen.findByText("Area 2")).toBeDefined();
});

test("a failed first page offers a retry", async () => {
  show(Response.json({}, { status: 400 }), page([row(1)]));
  fireEvent.click(await screen.findByRole("button", { name: t("app.retry") }));
  expect(await screen.findByText("Area 1")).toBeDefined();
});
