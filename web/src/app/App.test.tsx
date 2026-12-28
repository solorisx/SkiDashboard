import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createBrowserRouter, createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { ApiError, navigation, session } from "../api/client";
import { meQuery } from "../api/me";
import { t } from "../messages";
import { t as settingsText } from "../messages/settings";
import { offline } from "../offline/state";
import { fakeDevice } from "./fakeDevice";
import { createQueryClient } from "./queryClient";
import { routes } from "./routes";
import { navigation as page } from "./worker";

vi.mock("../days/DayMap", () => ({ DayMap: () => null }));

const me = { id: 1, display_name: "Lea", theme: "dark", time_zone: "Europe/Zurich", flags: { beta_tester: false, staff: true }, polar: "available" };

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

let client = createQueryClient();

/** From now on this is what /me says. */
function answerMe(body: unknown, status = 200) {
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (pathname === "/api/v1/days") return Response.json({ items: [row], count: 1 });
    if (pathname === "/api/v1/season") return Response.json({ now: { days: 0 }, before: null });
    if (pathname === "/api/v1/days/7") return Response.json(day);
    if (pathname === "/api/v1/areas") return Response.json([]);
    return Response.json(body, { status });
  });
}

function show(status: number, body: unknown, path = "/") {
  answerMe(body, status);
  client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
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

test("a marked device's theme is on the page and kept for the built-in page, and each switch is told once", async () => {
  localStorage.setItem("slopelog-theme-device", "1");
  const device = fakeDevice(false);
  const sent: unknown[] = [];
  show(200, me);
  const answer = window.fetch;
  vi.stubGlobal("fetch", async (request: Request) => {
    if (request.method !== "PATCH") return answer(request);
    sent.push(await request.json());
    return Response.json({});
  });
  await screen.findByRole("heading", { name: t("days.title") });
  expect(document.documentElement.classList.contains("dark")).toBe(false);
  await vi.waitFor(() => expect(sent).toEqual([{ theme: "light" }]));
  expect(localStorage.getItem("slopelog-theme")).toBe("light");
  act(() => device.set(true));
  expect(document.documentElement.classList.contains("dark")).toBe(true);
  await vi.waitFor(() => expect(sent).toEqual([{ theme: "light" }, { theme: "dark" }]));
  // The app draws anew on another screen, and nothing more is sent
  fireEvent.click(screen.getAllByRole("link", { name: t("nav.areas") })[0]!);
  await screen.findByRole("heading", { level: 1, name: t("areas.title") });
  await act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));
  expect(sent).toHaveLength(2);
  localStorage.clear();
});

/** Started again; the note of the files that weren't sent is kept for the next sign-in, or not. */
const restarted = (note: boolean) => [1, 1, false, note ? "1" : null];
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

  const state = () => [reload.mock.calls.length, ended.mock.calls.length, visible(), sessionStorage.getItem("import-unsent:1")];
  const AS_BEFORE = [0, 0, true, null];

  test("when the server had everything deleted", () => {
    localStorage.clear();
    window.dispatchEvent(new StorageEvent("storage", { key: null }));
    expect(state()).toEqual(restarted(false));
  });

  test.each([null, "2"])("when another tab changed the owner to %s", (owner) => {
    if (owner) localStorage.setItem("slopelog-owner", owner);
    else localStorage.removeItem("slopelog-owner");
    window.dispatchEvent(new StorageEvent("storage", { key: "slopelog-owner", newValue: owner }));
    expect(state()).toEqual(restarted(true));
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
    expect(state()).toEqual(restarted(true));
  });

  test("without the note when the user signed out before the browser brought it back", () => {
    localStorage.clear();
    window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
    expect(state()).toEqual(restarted(false));
  });

  test("when /me names somebody else than the one whose days are shown", async () => {
    await act(() => client.refetchQueries({ queryKey: ["me"] }));
    expect(state()).toEqual(AS_BEFORE);
    answerMe({ ...me, id: 2 });
    void client.refetchQueries({ queryKey: ["me"] });
    await vi.waitFor(() => expect(state()).toEqual(restarted(false)));
  });

  test("but not when everything loaded has been forgotten with the user", async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    vi.stubGlobal("fetch", async () => {
      await held;
      return Response.json({ ...me, id: 2 });
    });
    void client.resetQueries();
    await screen.findByText(t("app.loading"));
    answerMe({ ...me, id: 2 });
    release();
    await screen.findByRole("heading", { name: t("days.title") });
    expect(state()).toEqual(AS_BEFORE);
  });

  test("but not at its first start", () => {
    window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: false }));
    expect(state()).toEqual(AS_BEFORE);
  });
});

