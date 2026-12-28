import { QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { api, type ApiError, live, session } from "../api/client";
import { signedInAs } from "../api/imports";
import { createQueryClient } from "../app/queryClient";
import { offline } from "./state";
import { ASK_MS, dropOlder, keep, LIMIT, MAX_AGE_MS, MOST_OF_SEASONS, SHAPE, stored as lookUp, sweep, WAIT_MS } from "./store";
import { cacheOf, claim, MARK, wipe } from "./wipe";

/** The browser's caches, in memory. `onPut` runs in the middle of a write. */
class FakeCache {
  entries = new Map<string, Response>();
  async put(url: string, response: Response) {
    await onPut();
    this.entries.set(url, response);
  }
  async match(url: string) {
    return this.entries.get(url)?.clone();
  }
  async matchAll() {
    return [...this.entries.values()].map((entry) => entry.clone());
  }
  async keys() {
    return [...this.entries.keys()].map((url) => ({ url }));
  }
  async delete(url: string) {
    return this.entries.delete(url);
  }
}
let all: Map<string, FakeCache>;
/** The entry files that a worker has stored, below the asset folder. */
let programs: Set<string>;
let onPut: () => void | Promise<void>;
let server: (request: Request) => Promise<Response>;
const asked: string[] = [];
const back = vi.fn<() => void>();

const DAYS = "/api/v1/days";
const at = (path: string) => window.location.origin + path;
const storedPaths = () => [...all.values()].flatMap((cache) => [...cache.entries.keys()]).map((url) => url.slice(window.location.origin.length));
const settle = () => vi.advanceTimersByTimeAsync(0);

/** As the server answers user `id`; shared answers name nobody. */
const answerOf = (id: number | null, body: unknown, status = 200) =>
  Response.json(body, { status, headers: id ? { "X-Slopelog-User": String(id) } : {} });
const online = (id: number, text: string) => async (request: Request) =>
  request.url.endsWith("/me") ? answerOf(id, { id }) : answerOf(id, [text]);
const noNetwork = () => Promise.reject(new TypeError("Failed to fetch"));
const refuse = () => Promise.reject(new DOMException("refused", "SecurityError"));
const silent = () => new Promise<Response>(() => {});

const read = async (path: "/api/v1/days" | "/api/v1/areas" = DAYS) => (await api.GET(path)).data as unknown;

beforeEach(async () => {
  vi.useFakeTimers({ now: new Date("2026-03-12T13:05:00Z") });
  localStorage.clear();
  sessionStorage.clear();
  document.cookie = "csrftoken=one";
  window.history.replaceState(null, "", "/app/");
  all = new Map();
  programs = new Set();
  onPut = () => {};
  asked.length = 0;
  vi.stubGlobal("caches", {
    open: async (name: string) => all.get(name) ?? all.set(name, new FakeCache()).get(name)!,
    match: async (url: string, { cacheName }: { cacheName?: string }) =>
      cacheName ? all.get(cacheName)?.match(url) : programs.has(url.replace(at("/static/app/assets/"), "")) || undefined,
    keys: async () => [...all.keys()],
    delete: async (name: string) => all.delete(name),
  });
  vi.stubGlobal("fetch", (request: Request) => {
    asked.push(new URL(request.url).pathname);
    return Promise.race([
      server(request),
      new Promise<never>((_resolve, reject) => request.signal.addEventListener("abort", () => reject(request.signal.reason))),
    ]);
  });
  offline.back = back;
  back.mockClear();
  server = online(1, "live");
  await claim(1, false);
});
afterEach(async () => {
  localStorage.removeItem(MARK);
  // Back online, so that nothing goes on asking
  server = online(1, "live");
  if (offline.now().down) await api.GET("/api/v1/me").catch(() => {});
  // A question left open is given up
  await vi.advanceTimersByTimeAsync(20_000);
  // The last answer lies in the past of the next test: a fresh one would excuse its 502s
  vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
  localStorage.clear();
  await claim(1, false);
  await api.GET("/api/v1/me").catch(() => {});
  await settle();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

test("what is stored, and what isn't", async () => {
  const yes = ["me", "map-config", "season", "seasons", "areas?season=2024-2025", "areas/totals?season=2023-2024", "days?page=1&page_size=50&lift_id=1&season=2024-2025", "days", "days?page=1&page_size=50", "days/7", "days/7/map", "areas", "areas?season=2025-2026"];
  yes.push("areas/totals", "areas/most-ridden", "areas/most-ridden?season=2025-2026", "areas/3/map", "areas/3/ridden", "areas/3/ridden?season=2025-2026");
  yes.push("trips", "trips/5", "recap?season=2025-2026", "badges");
  const no = ["settings", "passes", "imports", "strava", "days/7/rides", "days/7/runs/2/lifts", "areas/next?date=2026-03-12", "areas?q=peak"];
  no.push("areas?season=2025-2026&q=peak", "networks", "meadow");
  // Every number of days tried is an address of its own
  no.push("pass-comparison?season=2025-2026", "pass-comparison/next?basis=2025-2026&days=1%3A30");
  server = async (request) => answerOf(/config|3\/map/.test(request.url) ? null : 1, { id: 1 });
  for (const path of [...yes, ...no]) await api.GET(`/api/v1/${path}` as typeof DAYS);
  await settle();
  expect(storedPaths().toSorted()).toEqual(yes.map((path) => `/api/v1/${path}`).toSorted());
  expect([...all.keys()]).toEqual([cacheOf("1")]);
});

test.each([400, 401, 403, 404, 500, 502])("a %i isn't stored, and but for 502 not replaced; what is refused or gone goes", async (status) => {
  await read();
  await settle();
  server = async () => answerOf(1, { error: { code: "no", message: "no", fields: [] } }, status);
  const result = await read().catch((error: ApiError) => error.status);
  expect(result).toEqual(status === 502 ? ["live"] : status);
  await settle();
  const entry = await all.get(cacheOf("1"))?.match(at(DAYS));
  // A 401 deletes everything
  expect(await entry?.json()).toEqual([401, 403, 404].includes(status) ? undefined : ["live"]);
});

test("another's answer is neither stored nor shown: the device is cleared, and the page starts again", async () => {
  await read();
  await settle();
  const other = vi.spyOn(session, "other").mockImplementation(() => {});
  const through = vi.fn<() => void>();
  for (const status of [200, 404]) {
    localStorage.setItem("slopelog-owner", "1");
    server = async () => answerOf(2, ["theirs"], status);
    void read().then(through, through);
    await settle();
    expect([...all.keys()]).toEqual([]);
    expect(localStorage.getItem("slopelog-owner")).toBeNull();
  }
  expect(other).toHaveBeenCalledTimes(2);
  expect(through).not.toHaveBeenCalled();
});

test("somebody else has signed in while the page was open: also /me itself starts it again", async () => {
  await read();
  await settle();
  const other = vi.spyOn(session, "other").mockImplementation(() => {});
  const through = vi.fn<() => void>();
  server = noNetwork;
  await read();
  server = online(2, "theirs");
  window.dispatchEvent(new Event("online"));
  void api.GET("/api/v1/me", { fetch: live }).then(through, through);
  await settle();
  expect(other).toHaveBeenCalled();
  expect(through).not.toHaveBeenCalled();
  expect([[...all.keys()], localStorage.getItem("slopelog-owner")]).toEqual([[], null]);
});

test("an answer that names nobody doesn't start the page again, and isn't stored as somebody's", async () => {
  const other = vi.spyOn(session, "other");
  server = async () => answerOf(null, ["whose?"]);
  expect(await read()).toEqual(["whose?"]);
  await settle();
  expect(other).not.toHaveBeenCalled();
  expect(storedPaths()).toEqual([]);
});

test.each([
  ["signed out", () => localStorage.removeItem("slopelog-owner")],
  ["somebody else has signed in", () => localStorage.setItem("slopelog-owner", "2")],
  ["signed out without a signal", () => localStorage.setItem(MARK, "one")],
])("%s before or while it is written: nothing stays", async (_, leave) => {
  onPut = leave;
  await keep(at(DAYS), answerOf(1, ["late"]));
  expect([...all.keys()]).toEqual([]);
  onPut = () => {};
  await keep(at(DAYS), answerOf(1, ["late"]));
  expect([...all.keys()]).toEqual([]);
});

test("a late answer about somebody else isn't stored, and deletes nothing", async () => {
  await keep(at(DAYS), answerOf(1, ["mine"]));
  await keep(at(DAYS), answerOf(2, ["theirs"]));
  await keep(at(DAYS), answerOf(2, {}, 404));
  await keep(at("/api/v1/areas"), answerOf(2, ["theirs"]));
  expect(storedPaths()).toEqual([DAYS]);
  expect(await (await all.get(cacheOf("1"))!.match(at(DAYS)))!.json()).toEqual(["mine"]);
});

test("signed out while the stored answer is read: it isn't shown", async () => {
  await read();
  await settle();
  server = noNetwork;
  const cache = all.get(cacheOf("1"))!;
  const match = cache.match.bind(cache);
  cache.match = async (url) => {
    const hit = await match(url);
    localStorage.removeItem("slopelog-owner");
    return hit;
  };
  await expect(read()).rejects.toThrow("Failed to fetch");
});

test("a day that is gone takes its map along, and no other day", async () => {
  for (const path of ["days", "days/7", "days/7/map", "days/70", "days/70/map"]) await keep(at(`/api/v1/${path}`), answerOf(1, {}));
  server = async () => answerOf(1, {}, 404);
  await api.GET("/api/v1/days/7" as typeof DAYS).catch(() => {});
  await settle();
  expect(storedPaths()).toEqual(["/api/v1/days", "/api/v1/days/70", "/api/v1/days/70/map"]);
});

test.each([
  ["DELETE", "days/7", 204, true],
  ["DELETE", "days/7", 404, true],
  ["POST", "days/7/rides", 200, true],
  ["DELETE", "days/7", 500, false],
  ["DELETE", "days/7", 403, false],
  ["POST", "feedback", 200, false],
])("%s %s answers %i: the day, and every list and sum it counts in, go before the screen goes on: %s", async (method, path, status, gone) => {
  const stay = ["me", "map-config", "days/70", "days/70/map", "areas/3/map"];
  const go = ["days?page=1&page_size=50", "days/7", "days/7/map", "season", "seasons", "areas/3/ridden?season=2024-2025", "areas", "areas?season=2025-2026", "areas/totals", "areas/most-ridden", "areas/3/ridden", "recap?season=2025-2026", "badges"];
  for (const each of [...stay, ...go]) await keep(at(`/api/v1/${each}`), answerOf(1, {}));
  server = async () => new Response(status === 204 ? null : "{}", { status, headers: { "X-Slopelog-User": "1" } });
  const write = method === "POST" ? api.POST : api.DELETE;
  await (write as (path: string) => Promise<unknown>)(`/api/v1/${path}`).catch(() => {});
  expect(storedPaths()).toEqual((gone ? stay : [...stay, ...go]).map((each) => `/api/v1/${each}`));
});

/** Reads `path`; its answer, as things were when it was asked for, comes when the returned function is called. */
function askEarly(path: string) {
  let release: (() => void) | undefined;
  const held = new Promise<void>((resolve) => (release = resolve));
  server = async (request) => {
    if (request.method === "GET") await held;
    return request.method === "GET" ? answerOf(1, ["old"]) : new Response(null, { status: 204, headers: { "X-Slopelog-User": "1" } });
  };
  const answered = api.GET(path as typeof DAYS);
  return async () => {
    release!();
    await answered;
    await settle();
  };
}
const remove = () => (api.DELETE as (path: string) => Promise<unknown>)("/api/v1/days/7");

test.each(["days/7", "days/7/map", "days?page=1&page_size=50", "season", "seasons", "areas/totals", "areas/most-ridden", "areas/3/ridden", "recap?season=2025-2026", "badges"])(
  "asked for before a day was changed, answered after: %s isn't stored; asked for again, it is",
  async (path) => {
    const release = askEarly(`/api/v1/${path}`);
    await settle();
    vi.advanceTimersByTime(100);
    await remove();
    vi.advanceTimersByTime(100);
    await release();
    expect(storedPaths()).toEqual([]);
    await api.GET(`/api/v1/${path}` as typeof DAYS);
    await settle();
    expect(storedPaths()).toEqual([`/api/v1/${path}`]);
  },
);

test("what no day changes is stored all the same", async () => {
  const release = askEarly("/api/v1/areas/3/map");
  await settle();
  await remove();
  await release();
  expect(storedPaths()).toEqual(["/api/v1/areas/3/map"]);
});

test("an answer from before the change doesn't take the place of the one from after it", async () => {
  const sent = Date.now();
  vi.advanceTimersByTime(1000);
  await remove();
  vi.advanceTimersByTime(1000);
  await keep(at(DAYS), answerOf(1, ["new"]));
  await keep(at(DAYS), answerOf(1, ["old"]), sent);
  expect(await (await all.get(cacheOf("1"))!.match(at(DAYS)))!.json()).toEqual(["new"]);
});

test("so slow that the stored answer was shown, and the day changed meanwhile: not stored either", async () => {
  await read();
  await settle();
  const release = askEarly(DAYS);
  await vi.advanceTimersByTimeAsync(WAIT_MS);
  await remove();
  vi.advanceTimersByTime(100);
  await release();
  expect(storedPaths()).not.toContain(DAYS);
});

test("a day changed in the middle of the write, or in another tab, or with a clock that was ahead", async () => {
  onPut = () => localStorage.setItem("slopelog-changed", String(Date.now()));
  await keep(at("/api/v1/days/7"), answerOf(1, {}));
  expect(storedPaths()).toEqual([]);
  onPut = () => {};
  const sent = Date.now();
  vi.advanceTimersByTime(1000);
  localStorage.setItem("slopelog-changed", String(sent + 500));
  await keep(at("/api/v1/days/7"), answerOf(1, {}), sent);
  expect(storedPaths()).toEqual([]);
  localStorage.setItem("slopelog-changed", String(sent + 1e9));
  await keep(at("/api/v1/days/7"), answerOf(1, {}), sent);
  expect(storedPaths()).toEqual(["/api/v1/days/7"]);
});

test("a write works also where nothing can be deleted", async () => {
  vi.spyOn(caches, "open").mockRejectedValue(new DOMException("refused", "SecurityError"));
  server = async () => new Response(null, { status: 204 });
  await expect((api.DELETE as (path: string) => Promise<unknown>)("/api/v1/days/7")).resolves.toBeDefined();
});

test("after 7 days without being loaded an answer is neither shown nor kept", async () => {
  await keep(at(DAYS), answerOf(1, ["old"]));
  await keep(at("/api/v1/areas"), answerOf(1, ["old"]));
  vi.advanceTimersByTime(MAX_AGE_MS);
  server = noNetwork;
  expect(await read()).toEqual(["old"]);
  vi.advanceTimersByTime(1);
  await expect(read()).rejects.toMatchObject({ status: 0, code: "offline" });
  expect(storedPaths()).toEqual(["/api/v1/areas"]);
  // At the start, and with it all that isn't read any more
  await keep(at(DAYS), answerOf(1, ["new"]));
  all.set("slopelog-data-2-old.js", all.get(cacheOf("1"))!);
  await sweep();
  expect(storedPaths()).toEqual([DAYS]);
  expect([...all.keys()]).toEqual([cacheOf("1")]);
});

test("stored while the device's clock was ahead: neither shown nor kept", async () => {
  await keep(at(DAYS), answerOf(1, ["ahead"]));
  await keep(at("/api/v1/areas"), answerOf(1, ["ahead"]));
  server = noNetwork;
  // A small correction of the clock takes nothing away
  vi.setSystemTime(Date.now() - 60_000);
  expect(await read()).toEqual(["ahead"]);
  vi.setSystemTime(Date.now() - 60 * 60 * 1000);
  await expect(read()).rejects.toMatchObject({ code: "offline" });
  expect(storedPaths()).toEqual(["/api/v1/areas"]);
  await sweep();
  expect(storedPaths()).toEqual([]);
});

test("deleting something old after a sign-out doesn't bring the cache back", async () => {
  await keep(at(DAYS), answerOf(1, ["old"]));
  const { open } = caches;
  vi.spyOn(caches, "open").mockImplementation((name) => {
    localStorage.removeItem("slopelog-owner");
    all.clear();
    return open(name);
  });
  await sweep();
  expect([...all.keys()]).toEqual([]);
});

test("a write that fails while somebody leaves: nothing stays either", async () => {
  onPut = () => {
    localStorage.removeItem("slopelog-owner");
    throw new DOMException("full", "QuotaExceededError");
  };
  await keep(at(DAYS), answerOf(1, ["late"]));
  expect([...all.keys()]).toEqual([]);
});

test("only this user's answers of this build are read", async () => {
  for (const name of [cacheOf("2"), "slopelog-data-1-index-old.js"]) {
    const cache = new FakeCache();
    cache.entries.set(at(DAYS), Response.json(["theirs"], { headers: { "X-Stored-At": "1" } }));
    all.set(name, cache);
  }
  server = noNetwork;
  await expect(read()).rejects.toThrow("Failed to fetch");
});

test("signed out since: nothing stored is read", async () => {
  await read();
  await settle();
  server = noNetwork;
  localStorage.setItem(MARK, "one");
  await expect(read()).rejects.toThrow("Failed to fetch");
});

test("no network: the stored answer, with its time; the next at once, and the page before keeps its own", async () => {
  await read();
  await settle();
  vi.setSystemTime(new Date("2026-03-12T14:00:00Z"));
  await read("/api/v1/areas");
  await settle();
  server = noNetwork;
  window.history.replaceState(null, "", "/app/areas");
  expect(await read("/api/v1/areas")).toEqual(["live"]);
  expect(offline.now()).toEqual({ down: "offline", oldest: { "/areas": Date.parse("2026-03-12T14:00:00Z") } });
  server = silent;
  // The oldest of a page counts
  expect(await read()).toEqual(["live"]);
  await read("/api/v1/areas");
  expect(offline.now().oldest).toEqual({ "/areas": Date.parse("2026-03-12T13:05:00Z") });
  window.history.replaceState(null, "", "/app/");
  await read("/api/v1/areas");
  expect(offline.now().oldest["/"]).toBe(Date.parse("2026-03-12T14:00:00Z"));
});

test("the user and the map's settings have no age", async () => {
  await api.GET("/api/v1/me");
  await settle();
  server = noNetwork;
  await api.GET("/api/v1/me");
  expect(offline.now()).toEqual({ down: "offline", oldest: {} });
});

test("a silent server: the stored answer after 5 seconds; the late one is stored for the next time", async () => {
  await read();
  await settle();
  let release: ((response: Response) => void) | undefined;
  server = () => new Promise((resolve) => (release = resolve));
  const through = vi.fn<(data: unknown) => void>();
  void read().then(through);
  await vi.advanceTimersByTimeAsync(WAIT_MS - 1);
  expect(through).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1);
  expect(through).toHaveBeenCalledWith(["live"]);
  expect(offline.now().down).toBe("waiting");
  release!(answerOf(1, ["late"]));
  await settle();
  expect(await (await all.get(cacheOf("1"))!.match(at(DAYS)))!.json()).toEqual(["late"]);
  // One slow request doesn't start everything again and again
  expect(back).not.toHaveBeenCalled();
});

test("one slow address: its stored answer with its age, the server isn't called down, nothing is loaded again", async () => {
  await read("/api/v1/areas");
  await settle();
  const quick = online(1, "live");
  server = async (request) => {
    if (request.url.endsWith("/areas")) await new Promise((resolve) => setTimeout(resolve, 6000));
    return quick(request);
  };
  for (const round of [1, 2]) {
    const result = read("/api/v1/areas");
    await read();
    await vi.advanceTimersByTimeAsync(WAIT_MS);
    expect(await result).toEqual(["live"]);
    expect(offline.now().down, `round ${round}`).toBeNull();
    expect(offline.now().oldest["/"]).toBeGreaterThan(0);
    await vi.advanceTimersByTimeAsync(ASK_MS * 2);
  }
  expect(back).not.toHaveBeenCalled();
  expect(asked.filter((path) => path.endsWith("/me"))).toEqual([]);
  // In time again: no age
  server = quick;
  await read("/api/v1/areas");
  expect(offline.now().oldest).toEqual({});
});

test("slow, and nothing is stored: it is waited for", async () => {
  server = async () => {
    await new Promise((resolve) => setTimeout(resolve, 20_000));
    return answerOf(1, ["slow"]);
  };
  const result = read();
  await vi.advanceTimersByTimeAsync(20_000);
  expect(await result).toEqual(["slow"]);
  expect(offline.now().down).toBeNull();
});

test("nothing stored, no network: fails as ever at first, then says so", async () => {
  server = noNetwork;
  await expect(read()).rejects.toThrow("Failed to fetch");
  await expect(read()).rejects.toMatchObject({ status: 0, code: "offline" });
});

const gateway = (status = 502) => async () => new Response("", { status });
/** The server is silent or answers for the proxy; `/me` is stored, and so are the days. */
async function started() {
  await api.GET("/api/v1/me");
  await read();
  // Long enough after an answer for a 502 to say something about the server
  await vi.advanceTimersByTimeAsync(10_000);
  asked.length = 0;
}
const TICK = 5000;
const ticks = (count: number) => vi.advanceTimersByTimeAsync(TICK * count);

test.each([
  ["502", gateway(502)],
  ["503", gateway(503)],
  ["504", gateway(504)],
  ["silence", silent],
])("%s: the stored days as soon as ever, connecting; unreachable after 12 ticks and not 11", async (_, answered) => {
  await started();
  server = answered;
  const through = vi.fn<(data: unknown) => void>();
  void read().then(through);
  await vi.advanceTimersByTimeAsync(answered === silent ? WAIT_MS : 0);
  expect(through).toHaveBeenCalledWith(["live"]);
  expect(offline.now().down).toBe("waiting");
  await ticks(11);
  expect(offline.now().down).toBe("waiting");
  await ticks(1);
  expect(offline.now().down).toBe("server");
});

test("while the page is hidden nothing is asked and nothing counted", async () => {
  await started();
  server = gateway();
  await read();
  await ticks(6);
  const seen = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  asked.length = 0;
  await ticks(30);
  expect(asked).toEqual([]);
  expect(offline.now().down).toBe("waiting");
  seen.mockReturnValue("visible");
  await ticks(5);
  expect(offline.now().down).toBe("waiting");
  await ticks(1);
  expect(offline.now().down).toBe("server");
});

test("each new wait counts from the start", async () => {
  await started();
  server = gateway();
  await read();
  await ticks(8);
  server = online(1, "live");
  await ticks(1);
  expect(offline.now().down).toBeNull();
  await ticks(2);
  server = gateway();
  await read();
  await ticks(11);
  expect(offline.now().down).toBe("waiting");
});

test.each([502, 503, 504])("nothing stored, %i and then an answer: held, sent once more, nothing fails", async (status) => {
  server = gateway(status);
  const through = vi.fn<(data: unknown) => void>();
  const failed = vi.fn<(error: unknown) => void>();
  void read().then(through, failed);
  await ticks(3);
  expect(offline.now().down).toBe("waiting");
  expect([through.mock.calls, failed.mock.calls]).toEqual([[], []]);
  asked.length = 0;
  server = online(1, "fresh");
  await ticks(1);
  expect(through).toHaveBeenCalledExactlyOnceWith(["fresh"]);
  expect(failed).not.toHaveBeenCalled();
  expect(asked).toEqual(["/api/v1/me", DAYS]);
  expect(offline.now().down).toBeNull();
  expect(back).toHaveBeenCalledOnce();
});

test("a held request fails once the server is called unreachable, or the network is gone", async () => {
  server = gateway();
  const first = read().catch((error: unknown) => error);
  await ticks(11);
  await ticks(1);
  expect(await first).toMatchObject({ status: 0, code: "server" });
  // A later one while it is unreachable fails as ever
  await expect(read()).rejects.toMatchObject({ status: 0, code: "server" });
  server = online(1, "live");
  await ticks(6);
  await ticks(2);
  server = gateway();
  const second = read().catch((error: unknown) => error);
  await settle();
  server = noNetwork;
  await ticks(1);
  expect(await second).toMatchObject({ status: 0, code: "offline" });
});

test("a held request that the screen gives up is let go, and not sent again", async () => {
  server = gateway();
  const controller = new AbortController();
  const result = api.GET(DAYS, { signal: controller.signal }).catch((error: unknown) => error);
  await settle();
  controller.abort(new Error("left"));
  expect(await result).toEqual(new Error("left"));
  asked.length = 0;
  server = online(1, "live");
  await ticks(1);
  expect(asked).toEqual(["/api/v1/me"]);
});

const ADDRESSES = ["days", "areas", "season", "seasons", "trips", "badges"].map((name) => `/api/v1/${name}` as typeof DAYS);
/** Six addresses on the screen, and `back` asks for all again, as the app does; `/days` always answers 502. */
test.each([
  ["stored", true],
  ["not stored", false],
])("A: one address alone goes on failing, %s: no round without end", async (_, isStored) => {
  if (isStored) await started();
  const quick = online(1, "live");
  // The refusal comes first, the answers of the others after it
  server = async (request) => {
    if (request.url.endsWith("/days")) return new Response("", { status: 502 });
    await new Promise((resolve) => setTimeout(resolve, 100));
    return quick(request);
  };
  // As TanStack Query: one that is still waited for isn't asked a second time
  const open = new Set<string>();
  const readAll = () =>
    ADDRESSES.filter((path) => !open.has(path)).forEach((path) => {
      open.add(path);
      void api.GET(path).catch(() => {}).finally(() => open.delete(path));
    });
  back.mockImplementation(readAll);
  asked.length = 0;
  readAll();
  await vi.advanceTimersByTimeAsync(120_000);
  expect(back.mock.calls.length).toBeLessThanOrEqual(1);
  expect(asked.filter((path) => path === DAYS).length).toBeLessThanOrEqual(6);
  // Not many more than the addresses themselves
  expect(asked.length).toBeLessThanOrEqual(29);
  expect(offline.now().down).toBeNull();
  back.mockReset();
});

test("A: within 10 seconds of an answer a 502 is its address's own, later the server's", async () => {
  await api.GET("/api/v1/me");
  server = gateway();
  await vi.advanceTimersByTimeAsync(9999);
  expect((await api.GET(DAYS).catch((error: ApiError) => error.status)) as unknown).toBe(502);
  expect(offline.now().down).toBeNull();
  await vi.advanceTimersByTimeAsync(1);
  void read().catch(() => {});
  await settle();
  expect(offline.now().down).toBe("waiting");
});

/** As the browser fails a request, `after` so long. */
const fails = (after: number) => () => new Promise<Response>((_, reject) => setTimeout(reject, after, new TypeError("Failed to fetch")));

test.each([3000, 9000])("B: a question that fails after %i ms says nothing of the network", async (after) => {
  await started();
  server = gateway();
  await read();
  server = fails(after);
  await ticks(1);
  await vi.advanceTimersByTimeAsync(after);
  expect(offline.now().down).toBe("waiting");
});

test.each([
  ["at once", 10, true],
  ["without a network, though late", 3000, false],
])("B: a question that fails %s: offline", async (_, after, onLine) => {
  await started();
  server = gateway();
  await read();
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(onLine);
  server = fails(after);
  await ticks(1);
  await vi.advanceTimersByTimeAsync(after);
  expect(offline.now().down).toBe("offline");
});

test("B: a screen's request that fails after 3 seconds counts as a 502", async () => {
  await started();
  server = fails(3000);
  const through = read();
  await vi.advanceTimersByTimeAsync(3000);
  expect(await through).toEqual(["live"]);
  expect(offline.now().down).toBe("waiting");
});

test("C: nothing stored, silent, a 502 after 8 seconds: connecting from 5 on, then the page by itself", async () => {
  server = () => new Promise((resolve) => setTimeout(() => resolve(new Response("", { status: 502 })), 8000));
  const through = vi.fn<(data: unknown) => void>();
  const failed = vi.fn<(error: unknown) => void>();
  void read().then(through, failed);
  await vi.advanceTimersByTimeAsync(WAIT_MS);
  expect(offline.now().down).toBe("waiting");
  await vi.advanceTimersByTimeAsync(3000);
  expect([through.mock.calls, failed.mock.calls]).toEqual([[], []]);
  server = online(1, "fresh");
  await ticks(1);
  await settle();
  expect(through).toHaveBeenCalledExactlyOnceWith(["fresh"]);
  expect(failed).not.toHaveBeenCalled();
});

test("C: nothing stored and 502s after 6 seconds each: the page by itself once the server is up", async () => {
  let up = false;
  const quick = online(1, "fresh");
  server = (request) => (up ? quick(request) : new Promise((resolve) => setTimeout(() => resolve(new Response("", { status: 502 })), 6000)));
  const through = vi.fn<(data: unknown) => void>();
  const failed = vi.fn<(error: unknown) => void>();
  void read().then(through, failed);
  await vi.advanceTimersByTimeAsync(30_000);
  up = true;
  await vi.advanceTimersByTimeAsync(15_000);
  expect(through).toHaveBeenCalledExactlyOnceWith(["fresh"]);
  expect(failed).not.toHaveBeenCalled();
});

test("C: silent for good: unreachable after the 60 seconds", async () => {
  server = silent;
  const result = vi.fn<(error: unknown) => void>();
  void read().catch(result);
  await vi.advanceTimersByTimeAsync(WAIT_MS + TICK * 11);
  expect(result).not.toHaveBeenCalled();
  await ticks(1);
  expect(result.mock.calls[0]![0]).toMatchObject({ status: 0, code: "server" });
});

/** `/days` is never answered the first `lost` times; the rest is answered. */
function losing(lost: number) {
  const quick = online(1, "live");
  let left = lost;
  server = (request) => (request.url.endsWith("/days") && left-- > 0 ? silent() : quick(request));
}

test("D: a lost request is sent again 5 seconds after the server answered, and the page shows", async () => {
  losing(1);
  const through = vi.fn<(data: unknown) => void>();
  void read().then(through);
  // The wait begins at 5 seconds, `/me` answers at 10
  await vi.advanceTimersByTimeAsync(WAIT_MS * 3 - 1);
  expect(asked).toEqual([DAYS, "/api/v1/me"]);
  await vi.advanceTimersByTimeAsync(1);
  expect(asked).toEqual([DAYS, "/api/v1/me", DAYS]);
  expect(through).toHaveBeenCalledExactlyOnceWith(["live"]);
});

test("D: not sent again when the first one answers before", async () => {
  let release: ((response: Response) => void) | undefined;
  const quick = online(1, "live");
  server = (request) => (request.url.endsWith("/days") ? new Promise((resolve) => (release = resolve)) : quick(request));
  const through = vi.fn<(data: unknown) => void>();
  void read().then(through);
  await vi.advanceTimersByTimeAsync(WAIT_MS * 2 + 1000);
  release!(answerOf(1, ["slow"]));
  await vi.advanceTimersByTimeAsync(ASK_MS);
  expect(through).toHaveBeenCalledExactlyOnceWith(["slow"]);
  expect(asked.filter((path) => path === DAYS)).toHaveLength(1);
});

test("D: both silent: no third, also after more answers", async () => {
  losing(Infinity);
  void read().catch(() => {});
  await vi.advanceTimersByTimeAsync(WAIT_MS * 3);
  await api.GET("/api/v1/me");
  await vi.advanceTimersByTimeAsync(ASK_MS);
  expect(asked.filter((path) => path === DAYS)).toHaveLength(2);
});

test("D: also where another address had answered meanwhile", async () => {
  losing(1);
  const through = vi.fn<(data: unknown) => void>();
  void read().then(through);
  await read("/api/v1/areas");
  await vi.advanceTimersByTimeAsync(WAIT_MS * 2);
  expect(through).toHaveBeenCalledExactlyOnceWith(["live"]);
  expect(offline.now().down).toBeNull();
});

/** The app's own queries, with their retries and what `back` asks for again. */
function asApp() {
  const client = createQueryClient();
  const real = offline.back;
  offline.back = () => {
    back();
    real();
  };
  const watch = (path: typeof DAYS) => {
    const observer = new QueryObserver(client, { queryKey: [path], queryFn: async () => (await api.GET(path)).data ?? null });
    observer.subscribe(() => {});
    return observer;
  };
  return { client, watch };
}

test.each([6000, 12_000, 14_900])("one address alone refuses after %i ms: its error, and no wait after wait", async (after) => {
  const quick = online(1, "live");
  server = (request) =>
    request.url.endsWith("/days") ? new Promise((resolve) => setTimeout(() => resolve(new Response("", { status: 502 })), after)) : quick(request);
  const { client, watch } = asApp();
  watch("/api/v1/me" as typeof DAYS);
  watch("/api/v1/areas" as typeof DAYS);
  const days = watch(DAYS);
  await vi.advanceTimersByTimeAsync(600_000);
  expect(asked.filter((path) => path === DAYS).length).toBeLessThanOrEqual(10);
  expect(days.getCurrentResult().error).toMatchObject({ status: 502 });
  expect(offline.now().down).toBeNull();
  expect(back.mock.calls.length).toBeLessThanOrEqual(3);
  client.clear();
});

test("a starting server, 502 to everything for 40 seconds: the page by itself", async () => {
  server = gateway();
  const { client, watch } = asApp();
  watch("/api/v1/me" as typeof DAYS);
  const days = watch(DAYS);
  await vi.advanceTimersByTimeAsync(40_000);
  expect(days.getCurrentResult().status).toBe("pending");
  server = online(1, "fresh");
  await vi.advanceTimersByTimeAsync(TICK);
  expect(days.getCurrentResult().data).toEqual(["fresh"]);
  client.clear();
});

test("never two questions open; one without an answer is replaced after 20 seconds", async () => {
  await started();
  server = silent;
  const shown = read();
  await vi.advanceTimersByTimeAsync(WAIT_MS);
  await shown;
  asked.length = 0;
  const signals: AbortSignal[] = [];
  server = (request) => {
    signals.push(request.signal);
    return new Promise(() => {});
  };
  window.dispatchEvent(new Event("online"));
  window.dispatchEvent(new Event("online"));
  await ticks(3);
  expect(asked).toEqual(["/api/v1/me"]);
  expect(signals[0]!.aborted).toBe(false);
  await ticks(2);
  expect(asked).toHaveLength(2);
  expect(signals[0]!.aborted).toBe(true);
  expect(offline.now().down).toBe("waiting");
});

test("offline: at once, asked every 30 seconds; then a 502: connecting", async () => {
  await started();
  server = noNetwork;
  await read();
  expect(offline.now().down).toBe("offline");
  asked.length = 0;
  await ticks(5);
  expect(asked).toEqual([]);
  server = gateway();
  await ticks(1);
  expect(asked).toEqual(["/api/v1/me"]);
  expect(offline.now().down).toBe("waiting");
  await ticks(11);
  expect(offline.now().down).toBe("waiting");
  await ticks(1);
  expect(offline.now().down).toBe("server");
});

test("unreachable stays through more 502s; the first real answer ends it, once", async () => {
  await started();
  server = gateway();
  await read();
  await ticks(12);
  asked.length = 0;
  await ticks(12);
  await read();
  expect(offline.now().down).toBe("server");
  expect(asked.filter((path) => path.endsWith("/me"))).toHaveLength(2);
  expect(back).not.toHaveBeenCalled();
  server = online(1, "fresh");
  await ticks(6);
  expect(offline.now().down).toBeNull();
  expect(back).toHaveBeenCalledOnce();
  asked.length = 0;
  await ticks(12);
  expect(asked).toEqual([]);
});

test("back: asked every 30 seconds while the page is seen, and when the network returns", async () => {
  await api.GET("/api/v1/me");
  await settle();
  server = noNetwork;
  await read().catch(() => {});
  asked.length = 0;
  await vi.advanceTimersByTimeAsync(ASK_MS);
  expect(asked).toEqual(["/api/v1/me"]);
  const seen = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  await vi.advanceTimersByTimeAsync(ASK_MS);
  expect(asked).toHaveLength(1);
  seen.mockReturnValue("visible");
  expect(back).not.toHaveBeenCalled();
  server = online(1, "fresh");
  window.dispatchEvent(new Event("online"));
  await settle();
  expect(back).toHaveBeenCalledOnce();
  expect(offline.now()).toEqual({ down: null, oldest: {} });
  await vi.advanceTimersByTimeAsync(ASK_MS * 3);
  expect(asked).toHaveLength(2);
});

test("a question that is refused is an answer too", async () => {
  await api.GET("/api/v1/me");
  await settle();
  vi.spyOn(session, "ended").mockImplementation(() => {});
  const { navigation } = await import("../api/client");
  vi.spyOn(navigation, "assign").mockImplementation(() => {});
  server = noNetwork;
  await read().catch(() => {});
  server = async () => answerOf(null, {}, 401);
  window.dispatchEvent(new Event("online"));
  await settle();
  expect(offline.now().down).toBeNull();
});

test("a 401 in the background ends the state too, so that it is asked for and answered", async () => {
  await read();
  await settle();
  server = noNetwork;
  await read();
  server = async () => answerOf(null, {}, 401);
  await read();
  await settle();
  expect(back).toHaveBeenCalledOnce();
});

test("a request the screen gave up is no sign of a lost signal", async () => {
  await read();
  await settle();
  server = silent;
  const controller = new AbortController();
  const result = api.GET(DAYS, { signal: controller.signal }).catch((error: unknown) => error);
  await settle();
  controller.abort(new Error("left"));
  expect(await result).toEqual(new Error("left"));
  expect(offline.now().down).toBeNull();
});

test("who is signed in now is never answered from the store", async () => {
  await api.GET("/api/v1/me");
  await settle();
  server = noNetwork;
  await expect(api.GET("/api/v1/me", { fetch: live })).rejects.toThrow("Failed to fetch");
});

test("no more than the limit: the oldest go, but not who it is about, nor the lists", async () => {
  const lists = ["/api/v1/days?page=1", "/api/v1/areas"];
  for (const list of lists) await keep(at(list), answerOf(1, []));
  await keep(at("/api/v1/me"), answerOf(1, { id: 1 }));
  const big = "x".repeat(LIMIT / 4);
  for (const id of [1, 2, 3, 4]) {
    vi.advanceTimersByTime(1000);
    await keep(at(`/api/v1/days/${id}`), answerOf(1, big));
  }
  expect(storedPaths()).toEqual([...lists, "/api/v1/me", "/api/v1/days/2", "/api/v1/days/3", "/api/v1/days/4"]);
  await keep(at("/api/v1/days/5"), answerOf(1, "x".repeat(LIMIT)));
  expect(storedPaths()).toHaveLength(6);
});

test("full, refused or missing storage: works as without", async () => {
  onPut = () => Promise.reject(new DOMException("full", "QuotaExceededError"));
  expect(await read()).toEqual(["live"]);
  await settle();
  vi.stubGlobal("caches", { open: refuse, match: refuse, keys: refuse, delete: refuse });
  expect(await read()).toEqual(["live"]);
  server = noNetwork;
  await expect(read()).rejects.toThrow("Failed to fetch");
  vi.stubGlobal("caches", undefined);
  Reflect.deleteProperty(window, "caches");
  server = online(1, "live");
  expect(await read()).toEqual(["live"]);
});

test("before a file is sent, who is signed in is asked, not remembered", async () => {
  await api.GET("/api/v1/me");
  await settle();
  server = noNetwork;
  await expect(signedInAs(new AbortController().signal)).rejects.toThrow("Failed to fetch");
});

test("each build has answers of its own", async () => {
  const script = document.createElement("script");
  script.type = "module";
  const names: string[] = [];
  for (const build of ["index-one.js", "index-two.js", "de/index-one.js"]) {
    script.setAttribute("src", `/static/app/assets/${build}`);
    vi.spyOn(document, "querySelector").mockReturnValue(script);
    vi.resetModules();
    names.push((await import("./wipe")).cacheOf("1"));
  }
  expect(names).toEqual(["slopelog-data-1-index-one.js", "slopelog-data-1-index-two.js", "slopelog-data-1-de/index-one.js"]);
});

test("the start of the app deletes what is too old by itself", async () => {
  await keep(at(DAYS), answerOf(1, ["old"]));
  vi.advanceTimersByTime(MAX_AGE_MS + 1);
  vi.resetModules();
  await import("./store");
  await vi.waitFor(() => expect(storedPaths()).toEqual([]));
});

const TRIP_PATHS = ["days", "days/7", "days/7/map", "days/8", "trips", "trips/5", "areas/3/map"];

test("a day that is changed or gone takes the list and the pages of the trips along", async () => {
  for (const path of TRIP_PATHS) await keep(at(`/api/v1/${path}`), answerOf(path === "areas/3/map" ? null : 1, {}));
  server = async () => new Response(null, { status: 204, headers: { "X-Slopelog-User": "1" } });
  await api.DELETE("/api/v1/days/{day_id}", { params: { path: { day_id: 7 } } });
  await settle();
  expect(storedPaths()).toEqual(["/api/v1/days/8", "/api/v1/areas/3/map"]);
});

test.each([
  ["renamed: the trips and its days, which alone name it", 200, { rides: [{ id: 7 }] }, ["days", "days/7/map", "days/8", "areas/3/map"]],
  ["gone: the trips", 404, {}, ["days", "days/7", "days/7/map", "days/8", "areas/3/map"]],
  ["refused: nothing", 422, {}, TRIP_PATHS],
])("a trip %s", async (_, status, body, left) => {
  for (const path of TRIP_PATHS) await keep(at(`/api/v1/${path}`), answerOf(path === "areas/3/map" ? null : 1, {}));
  server = async () => answerOf(1, body, status);
  await api.PATCH("/api/v1/trips/{trip_id}", { params: { path: { trip_id: 5 } }, body: { name: "x" } }).catch(() => {});
  await settle();
  expect(storedPaths().toSorted()).toEqual(left.map((path) => `/api/v1/${path}`).toSorted());
});

test("of the seasons looked at only so many answers stay, the newest; the others are not counted against them", async () => {
  await keep(at("/api/v1/areas"), answerOf(1, []));
  for (let i = 0; i < MOST_OF_SEASONS + 3; i++) {
    vi.advanceTimersByTime(1000);
    await keep(at(`/api/v1/areas?season=${1900 + i}-${1901 + i}`), answerOf(1, []));
  }
  const kept = storedPaths();
  expect(kept).toHaveLength(MOST_OF_SEASONS + 1);
  expect(kept).toContain("/api/v1/areas");
  expect(kept).not.toContain("/api/v1/areas?season=1902-1903");
  expect(kept).toContain("/api/v1/areas?season=1903-1904");
});

test("signing out takes the answers of every season along", async () => {
  for (const path of ["seasons", "areas?season=2024-2025", "areas/totals?season=2023-2024"]) await keep(at(`/api/v1/${path}`), answerOf(1, []));
  expect(storedPaths()).toHaveLength(3);
  await wipe();
  expect([...all.keys()]).toEqual([]);
});

/** Stored by another build of user `id`, `age` ago. */
function stored(build: string, paths: string[], id = 1, age = 0) {
  const cache = new FakeCache();
  for (const path of paths) {
    const headers = { "X-Stored-At": String(Date.now() - age), "X-Stored-Size": "2", "X-Stored-Url": at(path) };
    cache.entries.set(at(path), new Response("[]", { headers }));
  }
  all.set(`slopelog-data-${id}-${build}`, cache);
}
const pathsOf = (build: string) => [...all.get(`slopelog-data-1-${build}`)!.entries.keys()].map((url) => url.slice(window.location.origin.length));

test("while an update isn't complete, the answers of the build that can still start stay, at every start", async () => {
  stored("index-old.js", [DAYS, "/api/v1/days/7"]);
  programs.add("index-old.js");
  await read();
  await settle();
  await sweep();
  await sweep();
  expect(pathsOf("index-old.js")).toEqual([DAYS, "/api/v1/days/7"]);
  expect([...all.keys()].toSorted()).toEqual([cacheOf("1"), "slopelog-data-1-index-old.js"].toSorted());
  // The new worker has taken over and deleted the old program
  programs.clear();
  await sweep();
  expect([...all.keys()]).toEqual([cacheOf("1")]);
});

test("after a change of the language: the days of the other build are read, and stay while it can start", async () => {
  for (const [build, own] of [["index-old.js", "de/index-new.js"], ["de/index-old.js", "index-new.js"]] as const) {
    all.clear();
    readable(build, [DAYS]);
    // A file of the same name in the other folder is another program
    programs = new Set([build]);
    readable(own.replace("new", "gone"), []);
    const script = document.createElement("script");
    script.type = "module";
    script.setAttribute("src", `/static/app/assets/${own}`);
    vi.spyOn(document, "querySelector").mockReturnValue(script);
    vi.resetModules();
    const fresh = await import("./store");
    await settle();
    await fresh.sweep();
    expect(await (await fresh.stored(at(DAYS)))!.json()).toEqual([build]);
    expect([...all.keys()].toSorted()).toEqual([`slopelog-data-1-${build}`, `slopelog-data-1-${own}`].toSorted());
    programs = new Set([own, build.replace(/^de\/|^/, build.startsWith("de/") ? "" : "de/")]);
    await fresh.dropOlder();
    expect([...all.keys()]).toEqual([`slopelog-data-1-${own}`]);
  }
});

test("over several updates that don't complete, only what can start stays", async () => {
  for (const build of ["index-a.js", "index-b.js", "index-c.js"]) stored(build, [DAYS]);
  stored("index-a.js", [DAYS], 2);
  programs.add("index-a.js");
  await sweep();
  expect([...all.keys()].toSorted()).toEqual([cacheOf("1"), "slopelog-data-1-index-a.js"].toSorted());
});

test("what is too old goes from the other builds too", async () => {
  stored("index-old.js", [DAYS], 1, MAX_AGE_MS + 1);
  programs.add("index-old.js");
  await sweep();
  expect(pathsOf("index-old.js")).toEqual([]);
});

test.each([
  ["signed out", () => wipe()],
  ["signed out without a signal", async () => localStorage.setItem(MARK, "one")],
])("%s: nothing of a build that can start stays either", async (_, leave) => {
  stored("index-old.js", [DAYS]);
  programs.add("index-old.js");
  await leave();
  await sweep();
  expect([...all.keys()]).toEqual([]);
});

test("another user takes over the device: nothing of the one before stays, in any build", async () => {
  stored("index-old.js", [DAYS]);
  programs.add("index-old.js");
  await read();
  await settle();
  await claim(2, false);
  expect([...all.keys()]).toEqual([]);
});

const CHANGES = ["days", "days/7", "days/7/map", "days/8", "trips", "trips/5", "areas/3/map"];
test.each([
  [
    "a day deleted",
    204,
    () => api.DELETE("/api/v1/days/{day_id}", { params: { path: { day_id: 7 } } }),
    ["days/8", "areas/3/map"],
  ],
  [
    "a day found to be gone",
    404,
    () => api.GET("/api/v1/days/{day_id}", { params: { path: { day_id: 7 } } }),
    ["days", "days/8", "trips", "trips/5", "areas/3/map"],
  ],
  [
    "a trip renamed",
    200,
    () => api.PATCH("/api/v1/trips/{trip_id}", { params: { path: { trip_id: 5 } }, body: { name: "x" } }),
    ["days", "days/7/map", "days/8", "areas/3/map"],
  ],
])("%s: no build goes on showing it", async (_, status, change, left) => {
  stored("index-old.js", CHANGES.map((path) => `/api/v1/${path}`));
  server = async () =>
    status === 204 ? new Response(null, { status, headers: { "X-Slopelog-User": "1" } }) : answerOf(1, { rides: [{ id: 7 }] }, status);
  await change().catch(() => {});
  await settle();
  expect(pathsOf("index-old.js")).toEqual(left.map((path) => `/api/v1/${path}`));
});

test("signed out while what is gone is taken from the other builds: no cache comes back", async () => {
  stored("index-old.js", [DAYS, "/api/v1/days/7"]);
  const { open } = caches;
  vi.spyOn(caches, "open").mockImplementation((name) => {
    localStorage.removeItem("slopelog-owner");
    all.clear();
    return open(name);
  });
  await keep(at("/api/v1/days/7"), answerOf(1, {}, 404));
  expect([...all.keys()]).toEqual([]);
});

/** As `stored`, but in the shape that this build reads. */
function readable(build: string, paths: string[], age = 0, body = build) {
  stored(build, paths, 1, age);
  const cache = all.get(`slopelog-data-1-${build}`)!;
  for (const [url, entry] of cache.entries) {
    cache.entries.set(url, new Response(JSON.stringify([body]), { headers: { ...Object.fromEntries(entry.headers), "X-Stored-Shape": SHAPE } }));
  }
}

test("a new build whose worker took over while the app was closed shows what the one before stored", async () => {
  readable("index-old.js", [DAYS, "/api/v1/days/7"]);
  // No worker has the old files any more, and there is no signal
  await sweep();
  server = noNetwork;
  expect(await read()).toEqual(["index-old.js"]);
  expect(pathsOf("index-old.js")).toEqual([DAYS, "/api/v1/days/7"]);
});

test("borrowed: the newest, never of another shape or too old, and its own answer before any", async () => {
  readable("index-a.js", [DAYS], 2000);
  readable("index-b.js", [DAYS], 1000);
  stored("index-c.js", [DAYS]);
  const url = at(DAYS);
  expect(await (await lookUp(url))!.json()).toEqual(["index-b.js"]);
  expect(await lookUp(url, true)).toBeUndefined();
  await keep(url, answerOf(1, ["own"]));
  expect(await (await lookUp(url))!.json()).toEqual(["own"]);
  vi.advanceTimersByTime(MAX_AGE_MS + 1);
  expect(await lookUp(url)).toBeUndefined();
});

test("of another shape, or too old, and no build's files: it goes at the start", async () => {
  stored("index-c.js", [DAYS]);
  readable("index-d.js", [DAYS], MAX_AGE_MS + 1);
  await sweep();
  expect([...all.keys()]).toEqual([cacheOf("1")]);
});

test("once this build has its list and days, the others go, but for one that can still start", async () => {
  readable("index-old.js", [DAYS]);
  readable("index-on.js", [DAYS]);
  programs.add("index-on.js");
  await dropOlder();
  expect([...all.keys()].filter((name) => name !== cacheOf("1"))).toEqual(["slopelog-data-1-index-on.js"]);
});

test("a change that fails in one build still reaches the others, and that build's answers go", async () => {
  readable("index-old.js", [DAYS, "/api/v1/days/7"]);
  await keep(at("/api/v1/days/7"), answerOf(1, {}));
  all.get("slopelog-data-1-index-old.js")!.delete = () => Promise.reject(new DOMException("refused", "UnknownError"));
  await keep(at("/api/v1/days/7"), answerOf(1, {}, 404));
  expect([...all.keys()]).toEqual([cacheOf("1")]);
  expect(storedPaths()).toEqual([]);
});

/** A start of build `build`, which keeps the list it loads; no round of ahead.ts, as with data saving on. */
async function update(build: string) {
  await sweep();
  readable(build, [DAYS]);
  vi.advanceTimersByTime(1000);
}

test("five updates without the round: one older store at most, and the list is there offline", async () => {
  for (const build of ["index-a.js", "index-b.js", "index-c.js", "index-d.js", "index-e.js"]) {
    await update(build);
    expect(all.size).toBeLessThanOrEqual(3);
  }
  await sweep();
  expect([...all.keys()].toSorted()).toEqual([cacheOf("1"), "slopelog-data-1-index-e.js"].toSorted());
  server = noNetwork;
  expect(await read()).toEqual(["index-e.js"]);
});

test("installs that don't finish: the build that can start stays, and it alone", async () => {
  readable("index-on.js", [DAYS], 5000);
  programs.add("index-on.js");
  for (const build of ["index-a.js", "index-b.js"]) await update(build);
  await sweep();
  expect([...all.keys()].toSorted()).toEqual([cacheOf("1"), "slopelog-data-1-index-on.js"].toSorted());
});

test("a build that can start but holds nothing readable: the newest readable stays beside it", async () => {
  stored("index-on.js", [DAYS]);
  programs.add("index-on.js");
  readable("index-b.js", [DAYS], 1000);
  readable("index-a.js", [DAYS], 2000);
  await sweep();
  expect([...all.keys()].toSorted()).toEqual([cacheOf("1"), "slopelog-data-1-index-b.js", "slopelog-data-1-index-on.js"].toSorted());
});

test.each([
  ["can start", true],
  ["can't start", false],
])("a newer build that %s and holds no list doesn't displace the one with the list", async (_, starts) => {
  readable("index-a.js", [DAYS], 2000);
  readable("index-b.js", ["/api/v1/me", "/api/v1/days?page=1&page_size=50&lift_id=1"], 1000);
  if (starts) programs.add("index-b.js");
  await sweep();
  expect([...all.keys()]).toContain("slopelog-data-1-index-a.js");
  expect(all.has("slopelog-data-1-index-b.js")).toBe(starts);
  server = noNetwork;
  expect(await read()).toEqual(["index-a.js"]);
});
