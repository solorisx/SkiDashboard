import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { ImportRow } from "../api/imports";
import type { Strava } from "../api/strava";
import { createQueryClient } from "../app/queryClient";
import { importRow, imports, strava, stravaSync } from "../import/fixtures";
import { DaysPage } from "./DaysPage";

const day = {
  id: 7,
  date: "2026-03-20",
  season: "2025-2026",
  area: null,
  processed: true,
  lift_rides: 3,
  descent: 900,
  new: { lifts: 0, pistes: 0 },
  device: null,
};

let days: (typeof day)[] = [];
let files: ImportRow[] = [];
let filesFail = false;
let sync: Strava;
let asked: string[] = [];
let client = createQueryClient();

async function server(request: Request) {
  const { pathname } = new URL(request.url);
  asked.push(pathname);
  if (pathname === "/api/v1/days") return Response.json({ items: days, count: days.length });
  if (pathname === "/api/v1/season") return Response.json({ now: { days: 0 }, before: null });
  if (pathname === "/api/v1/strava") return Response.json(sync);
  return filesFail ? Response.json({}, { status: 400 }) : Response.json(imports(files));
}

const pass = (ms = 50) => act(() => vi.advanceTimersByTimeAsync(ms));
const times = (path: string) => asked.filter((one) => one === path).length;
const main = () => document.querySelector("main")!.textContent;
const addButton = () => screen.queryByRole("link", { name: "Add your first day" });

async function show() {
  const router = createMemoryRouter([{ path: "/", element: <DaysPage /> }]);
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  // The part is loaded by a real import
  await vi.waitFor(async () => {
    await pass();
    expect(screen.getByText("Example")).toBeDefined();
  });
  await pass();
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-03-20T12:00:00Z"));
  days = [];
  files = [];
  filesFail = false;
  sync = strava({ connected: false, can_connect: false });
  asked = [];
  client = createQueryClient();
  vi.stubGlobal("fetch", server);
});
afterEach(() => {
  cleanup();
  client.clear();
  vi.useRealTimers();
});

test("says what Slopelog does and what to do first", async () => {
  await show();
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Welcome to Slopelog");
  expect(main()).toContain("Add a ski day and see which lifts and pistes you rode, and which were new.");
  expect(addButton()!.getAttribute("href")).toBe("/import");
  expect(screen.getByRole("link", { name: /^Works with Garmin, .* and Strava\.$/ }).getAttribute("href")).toBe("/import#help");
  expect(screen.getByRole("link", { name: "Is my ski area covered?" }).getAttribute("href")).toBe("/coverage/");
  // Nothing moves on by itself
  await pass(60_000);
  expect(times("/api/v1/days")).toBe(1);
  expect(times("/api/v1/imports")).toBe(1);
});

test("the example is named as one and has no control", async () => {
  await show();
  const example = screen.getByRole("figure", { name: "Example" });
  expect(example.textContent).toContain("2 new lifts · 1 new piste");
  expect([...example.querySelectorAll("li")].map((row) => row.textContent)).toEqual([
    "Marmot Gondolagondola",
    "Larch Chairliftchairlift",
    "7Chamois Runred",
  ]);
  expect(example.querySelectorAll("a, button, input, summary, [tabindex]")).toHaveLength(0);
});

test.each([
  [1, "1 file is being analysed"],
  [2, "2 files are being analysed"],
])("%i pending: said in place of the button", async (count, words) => {
  files = Array.from({ length: count }, (_, i) => importRow({ id: i + 1 }));
  await show();
  expect(screen.getByRole("status").textContent).toContain(words);
  expect(screen.getByRole("link", { name: new RegExp(words) }).getAttribute("href")).toBe("/import");
  expect(addButton()).toBeNull();
});

test("once the file is done, the list follows by itself", async () => {
  files = [importRow()];
  await show();
  days = [day];
  files = [importRow({ state: "done", day: { id: 7, date: "2026-03-20", area: null } })];
  await pass(5000);
  await pass();
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Your ski days");
  const before = asked.length;
  await pass(60_000);
  expect(asked.length).toBe(before);
});

test("a file that was done before the files were asked for: the days are asked for again", async () => {
  files = [importRow({ state: "done", day: { id: 7, date: "2026-03-20", area: null } })];
  await show();
  expect(times("/api/v1/days")).toBe(2);
});

test("a sync that runs brings the days too", async () => {
  sync = strava({ sync: stravaSync({ state: "importing", total: 3, ok: 0 }) });
  await show();
  days = [day];
  sync = strava({ sync: stravaSync({ state: "done", total: 3, ok: 3 }) });
  await pass(5000);
  await pass();
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Your ski days");
});

test("a sync that runs is named in place of the button", async () => {
  sync = strava({ sync: stravaSync({ state: "importing", total: 3, ok: 0 }) });
  await show();
  expect(screen.getByRole("link", { name: /Your Strava days are being imported/ }).getAttribute("href")).toBe("/import");
  expect(addButton()).toBeNull();
});

test("only failed files: one needs a look", async () => {
  files = [importRow({ state: "failed", reason: "no_track" })];
  await show();
  expect(screen.getByRole("link", { name: /1 file needs a look/ }).getAttribute("href")).toBe("/import");
  expect(addButton()).toBeNull();
});

test("the files can't be asked for: the button shows", async () => {
  filesFail = true;
  await show();
  expect(addButton()).not.toBeNull();
});