test("a day opened from the list: the link up goes back, not on to another entry", async () => {
  answerMe(me);
  window.history.replaceState(null, "", "/");
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={createBrowserRouter(routes)} />
    </QueryClientProvider>,
  );
  fireEvent.click(await screen.findByRole("link", { name: /10 Jan/ }));
  await vi.waitFor(() => expect(window.history.state.idx).toBe(1));
  fireEvent.click(await screen.findByRole("link", { name: t("days.title") }));
  await vi.waitFor(() => expect([window.location.pathname, window.history.state.idx]).toEqual(["/", 0]));
});

test("an entry pushed with the same path is remembered too", async () => {
  answerMe(me);
  window.history.replaceState(null, "", "/");
  const router = createBrowserRouter(routes);
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  await screen.findByRole("link", { name: /10 Jan/ });
  await act(() => router.navigate("/?again"));
  fireEvent.click(await screen.findByRole("link", { name: /10 Jan/ }));
  await vi.waitFor(() => expect(window.history.state.idx).toBe(2));
  fireEvent.click(await screen.findByRole("link", { name: t("days.title") }));
  await vi.waitFor(() => expect([window.location.search, window.history.state.idx]).toEqual(["?again", 1]));
});

const firstControl = () => document.querySelector("main")?.querySelector("a, button, input, select, textarea");

// Criteria 2 and 3, over the app's own routes
describe.each([
  ["while loading", () => new Promise<Response>(() => {})],
  ["after a failure", async () => Response.json({}, { status: 400 })],
  ["for something that is gone", async () => Response.json({ error: { code: "not_found", message: "no", fields: [] } }, { status: 404 })],
])("%s", (_, answer) => {
  test.each([
    "/days/7",
    "/days/7/fix",
    "/days/7/pistes",
    "/season",
    "/areas/most-ridden",
    "/areas/3",
    "/areas/3/lifts/1",
    "/areas/3/pistes/1",
    "/passes/without",
    "/passes/new",
    "/passes/7",
    "/passes/7/edit",
    "/trips",
    "/trips/5",
    "/import",
    "/feedback",
    "/settings",
    "/settings/deleted-days",
    "/settings/strava",
    "/settings/polar",
  ])("%s starts with its link one level up", async (path) => {
    vi.stubGlobal("fetch", async (request: Request) => (new URL(request.url).pathname === "/api/v1/me" ? Response.json(me) : answer()));
    client = createQueryClient();
    render(
      <QueryClientProvider client={client}>
        <RouterProvider router={createMemoryRouter(routes, { initialEntries: [path] })} />
      </QueryClientProvider>,
    );
    // The screen's part and its answers come first
    await act(() => new Promise((resolve) => setTimeout(resolve, 100)));
    await vi.waitFor(() => expect(firstControl()).not.toBeNull());
    expect(firstControl()?.tagName).toBe("A");
    expect(["/", "/days/7", "/areas", "/areas/3", "/passes", "/passes/7", "/trips", "/more", "/settings"]).toContain(firstControl()?.getAttribute("href"));
    // Where there is a heading yet, it has the focus
    await vi.waitFor(() => expect(document.activeElement).toBe(document.querySelector("main h1") ?? document.body));
  });
});

test.each([
  ["offline", "app.offline"],
  ["server", "app.unreachable"],
] as const)("who is signed in isn't stored and can't be asked (%s): a sentence says so", async (code, text) => {
  vi.stubGlobal("fetch", () => Promise.reject(new ApiError(0, { code, message: code, fields: [] })));
  client = createQueryClient();
  client.setDefaultOptions({ queries: { retry: false } });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={createMemoryRouter(routes)} />
    </QueryClientProvider>,
  );
  expect(await screen.findByRole("heading", { level: 1, name: t(text) })).toBeDefined();
  expect(screen.getByRole("button", { name: t("app.retry") })).toBeDefined();
});

test("while the server is waited for, the line is above Loading", async () => {
  vi.stubGlobal("fetch", () => new Promise<Response>(() => {}));
  client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={createMemoryRouter(routes)} />
    </QueryClientProvider>,
  );
  expect(screen.queryByText("Connecting to Slopelog…")).toBeNull();
  act(() => offline.set({ down: "waiting", oldest: {} }));
  const line = await screen.findByText("Connecting to Slopelog…");
  expect(line.compareDocumentPosition(screen.getByText(t("app.loading"))) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  act(() => offline.set({ down: null, oldest: {} }));
});

