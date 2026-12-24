/** The first day and the time zone, on the import screen. */
import { File as NodeFile } from "node:buffer";

import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { ImportRow } from "../api/imports";
import { createQueryClient } from "../app/queryClient";
import { importRow, imports, sent, strava } from "./fixtures";
import { forgetVisit } from "./firstRun";
import { ImportPage } from "./ImportPage";
import { reset } from "./send";

const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} };

/** The fake server. */
let days: unknown[] = [];
let files: ImportRow[] = [];
let zone = "Europe/Zurich";
let zoneAnswer: () => Response | Promise<Response>;
/** Method and path of each request, but for the polling. */
let log: string[] = [];
let zonePosts: { body: unknown; token: string | null }[] = [];
let offline = false;
let client = createQueryClient();

async function server(input: Request | string, init?: RequestInit) {
  const request = typeof input === "string" ? new Request(new URL(input, "http://localhost"), init) : input;
  const { pathname } = new URL(request.url);
  log.push(`${request.method} ${pathname}`);
  if (offline) throw new TypeError("offline");
  if (pathname === "/api/profile-timezone/") {
    zonePosts.push({ body: await request.json(), token: request.headers.get("X-CSRFToken") });
    return zoneAnswer();
  }
  if (pathname === "/api/v1/me") return Response.json({ ...me, time_zone: zone });
  if (pathname === "/api/v1/days") return Response.json({ items: days, count: days.length });
  if (pathname === "/api/v1/strava") return Response.json(strava({ connected: false, can_connect: false }));
  if (pathname.startsWith("/api/v1/imports/") && request.method === "DELETE") {
    files = files.filter((file) => !pathname.endsWith(`/${file.id}`));
    return new Response(null, { status: 204 });
  }
  if (pathname === "/api/v1/imports/files") {
    const name = ((await request.formData()).get("file") as File).name;
    const id = files.length + 1;
    files = [...files, importRow({ id, name })];
    return Response.json(sent({ id }));
  }
  return Response.json(imports(files));
}

const pass = (ms = 50) => act(() => vi.advanceTimersByTimeAsync(ms));
const poll = async () => {
  await pass(5000);
  await pass();
};
const analysed = () => (files = files.map((file) => ({ ...file, state: "done", day: { id: 40 + file.id, date: "2026-03-20", area: null } })));
const file = (name: string) => new File(["<gpx/>"], name, { lastModified: 1 });
const pick = async (...names: string[]) => {
  fireEvent.change(document.querySelector("input[type=file]")!, { target: { files: names.map(file) } });
  await pass();
};
const hide = (hidden: boolean) => {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue(hidden ? "hidden" : "visible");
  act(() => void document.dispatchEvent(new Event("visibilitychange", { bubbles: true })));
};
/** The browser's zone, which Node takes from TZ. */
const browserIn = (timeZone: string) => vi.stubEnv("TZ", timeZone);
/** Until the server has that many files: they are compressed outside the fake clock. */
const sentFiles = (count: number) =>
  vi.waitFor(async () => {
    await pass();
    expect(files).toHaveLength(count);
  });

async function show(path = "/import") {
  const router = createMemoryRouter(
    [
      { path: "/import", element: <ImportPage /> },
      { path: "*", element: <p /> },
    ],
    { initialEntries: [path] },
  );
  client.setQueryData(["me"], { ...me, time_zone: zone });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  await pass();
  return router;
}
const at = (router: Awaited<ReturnType<typeof show>>) => router.state.location.pathname;

const NodeFormData = (await new Response("a=1", { headers: { "Content-Type": "application/x-www-form-urlencoded" } }).formData()).constructor;

beforeEach(() => {
  vi.stubGlobal("File", NodeFile);
  vi.stubGlobal("FormData", NodeFormData);
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-03-20T12:00:00Z"));
  days = [];
  files = [];
  zone = "Europe/Zurich";
  zoneAnswer = () => Response.json({ updated: true });
  log = [];
  zonePosts = [];
  offline = false;
  document.cookie = "csrftoken=first";
  client = createQueryClient();
  vi.stubGlobal("fetch", server);
});
afterEach(() => {
  vi.unstubAllEnvs();
  cleanup();
  reset();
  forgetVisit();
  client.clear();
  hide(false);
  vi.useRealTimers();
});

