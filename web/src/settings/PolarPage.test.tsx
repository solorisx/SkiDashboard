/** Polar's page and its row, and what of Polar shows in the app as a whole. Nothing here goes to Polar. */
import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { Polar } from "../api/polar";
import { createQueryClient } from "../app/queryClient";
import { routes } from "../app/routes";
import { t as appText } from "../messages";
import { imports, strava } from "../import/fixtures";
import { t } from "../messages/polar";
import { t as settingsText, tn } from "../messages/settings";

const settings = {
  language: "en",
  languages: ["en"],
  theme: "light",
  time_zone: "Europe/Zurich",
  time_zones: ["Europe/Zurich"],
  season_start: { month: 11, day: 1 },
  excluded_lift_types: [],
  lift_types: [],
  summary_email: true,
  newsletter: false,
};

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

let state: string | undefined;
let answer: Polar;
let sent: string[] = [];
let polarStatus = 200;

async function server(request: Request) {
  const { pathname, search } = new URL(request.url);
  sent.push(`${request.method} ${pathname.replace("/api/v1/", "")}${search}`);
  if (pathname === "/api/v1/me") {
    return Response.json({
      id: 1,
      display_name: "Lea",
      theme: "light",
      time_zone: "Europe/Zurich",
      current_season: "2025-2026",
      read_again: false,
      flags: { beta_tester: false, staff: false },
      ...(state && { polar: state }),
    });
  }
  if (pathname === "/api/v1/polar") {
    if (polarStatus !== 200) return Response.json({ error: { code: "x", message: "x", fields: [] } }, { status: polarStatus });
    if (request.method !== "DELETE") return Response.json(answer);
    answer = { ...answer, connected: false, removing: search === "?days=true" };
    state = "available";
    return new Response(null, { status: 204 });
  }
  if (pathname === "/api/v1/settings") return Response.json(settings);
  if (pathname === "/api/v1/strava") return Response.json(strava());
  if (pathname === "/api/v1/imports") return Response.json(imports());
  return new Response(null, { status: 204 });
}

let router: ReturnType<typeof createMemoryRouter>;
const pass = (ms = 100) => act(() => new Promise((resolve) => setTimeout(resolve, ms)));
const asked = () => sent.filter((line) => line.split(" ")[1]!.startsWith("polar"));
const main = () => document.querySelector("main")!.textContent!;

async function open(path: string) {
  router = createMemoryRouter(routes, { initialEntries: [path] });
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  await pass();
  await vi.waitFor(() => expect(document.querySelector("main h1")).not.toBeNull());
  await pass();
}

