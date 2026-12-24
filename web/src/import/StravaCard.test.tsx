import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { navigation } from "../api/client";
import type { Strava } from "../api/strava";
import { createQueryClient } from "../app/queryClient";
import { strava, stravaSync } from "./fixtures";
import { StravaCard } from "./StravaCard";

const NOW = new Date("2026-03-20T12:00:00Z");
const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} };

/** The fake server. Nothing here goes to Strava. */
let answer: Strava;
let asked = 0;
let posts = 0;
let get: () => Response;
let post: () => Response;
let client = createQueryClient();

const error = (status: number, code: string, headers: Record<string, string> = {}) =>
  Response.json({ error: { code, message: code, fields: [] } }, { status, headers });

async function server(request: Request) {
  const { pathname } = new URL(request.url);
  if (pathname === "/api/v1/me") return Response.json(me);
  if (pathname === "/api/v1/strava/sync") {
    posts += 1;
    return post();
  }
  asked += 1;
  return get();
}

const pass = (ms = 50) => act(() => vi.advanceTimersByTimeAsync(ms));
const card = () => document.querySelector("[data-strava]");
const text = () => card()?.textContent ?? "";
const button = (name: string) => screen.queryByRole("button", { name });
const connect = () => screen.queryByRole("img", { name: "Connect with Strava" });
const hide = async (hidden: boolean) => {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue(hidden ? "hidden" : "visible");
  act(() => void window.dispatchEvent(new Event("visibilitychange")));
  await pass();
};

async function show(change: Partial<Strava> = {}) {
  answer = strava(change);
  client.setQueryData(["me"], me);
  const view = render(
    <QueryClientProvider client={client}>
      <StravaCard />
    </QueryClientProvider>,
  );
  await pass();
  return view;
}

const importing = (ok: number, more = {}) => stravaSync({ state: "importing", total: 40, ok, ...more });

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
  asked = 0;
  posts = 0;
  get = () => Response.json(answer);
  post = () => new Response(null, { status: 204 });
  client = createQueryClient();
  document.cookie = "csrftoken=first";
  vi.stubGlobal("fetch", server);
});
afterEach(async () => {
  cleanup();
  await hide(false);
  client.clear();
  vi.useRealTimers();
});

test("can connect: what it brings, and Strava's button back to this screen", async () => {
  await show({ connected: false, last_synced: null });
  expect(text()).toContain("Or connect Strava");
  expect(text()).toContain("The first import takes the last 12 months; use files for older days.");
  const image = connect()!;
  expect(image.getAttribute("src")).toBe("/static/img/btn_strava_connect_with_orange.svg");
  expect(image.getAttribute("height")).toBe("48");
  expect(image.closest("a")!.getAttribute("href")).toBe("/accounts/strava/login/?process=connect&next=/app/import");
  expect(button("Sync now")).toBeNull();
});

test("can connect: with no limit on the first import none is named", async () => {
  await show({ connected: false, first_import_days: null });
  expect(text()).toContain("your older days are imported too");
  expect(text()).not.toContain("12 months");
});

test("no app set up and not linked: no card", async () => {
  await show({ connected: false, can_connect: false });
  expect(card()).toBeNull();
  expect(document.body.textContent).toBe("");
});

test("no app set up: a linked user still sees their state", async () => {
  await show({ can_connect: false });
  expect(text()).toContain("Strava is connected");
  expect(button("Sync now")).not.toBeNull();
});

test("idle: the last sync in the profile's zone, Sync now and the current app's disconnect", async () => {
  await show();
  expect(text()).toContain("Last synced 12:50");
  expect(screen.getByRole("link", { name: "Disconnect in the current app" }).getAttribute("href")).toBe("/accounts/strava/connection/");
  expect(connect()).toBeNull();
  await pass(30_000);
  expect(asked).toBe(1);
});

test("done: the counts, for 10 minutes only", async () => {
  const done = stravaSync({ state: "done", total: 3, ok: 3, failed: 1, skipped: { not_ski: 2, deleted: 0, already_imported: 1 } });
  await show({ sync: done });
  expect(text()).toContain("Done: imported 3, skipped 3 (2 not ski or snowboard, 1 already imported), failed 1");
  cleanup();
  client.clear();
  await show({ sync: done, last_synced: "2026-03-20T11:49:00Z" });
  expect(text()).not.toContain("Done:");
  expect(text()).toContain("Last synced 12:49");
});

test("older days: a line about them", async () => {
  await show({ history: { state: "waiting", resume_at: "2026-03-21T00:00:00Z" } });
  expect(text()).toContain("Older days: today's limit is reached, continuing at 21 Mar 2026, 01:00");
});