test("one file of an account without days: its day opens, and Back doesn't jump again", async () => {
  const router = await show();
  await pick("day.gpx");
  await sentFiles(1);
  expect(at(router)).toBe("/import");
  analysed();
  await poll();
  expect(at(router)).toBe("/days/41");
  await act(() => router.navigate(-1));
  await pass();
  expect(at(router)).toBe("/import");
  expect(screen.getByRole("link", { name: "Open your newest day" })).toBeDefined();
  await poll();
  expect(at(router)).toBe("/import");
});

test.each([
  ["two files", [], ["a.gpx", "b.gpx"]],
  ["an account with days", [{}], ["a.gpx"]],
] as const)("%s: no jump", async (_, existing, names) => {
  days = [...existing];
  const router = await show();
  await pick(...names);
  await sentFiles(names.length);
  analysed();
  await poll();
  expect(screen.getByRole("link", { name: "Open your newest day" })).toBeDefined();
  expect(at(router)).toBe("/import");
});

test("left before the day was there: no jump, there or on coming back", async () => {
  const router = await show();
  await pick("day.gpx");
  await sentFiles(1);
  await act(() => router.navigate("/more"));
  analysed();
  await poll();
  expect(at(router)).toBe("/more");
  await act(() => router.navigate("/import"));
  await poll();
  expect(at(router)).toBe("/import");
});

test("the file is added to a day that was there: no jump", async () => {
  const router = await show();
  await pick("day.gpx");
  await sentFiles(1);
  analysed();
  files = files.map((row) => ({ ...row, state: "attached" }));
  await poll();
  expect(at(router)).toBe("/import");
});

test("a second file chosen later: no jump", async () => {
  const router = await show();
  await pick("a.gpx");
  await pick("b.gpx");
  await sentFiles(2);
  analysed();
  await poll();
  expect(at(router)).toBe("/import");
});

test("a time zone the server couldn't take is sent again with the next file", async () => {
  zone = "UTC";
  browserIn("Europe/Zurich");
  zoneAnswer = () => Response.json({}, { status: 503 });
  await show();
  await pick("a.gpx");
  await sentFiles(1);
  await pick("b.gpx");
  await sentFiles(2);
  expect(zonePosts).toHaveLength(2);
});

test("a failed file beside a day is removed: no jump", async () => {
  const router = await show();
  await pick("day.gpx", "broken.gpx");
  await sentFiles(2);
  analysed();
  files = files.map((row) => (row.name === "broken.gpx" ? { ...row, state: "failed", reason: "no_track", day: null } : row));
  await poll();
  fireEvent.click(screen.getByRole("button", { name: /^Remove/ }));
  await pass();
  expect(screen.queryByText("broken.gpx")).toBeNull();
  expect(at(router)).toBe("/import");
});

test("the picker is opened for another file: no jump", async () => {
  const router = await show();
  await pick("day.gpx");
  await sentFiles(1);
  fireEvent.click(screen.getByRole("button", { name: "Add more files" }));
  analysed();
  await poll();
  expect(at(router)).toBe("/import");
});

test("a file refused at once, then a good one: its day opens", async () => {
  const router = await show();
  await pick("notes.txt");
  fireEvent.click(screen.getByRole("button", { name: /Add more files|Choose/ }));
  await pick("day.gpx");
  await sentFiles(1);
  analysed();
  await poll();
  expect(at(router)).toBe("/days/41");
});

test("a hidden page jumps only once it is seen", async () => {
  const router = await show();
  await pick("day.gpx");
  await sentFiles(1);
  analysed();
  hide(true);
  // As if the list had still answered
  await act(() => client.refetchQueries({ queryKey: ["imports"] }));
  await pass();
  expect(at(router)).toBe("/import");
  hide(false);
  await pass();
  expect(at(router)).toBe("/days/41");
});

