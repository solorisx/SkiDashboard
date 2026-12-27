import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { navigation } from "../api/client";
import type { Polar } from "../api/polar";
import { createQueryClient } from "../app/queryClient";
import { t as importText } from "../messages/import";
import { t } from "../messages/polar";
import { t as settingsText } from "../messages/settings";
import { HISTORY_POLL_MS, LOOK_WAIT_MS, PolarCard } from "./PolarCard";

const NOW = new Date("2026-03-20T12:00:00Z");

const polar = (change: Partial<Polar> = {}): Polar => ({
  connected: true,
  connected_on: "2026-03-01T10:00:00Z",
  last_looked_on: "2026-03-20T10:00:00Z",
  reconnect: false,
  history_running: false,
  history_from: "2016-03-01",
  days: 3,
  removing: false,
  first_import_days: null,
  ...change,
});

/** The fake server. Nothing here goes to Polar. */
let answer: Polar;
let asked = 0;
let posts: string[] = [];
let get: () => Response;
let post: (path: string) => Response | Promise<Response>;
let client = createQueryClient();

const error = (status: number, code: string, headers: Record<string, string> = {}) =>
  Response.json({ error: { code, message: code, fields: [] } }, { status, headers });

async function server(request: Request) {
  const { pathname } = new URL(request.url);
  if (request.method === "POST") {
    posts.push(`${pathname} ${await request.text()}`);
    return post(pathname);
  }
  asked += 1;
  return get();
}

const pass = (ms = 50) => act(() => vi.advanceTimersByTimeAsync(ms));
const card = () => document.querySelector("[data-polar]");
const text = () => card()?.textContent ?? "";
const press = async (name: string, times = 1) => {
  const button = screen.getByRole("button", { name });
  for (let tap = 0; tap < times; tap++) fireEvent.click(button);
  await pass();
};
const hide = async (hidden: boolean) => {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue(hidden ? "hidden" : "visible");
  act(() => void window.dispatchEvent(new Event("visibilitychange")));
  await pass();
};

async function show(change: Partial<Polar> = {}) {
  answer = polar(change);
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <PolarCard />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await pass();
  return view;
}

beforeEach(() => {
  // The card tells times in the device's zone
  vi.stubEnv("TZ", "Europe/Zurich");
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
  asked = 0;
  posts = [];
  get = () => Response.json(answer);
  post = () => new Response(null, { status: 204 });
  client = createQueryClient();
  document.cookie = "csrftoken=first";
  vi.stubGlobal("fetch", server);
});
afterEach(async () => {
  cleanup();
  await hide(false);
  vi.restoreAllMocks();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

test("not connected: what is read, and Connect", async () => {
  await show({ connected: false, last_looked_on: null, days: 0 });
  expect(text()).toContain(t("polar.reads"));
  expect(screen.getByRole("button", { name: t("polar.connect") })).toBeDefined();
  expect(screen.queryByRole("button", { name: t("polar.look") })).toBeNull();
  expect(screen.queryByRole("link")).toBeNull();
});

test("connected: the last look, the button and the way to the settings", async () => {
  await show();
  expect(text()).toContain(t("polar.lastLook", { time: "11:00" }));
  expect(text()).not.toContain(t("polar.history"));
  expect(screen.getByRole("link", { name: t("polar.disconnect") }).getAttribute("href")).toBe("/settings/polar");
});

test("not looked yet, with the history running, without and with a date", async () => {
  await show({ last_looked_on: null, history_running: true, history_from: null });
  expect(text()).toContain(t("polar.never"));
  expect(text()).toContain(t("polar.history"));
  answer = polar({ history_running: true, history_from: "2025-12-03" });
  await pass(HISTORY_POLL_MS);
  expect(text()).toContain(t("polar.historyTo", { date: "3 Dec 2025" }));
});

test("access ended: the warning and Connect again, no look", async () => {
  await show({ reconnect: true });
  expect(text()).toContain(t("polar.ended"));
  expect(screen.getByRole("button", { name: t("strava.connectAgain") })).toBeDefined();
  expect(screen.queryByRole("button", { name: t("polar.look") })).toBeNull();
  expect(screen.getByRole("link").getAttribute("href")).toBe("/settings/polar");
});

test("while the days are deleted no connection is offered, and it is asked until they are gone", async () => {
  await show({ connected: false, removing: true });
  expect(text()).toContain(settingsText("source.removing", { source: "Polar" }));
  expect(screen.queryByRole("button")).toBeNull();
  answer = polar({ connected: false, removing: false, days: 0 });
  await pass(5000);
  expect(screen.getByRole("button", { name: t("polar.connect") })).toBeDefined();
});

test("a 404 hides the card, also over an older answer", async () => {
  client.setQueryData(["polar"], polar());
  get = () => error(404, "not_found");
  await show();
  expect(card()).toBeNull();
});

test("no answer at all: said, with a way to try again", async () => {
  get = () => error(400, "bad");
  await show();
  expect(text()).toContain(t("polar.unknown"));
  get = () => Response.json(answer);
  await press(t("app.retry"));
  expect(text()).toContain(t("polar.never").slice(0, 0) + t("polar.look"));
});

test("Connect: one request for a double tap, then to the address it names", async () => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => undefined);
  post = () => Response.json({ url: "https://auth.polar.invalid/go" });
  await show({ connected: false });
  await press(t("polar.connect"), 2);
  await press(t("polar.connect"));
  expect(posts).toEqual(["/api/v1/polar/connect "]);
  expect(assign).toHaveBeenCalledExactlyOnceWith("https://auth.polar.invalid/go");
});