test.each([
  ["queued", {}, "Waiting to start"],
  ["listing", {}, "Checking Strava"],
  ["importing", { total: 40, ok: 11, failed: 1 }, "Importing 12 of 40"],
  ["waiting", { resume_at: "2026-03-20T13:05:00Z" }, "Strava is busy, goes on at 14:05"],
] as const)("running, %s", async (state, more, words) => {
  await show({ sync: stravaSync({ state, ...more }) });
  expect(text()).toContain(words);
  const bar = screen.getByRole("progressbar");
  expect(bar.getAttribute("value")).toBe(state === "importing" ? "12" : null);
  expect(button("Sync now")).toBeNull();
  await pass(5000);
  expect(asked).toBe(2);
});

test("a wait whose time has passed is left over: nothing runs", async () => {
  await show({ sync: stravaSync({ state: "waiting", resume_at: "2026-03-20T11:59:00Z" }) });
  expect(text()).not.toContain("Strava is busy");
  expect(screen.queryByRole("progressbar")).toBeNull();
  expect(button("Sync now")).not.toBeNull();
  await pass(20_000);
  expect(asked).toBe(1);
});

test("a watched wait gets a minute to report", async () => {
  await show({ sync: stravaSync({ state: "waiting", resume_at: "2026-03-20T12:00:10Z" }) });
  await pass(30_000);
  expect(screen.queryByRole("progressbar")).not.toBeNull();
  await pass(60_000);
  expect(screen.queryByRole("progressbar")).toBeNull();
});

test.each([
  ["reconnect", "Strava access has expired", true],
  ["not_connected", "Strava is not connected", true],
  ["strava_error", "Strava did not answer, please try again later", false],
] as const)("failed: %s", async (reason, words, again) => {
  await show({ connected: reason !== "not_connected", sync: stravaSync({ state: "failed", reason }) });
  expect(text()).toContain(`Sync failed: ${words}`);
  expect(!!connect()).toBe(again);
  expect(text().includes("Connect again")).toBe(again);
  expect(!!button("Sync now")).toBe(!again);
});

test("polls every 5 s, not while hidden, not once left, and not after 15 minutes", async () => {
  const view = await show({ sync: importing(1) });
  await pass(10_000);
  expect(asked).toBe(3);
  await hide(true);
  await pass(60_000);
  expect(asked).toBe(3);
  await hide(false);
  // Asked at once on coming back
  expect(asked).toBeGreaterThan(3);
  await pass(15 * 60_000);
  expect(text()).toContain("Still syncing. Reload the page to check again.");
  const before = asked;
  await pass(60_000);
  expect(asked).toBe(before);
  view.unmount();
  await pass(60_000);
  expect(asked).toBe(before);
});

test("left while running: no more requests", async () => {
  const view = await show({ sync: importing(1) });
  view.unmount();
  await pass(60_000);
  expect(asked).toBe(1);
});

test("signed out: to sign-in, and no more requests", async () => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => {});
  await show({ sync: importing(1) });
  get = () => error(401, "not_authenticated");
  await pass(5000);
  expect(assign).toHaveBeenCalled();
  await pass(60_000);
  expect(asked).toBe(2);
});

test("a day more fetches days, areas and passes again", async () => {
  const invalidated = vi.spyOn(client, "invalidateQueries");
  const keys = () => invalidated.mock.calls.map(([filter]) => filter!.queryKey![0]).filter((key) => key !== "strava");
  await show({ sync: importing(0) });
  expect(keys()).toEqual([]);
  answer = strava({ sync: importing(1) });
  await pass(5000);
  expect(keys()).toEqual(["days", "areas", "passes"]);
  await pass(5000);
  expect(keys()).toHaveLength(3);
});

test("Sync now twice: one sync, then when the next may start", async () => {
  await show();
  fireEvent.click(button("Sync now")!);
  fireEvent.click(button("Sync now")!);
  answer = strava({ sync: stravaSync({ state: "queued" }) });
  await pass();
  expect(posts).toBe(1);
  expect(text()).toContain("Waiting to start");
  expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Strava is connected" }));
  answer = strava({ sync: stravaSync({ state: "done" }) });
  await pass(5000);
  post = () => error(429, "rate_limited", { "Retry-After": "7500" });
  fireEvent.click(button("Sync now")!);
  await pass();
  expect(text()).toContain("You can sync again at 15:05.");
});

test("a sync that can't be started says so", async () => {
  await show();
  post = () => error(500, "server_error");
  fireEvent.click(button("Sync now")!);
  await pass();
  expect(text()).toContain("The sync couldn't be started.");
});

test("a state that can't be loaded says so, with a retry", async () => {
  get = () => error(400, "bad_request");
  await show();
  expect(text()).toContain("The connection to Strava can't be shown.");
  get = () => Response.json(answer);
  fireEvent.click(button("Try again")!);
  await pass();
  expect(text()).toContain("Strava is connected");
});
