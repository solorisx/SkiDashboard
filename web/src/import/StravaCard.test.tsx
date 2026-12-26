import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigationType } from "react-router";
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

/** Where the card's router is, and how it got there. */
function Where() {
  const { search } = useLocation();
  return <i data-at={useNavigationType()}>{search}</i>;
}
const at = () => {
  const found = document.querySelector("[data-at]")!;
  return { search: found.textContent, type: found.getAttribute("data-at") };
};

async function show(change: Partial<Strava> = {}, address = "/import") {
  answer = strava(change);
  client.setQueryData(["me"], me);
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[address]}>
        <Where />
        <StravaCard />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await pass();
  return view;
}

const importing = (ok: number, more = {}) => stravaSync({ state: "importing", total: 40, ok, ...more });

beforeEach(() => {
  // The card tells times in the device's zone
  vi.stubEnv("TZ", "Europe/Zurich");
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
  vi.unstubAllEnvs();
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

test.each([
  ["the setting never set", "UTC", "Europe/Zurich", "2026-03-20T11:50:00Z", "12:50"],
  ["another saved setting", "Europe/Zurich", "America/New_York", "2026-03-20T11:50:00Z", "07:50"],
  ["a saved UTC, summer time", "UTC", "Europe/Zurich", "2026-07-01T10:00:00Z", "1 Jul 2026, 12:00"],
])("the last sync is told in the device's zone, %s", async (_name, setting, device, last_synced, told) => {
  vi.stubEnv("TZ", device);
  client.setQueryData(["me"], { ...me, time_zone: setting });
  await show({ last_synced });
  expect(text()).toContain(`Last synced ${told}`);
});

test("idle: the last sync, Sync now and the way to disconnect", async () => {
  await show();
  expect(text()).toContain("Last synced 12:50");
  expect(screen.getByRole("link", { name: "Disconnect Strava" }).getAttribute("href")).toBe("/settings/strava");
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
  // A bar only where there is something to count
  expect(screen.queryByRole("progressbar")?.getAttribute("value")).toBe(state === "importing" ? "12" : undefined);
  expect(button("Sync now")).toBeNull();
  await pass(5000);
  expect(asked).toBe(2);
});

test("a wait whose time has passed is left over: nothing runs", async () => {
  await show({ sync: stravaSync({ state: "waiting", resume_at: "2026-03-20T11:59:00Z" }) });
  expect(text()).not.toContain("Strava is busy");
  expect(button("Sync now")).not.toBeNull();
  await pass(20_000);
  expect(asked).toBe(1);
});

test("a watched wait gets a minute to report", async () => {
  await show({ sync: stravaSync({ state: "waiting", resume_at: "2026-03-20T12:00:10Z" }) });
  await pass(30_000);
  expect(text()).toContain("Strava is busy");
  await pass(60_000);
  expect(text()).not.toContain("Strava is busy");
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

const states = ["idle", "queued", "listing", "importing", "waiting", "done", "failed"] as const;
const reasons = [null, "reconnect", "not_connected", "strava_error"] as const;
const combinations = [true, false].flatMap((connected) =>
  [true, false].flatMap((can_connect) =>
    states.flatMap((state) => reasons.map((reason) => ({ connected, can_connect, state, reason }))),
  ),
);

const RUNNING_WORDS = {
  queued: "Waiting to start",
  listing: "Checking Strava",
  importing: "Importing 0 of 2",
  waiting: "Strava is busy, goes on at 14:05",
} as Record<string, string>;
const NO_APP = "Connecting Strava isn't possible at the moment.";

/** The one main action of a card, or the sentence that says why it has none. */
function wayOn({ connected, can_connect, state, reason }: (typeof combinations)[number]) {
  if (!connected) return can_connect ? "connect" : "no card";
  if (RUNNING_WORDS[state]) return RUNNING_WORDS[state];
  if (state === "failed" && (reason === "reconnect" || reason === "not_connected")) return can_connect ? "connect" : NO_APP;
  return "sync";
}

test.each(combinations)("a way on: %o", async (combination) => {
  const { connected, can_connect, state, reason } = combination;
  await show({ connected, can_connect, sync: stravaSync({ state, reason, total: 2, resume_at: "2026-03-20T13:05:00Z" }) });
  const found = [
    ...(card() ? [] : ["no card"]),
    ...(connect() ? ["connect"] : []),
    ...(button("Sync now") ? ["sync"] : []),
    ...[...Object.values(RUNNING_WORDS), NO_APP].filter((sentence) => text().includes(sentence)),
  ];
  // A connect card for a user without a link says nothing of a sync
  expect(found).toEqual([wayOn(combination)]);
});

test.each([
  ["done", { ok: 1 }, "Done: imported 1"],
  ["failed", { reason: "strava_error" }, "Sync failed: Strava did not answer"],
] as const)("announced: %s appears in the region that was there while it ran", async (state, more, words) => {
  await show({ sync: importing(0) });
  const region = screen.getByRole("status");
  expect(region.textContent).toContain("Importing 0 of 40");
  answer = strava({ sync: stravaSync({ state, ...more }) });
  await pass(5000);
  expect(screen.getByRole("status")).toBe(region);
  expect(region.textContent).toContain(words);
});

test("when the next sync may start is said until then, and not beside a running one", async () => {
  await show();
  post = () => error(429, "rate_limited", { "Retry-After": "60" });
  fireEvent.click(button("Sync now")!);
  await pass();
  expect(text()).toContain("You can sync again at");
  await pass(61_000);
  expect(text()).not.toContain("You can sync again");
  fireEvent.click(button("Sync now")!);
  // Another tab has started one
  answer = strava({ sync: importing(3) });
  await pass();
  expect(text()).toContain("Importing 3 of 40");
  expect(text()).not.toContain("You can sync again");
});

test("what an earlier sync brought marks nothing stale again, on no visit", async () => {
  const invalidated = vi.spyOn(client, "invalidateQueries");
  const done = { sync: stravaSync({ state: "done", total: 5, ok: 5 }) };
  const view = await show(done);
  view.unmount();
  await show(done);
  expect(invalidated).not.toHaveBeenCalled();
});

test("a sync that ended while away marks them once", async () => {
  const view = await show({ sync: importing(0) });
  view.unmount();
  const invalidated = vi.spyOn(client, "invalidateQueries");
  await show({ sync: stravaSync({ state: "done", total: 40, ok: 40 }) });
  expect(invalidated.mock.calls.map(([filter]) => filter!.queryKey![0])).toEqual(["days", "areas", "passes"]);
});

test("says that Strava didn't allow reading, with its button to connect again", async () => {
  await show({ missing: ["read"] });
  expect(text()).toContain("Slopelog can't read your days.");
  expect(connect()).not.toBeNull();
});

const UNWRITTEN = "Slopelog can't write to Strava at the moment. Switch it on in the settings.";

test("says once that writing is off, with the way to the settings", async () => {
  await show({ missing: ["write"] });
  expect(text().split(UNWRITTEN)).toHaveLength(2);
  expect(screen.getByRole("link", { name: "in the settings" }).getAttribute("href")).toBe("/settings/strava");
  // The import needs no writing: no button of Strava's
  expect(connect()).toBeNull();
});

test.each([
  ["reading is missing too", { missing: ["read", "write"] }],
  ["nothing is missing", { missing: [] }],
  ["there is no link", { connected: false, missing: ["write"] }],
] as const)("says nothing of writing when %s", async (_, change) => {
  await show(change as unknown as Partial<Strava>);
  expect(text()).not.toContain("can't write");
});

const OTHER = "This Strava account is connected to another Slopelog account. Sign in with that one, or write to us.";
const CANCELLED = "Connecting was cancelled at Strava. Nothing was changed.";

const SECOND =
  "You're signed in at Strava with another account than the one connected here. Sign in there with that one, or disconnect Strava here first.";

test.each([
  ["other", OTHER],
  ["cancelled", CANCELLED],
  ["second", SECOND],
])("?strava=%s is told under the title, with and without a link, and taken out of the address", async (why, words) => {
  for (const connected of [true, false]) {
    const view = await show({ connected }, `/import?shared=0&strava=${why}`);
    expect(screen.getByRole("alert").textContent).toBe(words);
    expect(card()!.querySelector("h2 + p")).toBe(screen.getByRole("alert"));
    expect(at()).toEqual({ search: "?shared=0", type: "REPLACE" });
    view.unmount();
    client.clear();
  }
});

test("another account: the words lead to feedback", async () => {
  await show({}, "/import?strava=other");
  expect(screen.getByRole("link", { name: "write to us" }).getAttribute("href")).toBe("/feedback");
});

test("read while the card still loads, and said when it is there", async () => {
  let release: (() => void) | undefined;
  const held = new Promise<void>((done) => (release = done));
  vi.stubGlobal("fetch", async (request: Request) => {
    if (!request.url.endsWith("/me")) await held;
    return server(request);
  });
  await show({}, "/import?strava=cancelled");
  expect(card()).toBeNull();
  expect(at().search).toBe("");
  release!();
  await pass();
  expect(text()).toContain(CANCELLED);
  // It stays while the page is shown
  await pass(60_000);
  expect(text()).toContain(CANCELLED);
});

test.each(["", "?strava=", "?strava=else", "?strava=constructor"])("%s says nothing", async (search) => {
  await show({}, `/import${search}`);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(at().search).toBe("");
});