beforeEach(() => {
  state = "connected";
  answer = polar();
  sent = [];
  polarStatus = 200;
  window.scrollTo = () => {};
  document.cookie = "csrftoken=first";
  vi.stubGlobal("fetch", server);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test.each([
  ["off", "off"],
  ["an older stored answer without the field", undefined],
])("%s: no word and no request about Polar", async (_, value) => {
  state = value;
  for (const path of ["/settings", "/settings/polar?polar=connected"]) {
    await open(path);
    expect(document.body.textContent).not.toContain("Polar");
    expect(document.title).not.toContain("Polar");
    cleanup();
  }
  await open("/import");
  // The help for files of its watches is there as ever
  expect(document.querySelector("[data-polar]")).toBeNull();
  expect(asked()).toEqual([]);
});

const row = () => document.querySelector("main [data-polar] a");
test.each([
  ["connected", "strava.on"],
  ["available", "strava.off"],
] as const)("the row in the settings, %s", async (value, said) => {
  state = value;
  answer = polar({ connected: value === "connected" });
  await open("/settings");
  await vi.waitFor(() => expect(row()?.textContent).toBe(t("polar.title") + settingsText(said)));
  expect(row()!.getAttribute("href")).toBe("/settings/polar");
});

test("switched off since `/me` was stored: no row, no card, no page", async () => {
  polarStatus = 404;
  await open("/settings");
  expect(main()).not.toContain("Polar");
  cleanup();
  await open("/import");
  expect(document.querySelector("[data-polar]")).toBeNull();
  cleanup();
  await open("/settings/polar");
  expect(main()).toContain(appText("app.notFound"));
});

test.each([
  ["connected", "polar.connected"],
  ["cancelled", "polar.cancelled"],
  ["failed", "polar.failed"],
] as const)("back with ?polar=%s: said once, out of the address, not again after Back", async (value, said) => {
  await open(`/settings/polar?polar=${value}`);
  expect(screen.getByRole("alert").textContent).toBe(t(said));
  expect(router.state.location.search).toBe("");
  expect(router.state.historyAction).toBe("REPLACE");
  await act(() => router.navigate("/settings"));
  await pass();
  await act(() => router.navigate(-1));
  await pass();
  expect(router.state.location.pathname).toBe("/settings/polar");
  expect(main()).not.toContain(t(said));
});

test("?polar=connected says nothing without a connection", async () => {
  state = "available";
  answer = polar({ connected: false });
  await open("/settings/polar?polar=connected");
  expect(main()).not.toContain(t("polar.connected"));
  expect(router.state.location.search).toBe("");
});

test.each(["toString", "nonsense", ""])("?polar=%s is not a known return: nothing said, gone from the address", async (value) => {
  await open(`/settings/polar?polar=${value}`);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(router.state.location.search).toBe("");
});

const disconnect = async () => {
  fireEvent.click(screen.getByRole("button", { name: settingsText("source.disconnect", { source: "Polar" }) }));
  await pass();
};
const yes = async () => {
  fireEvent.click(screen.getByRole("button", { name: settingsText("source.disconnectYes") }));
  await pass();
};
const account = () => screen.queryByRole("link", { name: t("polar.account") });

test("asks first, focus on the safe answer, box ticked; the days go, then /me and /polar are asked anew", async () => {
  await open("/settings/polar");
  expect(main()).toContain(t("polar.reads"));
  expect(screen.queryByRole("button", { name: t("polar.connect") })).toBeNull();
  await disconnect();
  expect(asked()).not.toContain("DELETE polar?days=true");
  expect(document.activeElement?.textContent).toBe(settingsText("source.keep"));
  expect(screen.getByRole<HTMLInputElement>("checkbox").checked).toBe(true);
  sent = [];
  await yes();
  expect(sent.filter((line) => line.startsWith("DELETE"))).toEqual(["DELETE polar?days=true"]);
  expect(sent).toContain("GET me");
  expect(sent).toContain("GET polar");
  expect(main()).toContain(settingsText("source.removing", { source: "Polar" }));
  // Also while the days still go; no new connection until they are gone
  expect(account()?.getAttribute("href")).toBe("https://account.polar.com");
  expect(screen.queryByRole("button", { name: t("polar.connect") })).toBeNull();
  expect(screen.queryByRole("button", { name: t("strava.connectAgain") })).toBeNull();
});

test("without the tick the days stay, and can be deleted later", async () => {
  await open("/settings/polar");
  await disconnect();
  fireEvent.click(screen.getByRole("checkbox"));
  await yes();
  expect(asked()).toContain("DELETE polar");
  expect(main()).toContain(settingsText("source.gone", { source: "Polar" }));
  expect(account()).not.toBeNull();
  expect(screen.getByRole("button", { name: tn("source.delete", 3) })).toBeDefined();
  expect(screen.getByRole("button", { name: t("polar.connect") })).toBeDefined();
});

test("not connected: what is read and Connect, nothing to delete", async () => {
  state = "available";
  answer = polar({ connected: false, days: 0, last_looked_on: null });
  await open("/settings/polar");
  expect(main()).toContain(settingsText("strava.off"));
  expect(screen.getByRole("button", { name: t("polar.connect") })).toBeDefined();
  expect(account()).toBeNull();
  expect(screen.queryByRole("button", { name: /Delete/ })).toBeNull();
});

test("access ended: said, with Connect again and the way to disconnect", async () => {
  answer = polar({ reconnect: true });
  await open("/settings/polar");
  expect(main()).toContain(t("polar.ended"));
  expect(screen.getByRole("button", { name: t("strava.connectAgain") })).toBeDefined();
  expect(screen.getByRole("button", { name: settingsText("source.disconnect", { source: "Polar" }) })).toBeDefined();
});
