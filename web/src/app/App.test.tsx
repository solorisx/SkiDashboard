import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { navigation, session } from "../api/client";
import { t } from "../messages";
import { createQueryClient } from "./queryClient";
import { routes } from "./routes";
import { navigation as page } from "./worker";

vi.mock("../days/DayMap", () => ({ DayMap: () => null }));

const me = { id: 1, display_name: "Lea", theme: "dark", time_zone: "Europe/Zurich", flags: { beta_tester: false } };

const row = {
  id: 7,
  date: "2026-01-10",
  season: "2025-2026",
  area: { id: 3, name: "Fictive Peak" },
  processed: true,
  lift_rides: 0,
  new: { lifts: 0, pistes: 0 },
  device: null,
};
const day = {
  ...row,
  time_zone: "Europe/Zurich",
  started_at: "2026-01-10T08:00:00Z",
  ended_at: "2026-01-10T14:30:00Z",
  other_areas: [],
  new_in_season: { lifts: 0, pistes: 0 },
  descent: null,
  runs: [],
  badges: [],
  season_pass: null,
  season_pass_id: null,
  corrected: false,
  strava_url: null,
  uncovered_start: null,
};

function show(status: number, body: unknown, path = "/") {
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (pathname === "/api/v1/days") return Response.json({ items: [row], count: 1 });
    if (pathname === "/api/v1/days/7") return Response.json(day);
    if (pathname === "/api/v1/areas") return Response.json([]);
    return Response.json(body, { status });
  });
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={createMemoryRouter(routes, { initialEntries: [path] })} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  document.documentElement.classList.remove("dark");
  // jsdom has no scrolling
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
});
afterEach(cleanup);

test("shows the user and follows the profile theme", async () => {
  show(200, me);
  expect(await screen.findByRole("heading", { name: t("days.title") })).toBeDefined();
  expect(document.documentElement.classList.contains("dark")).toBe(true);
});

test("a day in the list opens its page, at the top and with the focus on its heading", async () => {
  show(200, me);
  fireEvent.click(await screen.findByRole("link", { name: /Fictive Peak/ }));
  const heading = await screen.findByRole("heading", { level: 1, name: t("day.noRides") });
  await vi.waitFor(() => expect(document.activeElement).toBe(heading));
  expect(window.scrollTo).toHaveBeenLastCalledWith(0, 0);
  expect(document.title).toBe("10 Jan 2026 · Fictive Peak – Slopelog");
});

test("the address of a day opens its page", async () => {
  show(200, me, "/days/7");
  expect(await screen.findByRole("heading", { level: 1, name: t("day.noRides") })).toBeDefined();
});

test("an unknown path shows the not-found page", async () => {
  show(200, me, "/nope");
  expect(await screen.findByRole("heading", { level: 1, name: t("app.notFound") })).toBeDefined();
  expect(screen.getByRole("navigation", { name: t("nav.title") })).toBeDefined();
});

test("the tabs lead between the list and More", async () => {
  show(200, me);
  fireEvent.click(await screen.findByRole("link", { name: t("nav.more") }));
  const heading = await screen.findByRole("heading", { level: 1, name: t("nav.more") });
  await vi.waitFor(() => expect(document.activeElement).toBe(heading));
  fireEvent.click(screen.getByRole("link", { name: t("nav.days") }));
  expect(await screen.findByRole("heading", { level: 1, name: t("days.title") })).toBeDefined();
});

test("a 404 from the API links to the current app, without navigation", async () => {
  show(404, {});
  expect((await screen.findByRole("link")).getAttribute("href")).toBe("/home/");
  expect(screen.queryByRole("navigation")).toBeNull();
});

test("other errors offer a retry", async () => {
  show(400, {});
  expect(await screen.findByRole("button", { name: t("app.retry") })).toBeDefined();
});

test("stays on loading while signing in", async () => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => {});
  show(401, {});
  await vi.waitFor(() => expect(assign).toHaveBeenCalled());
  expect(screen.getByText(t("app.loading"))).toBeDefined();
});

test("the address of the areas opens the list, and its tab is there", async () => {
  show(200, { ...me, current_season: "2025-2026" }, "/areas");
  expect(await screen.findByRole("heading", { level: 1, name: t("areas.title") })).toBeDefined();
  expect(screen.getByRole("link", { name: t("nav.areas") }).getAttribute("aria-current")).toBe("page");
});

test("without an answer there is still the navigation, and it leads on", async () => {
  vi.stubGlobal("fetch", async () => {
    throw new TypeError("Failed to fetch");
  });
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={createMemoryRouter(routes, { initialEntries: ["/areas"] })} />
    </QueryClientProvider>,
  );
  expect(await screen.findByRole("alert", undefined, { timeout: 5000 })).toBeDefined();
  expect(screen.getByRole("navigation", { name: t("nav.title") })).toBeDefined();
}, 10_000);

test("an account off the list gets no navigation", async () => {
  show(404, { error: { code: "not_found", message: "Not found", fields: [] } });
  expect(await screen.findByRole("heading", { name: t("app.unavailable") })).toBeDefined();
  expect(screen.queryByRole("navigation")).toBeNull();
});

test("keeps the theme for the worker's built-in page", async () => {
  show(200, me);
  await screen.findByRole("heading", { name: t("days.title") });
  expect(localStorage.getItem("slopelog-theme")).toBe("dark");
});

const visible = () => document.documentElement.style.visibility !== "hidden";

describe("the page starts again, with nothing on it", () => {
  let reload: ReturnType<typeof vi.fn<() => void>>;
  let ended: ReturnType<typeof vi.fn<() => void>>;

  beforeEach(async () => {
    reload = vi.spyOn(page, "reload").mockImplementation(() => {}) as typeof reload;
    ended = vi.spyOn(session, "ended").mockImplementation(() => sessionStorage.setItem("import-unsent:1", "1")) as typeof ended;
    show(200, me);
    await screen.findByRole("heading", { name: t("days.title") });
  });
  afterEach(() => {
    document.documentElement.style.visibility = "";
    localStorage.clear();
    sessionStorage.clear();
  });

  const state = () => [reload.mock.calls.length, ended.mock.calls.length, visible(), sessionStorage.length];
  const RESTARTED = [1, 1, false, 0];
  const AS_BEFORE = [0, 0, true, 0];

  test("when the server had everything deleted", () => {
    localStorage.clear();
    window.dispatchEvent(new StorageEvent("storage", { key: null }));
    expect(state()).toEqual(RESTARTED);
  });

  test.each([null, "2"])("when another tab changed the owner to %s", (owner) => {
    if (owner) localStorage.setItem("slopelog-owner", owner);
    else localStorage.removeItem("slopelog-owner");
    window.dispatchEvent(new StorageEvent("storage", { key: "slopelog-owner", newValue: owner }));
    expect(state()).toEqual(RESTARTED);
  });

  test("but not for other keys, nor when it is the same user", () => {
    window.dispatchEvent(new StorageEvent("storage", { key: "sidebarCollapsed", newValue: "1" }));
    window.dispatchEvent(new StorageEvent("storage", { key: "slopelog-owner", newValue: "1" }));
    expect(state()).toEqual(AS_BEFORE);
  });

  test("when the browser brings back the page as it was, hidden since it was left", () => {
    window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true }));
    expect(visible()).toBe(false);
    window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
    expect(state()).toEqual(RESTARTED);
  });

  test("but not at its first start", () => {
    window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: false }));
    expect(state()).toEqual(AS_BEFORE);
  });
});