test.each([
  ["offline", () => Promise.reject(new TypeError("Failed to fetch")), "polar.offline"],
  ["a 500", async () => error(500, "server_error"), "polar.failed"],
] as const)("Connect, %s: said, and it can be tried again", async (_, fails, said) => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => undefined);
  post = fails;
  await show({ connected: false });
  await press(t("polar.connect"));
  expect(screen.getByRole("alert").textContent).toBe(t(said));
  await press(t("polar.connect"));
  expect(posts).toHaveLength(2);
  expect(assign).not.toHaveBeenCalled();
});

test("Look: one request for a double tap, and none more until there is a newer look", async () => {
  await show();
  await press(t("polar.look"), 2);
  await press(t("polar.look"));
  expect(posts).toEqual(['/api/v1/polar/look {"reason":"button"}']);
  expect(text()).toContain(t("polar.looking"));
  answer = polar({ last_looked_on: "2026-03-20T12:00:10Z" });
  // Asked for while the look is waited for
  await pass(HISTORY_POLL_MS);
  expect(text()).not.toContain(t("polar.looking"));
  await press(t("polar.look"));
  expect(posts).toHaveLength(2);
});

test("Look: without a newer look it is given up after 3 minutes, and the asking ends", async () => {
  await show();
  await press(t("polar.look"));
  await pass(LOOK_WAIT_MS - HISTORY_POLL_MS);
  expect(text()).toContain(t("polar.looking"));
  await pass(HISTORY_POLL_MS);
  expect(text()).not.toContain(t("polar.looking"));
  const done = asked;
  await pass(4 * HISTORY_POLL_MS);
  expect(asked).toBe(done);
  await press(t("polar.look"));
  expect(posts).toHaveLength(2);
});

test.each([
  [null, "strava.connectAll", {}],
  [365, "strava.connectLimit", { period: "strava.year" }],
] as const)("before connecting it says how far back the import goes (%s)", async (days, key, params) => {
  await show({ connected: false, first_import_days: days });
  const period = "period" in params ? { period: importText(params.period) } : {};
  expect(text()).toContain(importText(key, period));
});

test("Look, too soon: the time it is allowed, gone once that has come", async () => {
  post = () => error(429, "rate_limited", { "Retry-After": "600" });
  await show();
  await press(t("polar.look"));
  expect(text()).toContain(t("polar.again", { time: "13:10" }));
  await pass(600_000);
  expect(text()).not.toContain(t("polar.again", { time: "13:10" }));
});

test.each([
  ["offline", () => Promise.reject(new TypeError("Failed to fetch")), "polar.offline"],
  ["a 500", async () => error(500, "server_error"), "polar.notLooked"],
] as const)("Look, %s: said", async (_, fails, said) => {
  post = fails;
  await show();
  await press(t("polar.look"));
  expect(screen.getByRole("alert").textContent).toBe(t(said));
  expect(text()).not.toContain(t("polar.looking"));
});

test("Look, 409: the card shows what the server says now", async () => {
  post = () => error(409, "not_connected");
  await show();
  answer = polar({ reconnect: true });
  await press(t("polar.look"));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(text()).toContain(t("polar.ended"));
});

test("while the history runs it asks every 15 s, only when visible, and stops with it", async () => {
  await show({ history_running: true });
  expect(asked).toBe(1);
  await pass(HISTORY_POLL_MS);
  expect(asked).toBe(2);
  await hide(true);
  await pass(4 * HISTORY_POLL_MS);
  expect(asked).toBe(2);
  await hide(false);
  answer = polar();
  await pass(HISTORY_POLL_MS);
  const done = asked;
  await pass(4 * HISTORY_POLL_MS);
  expect(asked).toBe(done);
});

test("polling ends with the card", async () => {
  const view = await show({ history_running: true });
  view.unmount();
  await pass(4 * HISTORY_POLL_MS);
  expect(asked).toBe(1);
});

test("polling ends with a 401", async () => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => undefined);
  await show({ history_running: true });
  get = () => error(401, "not_signed_in");
  await pass(HISTORY_POLL_MS);
  await pass(6 * HISTORY_POLL_MS);
  expect(asked).toBe(2);
  expect(assign).toHaveBeenCalledTimes(1);
});

test("a new last look or a longer history: days, areas and passes are asked again, not before", async () => {
  const dropped = vi.spyOn(client, "invalidateQueries");
  const keys = () => dropped.mock.calls.map(([filters]) => filters?.queryKey?.[0]);
  await show({ history_running: true });
  await pass(HISTORY_POLL_MS);
  expect(keys()).toEqual([]);
  answer = polar({ history_running: true, history_from: "2015-12-01" });
  await pass(HISTORY_POLL_MS);
  expect(keys()).toEqual(["days", "areas", "passes"]);
  dropped.mockClear();
  answer = polar({ history_running: true, history_from: "2015-12-01", last_looked_on: "2026-03-20T12:00:00Z" });
  await pass(HISTORY_POLL_MS);
  expect(keys()).toEqual(["days", "areas", "passes"]);
});