const settings = {
  language: "en",
  languages: ["en"],
  season_start: { month: 7, day: 1 },
  time_zones: ["Europe/Zurich", "UTC"],
  lift_types: [],
  excluded_lift_types: [],
  theme: "dark",
  summary_email: false,
  newsletter: false,
};

/** What is sent as the zone; `/me` says UTC until the server has stored it, where it does. */
function zones(setting: string, stores: boolean, path = "/", answered: Promise<void> = Promise.resolve()) {
  const sent: string[] = [];
  let zone = setting;
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (pathname === "/api/v1/settings/detected-time-zone") {
      const { time_zone } = (await request.json()) as { time_zone: string };
      sent.push(time_zone);
      await answered;
      if (stores) zone = time_zone;
      return Response.json({ updated: stores });
    }
    if (pathname === "/api/v1/days") return Response.json({ items: [row], count: 1 });
    if (pathname === "/api/v1/season") return Response.json({ now: { days: 0 }, before: null });
    if (pathname === "/api/v1/settings") {
      // As from a server, not at once: what the page shows meanwhile is drawn
      await new Promise((resolve) => setTimeout(resolve, 20));
      return Response.json({ ...settings, time_zone: zone });
    }
    return Response.json({ ...me, time_zone: zone });
  });
  client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={createMemoryRouter(routes, { initialEntries: [path] })} />
    </QueryClientProvider>,
  );
  return { sent, zone: () => client.getQueryData(meQuery.queryKey)?.time_zone };
}

describe("an account without a time zone", () => {
  beforeEach(() => void vi.stubEnv("TZ", "Europe/Zurich"));
  afterEach(() => void vi.unstubAllEnvs());

  test("gets the device's at the start, and what is shown follows without a reload", async () => {
    const { sent, zone } = zones("UTC", true);
    await vi.waitFor(() => expect(zone()).toBe("Europe/Zurich"));
    expect(sent).toEqual(["Europe/Zurich"]);
  });

  test("what is being changed in the settings stays when the answer comes late", async () => {
    let give!: () => void;
    const answered = new Promise<void>((resolve) => (give = resolve));
    const { sent } = zones("UTC", true, "/settings", answered);
    const month = (await screen.findByLabelText(settingsText("settings.month"))) as HTMLSelectElement;
    fireEvent.change(month, { target: { value: "9" } });
    await vi.waitFor(() => expect(sent).toHaveLength(1));
    give();
    await vi.waitFor(() => expect(screen.getByLabelText(settingsText("settings.zone"))).toHaveProperty("value", "Europe/Zurich"));
    expect(screen.getByLabelText(settingsText("settings.month"))).toBe(month);
    expect(month.value).toBe("9");
  });

  test("keeps a UTC that was saved: asked once, refused by the server", async () => {
    const { sent, zone } = zones("UTC", false);
    await vi.waitFor(() => expect(sent).toEqual(["Europe/Zurich"]));
    await screen.findByRole("link", { name: /Fictive Peak/ });
    expect(sent).toHaveLength(1);
    expect(zone()).toBe("UTC");
  });

  test.each([
    ["a saved zone", "Europe/London", () => {}],
    ["a device on UTC", "UTC", () => vi.stubEnv("TZ", "Etc/UTC")],
    ["no signal", "UTC", () => void vi.spyOn(navigator, "onLine", "get").mockReturnValue(false)],
  ])("nothing is sent with %s", async (_name, setting, given) => {
    given();
    const { sent } = zones(setting, true);
    await screen.findByRole("heading", { name: t("days.title") });
    // The part that sends is loaded on demand: had it been asked for, it would be here now
    await import("./detectZone");
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(sent).toEqual([]);
    vi.restoreAllMocks();
  });
});

const credits = () => screen.queryAllByText(t("app.polarCredit"));

test.each(["/", "/days/7", "/more", "/feedback", "/nowhere"])("%s: with a day from Polar it is credited once, above the feedback link", async (path) => {
  show(200, { ...me, polar: "off", polar_days: true }, path);
  await vi.waitFor(() => expect(credits()).toHaveLength(1));
  const feedback = screen.queryByRole("link", { name: t("feedback.link") });
  expect(feedback === null).toBe(path === "/feedback");
  // In one paragraph, the credit first
  expect(credits()[0]!.nextElementSibling).toBe(feedback);
});

test.each(["/", "/feedback"])("%s: without one Polar is nowhere named", async (path) => {
  show(200, { ...me, polar: "connected", polar_days: false }, path);
  await screen.findAllByRole("navigation");
  expect(credits()).toEqual([]);
});