test("on UTC: the browser's zone is stored before the first file, and once", async () => {
  zone = "UTC";
  browserIn("Europe/Zurich");
  let release!: () => void;
  zoneAnswer = () => new Promise((resolve) => (release = () => resolve(Response.json({ updated: true }))));
  await show();
  await pick("day.gpx");
  expect(zonePosts).toEqual([{ body: { timezone: "Europe/Zurich" }, token: "first" }]);
  expect(log).not.toContain("POST /api/v1/imports/files");
  // As the settings page left it
  client.setQueryData(["settings"], { time_zone: "UTC" });
  const invalidated = vi.spyOn(client, "invalidateQueries");
  await act(async () => release());
  await sentFiles(1);
  expect(invalidated.mock.calls.map(([filter]) => filter!.queryKey![0])).toEqual(expect.arrayContaining(["me", "days"]));
  expect(client.getQueryData(["settings"])).toBeUndefined();
  await pick("other.gpx");
  await sentFiles(2);
  expect(zonePosts).toHaveLength(1);
});

test("chosen offline and sent again: the zone goes along then", async () => {
  zone = "UTC";
  browserIn("Europe/Zurich");
  await show();
  offline = true;
  await pick("day.gpx");
  const again = await vi.waitFor(async () => {
    await pass(1000);
    return screen.getByRole("button", { name: /^Try again/ });
  });
  expect(zonePosts).toEqual([]);
  offline = false;
  fireEvent.click(again);
  await sentFiles(1);
  expect(zonePosts).toEqual([{ body: { timezone: "Europe/Zurich" }, token: "first" }]);
  expect(log.lastIndexOf("POST /api/profile-timezone/")).toBeLessThan(log.lastIndexOf("POST /api/v1/imports/files"));
});

test("while the zone request hangs, only the first file waits and none asks again", async () => {
  zone = "UTC";
  browserIn("Europe/Zurich");
  zoneAnswer = () => new Promise<Response>(() => {});
  await show();
  await pick("a.gpx", "b.gpx", "c.gpx");
  await pass(3000);
  await sentFiles(3);
  expect(zonePosts).toHaveLength(1);
});

test("while the zone is on its way the file is listed, and a reload warns", async () => {
  zone = "UTC";
  browserIn("Europe/Zurich");
  zoneAnswer = () => new Promise<Response>(() => {});
  await show();
  await pick("day.gpx");
  expect(screen.getByText("day.gpx")).toBeDefined();
  const leaving = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(leaving);
  expect(leaving.defaultPrevented).toBe(true);
  await pass(3000);
  await sentFiles(1);
});

test.each([
  ["a zone is set", "Europe/Vienna", "Europe/Zurich"],
  ["the browser is on UTC", "UTC", "Etc/UTC"],
])("%s: no time zone is sent", async (_, profile, browser) => {
  zone = profile;
  browserIn(browser);
  await show();
  await pick("day.gpx");
  await sentFiles(1);
  expect(zonePosts).toEqual([]);
});

test.each([
  ["fails", () => Promise.reject(new TypeError("offline")), 50],
  ["answers with no JSON", () => new Response("<html>", { status: 500 }), 50],
  ["never answers", () => new Promise<Response>(() => {}), 3000],
] as const)("a time zone request that %s doesn't hold up the file", async (_, answer, wait) => {
  zone = "UTC";
  browserIn("Europe/Zurich");
  zoneAnswer = answer;
  await show();
  await pick("day.gpx");
  await pass(wait);
  await sentFiles(1);
  expect(log).toContain("POST /api/v1/imports/files");
});

test("opened at the help: it has the focus once the screen stands", async () => {
  const scrolled = vi.fn<() => void>();
  Element.prototype.scrollIntoView = scrolled;
  await show("/import#help");
  expect(document.activeElement?.id).toBe("help");
  expect(scrolled).toHaveBeenCalled();
});
