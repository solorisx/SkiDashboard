import { afterEach, beforeEach, expect, test, vi } from "vitest";

import {
  allAreasQuery,
  allMostRiddenQuery,
  allRiddenQuery,
  allTotalsQuery,
  areaMapQuery,
  seasonAreasQuery,
  seasonMostRiddenQuery,
  seasonRiddenQuery,
  seasonTotalsQuery,
} from "../api/areas";
import { badgesQuery } from "../api/badges";
import { api } from "../api/client";
import { dayMapQuery, dayQuery, daysQuery, mapConfigQuery, seasonQuery } from "../api/days";
import { createQueryClient } from "../app/queryClient";
import { DELAY_MS, FRESH_MS, PAUSE_MS } from "./ahead";
import { offline } from "./state";
import { LIMIT, SHAPE } from "./store";
import { cacheOf, claim, wipe } from "./wipe";

const SEASON = "2025-2026";
let entries: Map<string, Map<string, Response>>;
let answer: (path: string) => Response | Promise<Response>;
let asked: string[];
let underWay: number;
let most: number;
let visible: "visible" | "hidden";
let stop: () => void;

const days = (count: number, processed = (index: number) => index >= 0) => ({
  count,
  items: Array.from({ length: count }, (_, i) => ({ id: 100 - i, processed: processed(i) })),
});
const byDefault = (path: string) =>
  Response.json(path.startsWith("/api/v1/days?") ? days(12, (i) => i !== 1) : {}, { headers: { "X-Slopelog-User": "1" } });
const refusal = (status: number, code = "no") => Response.json({ error: { code, message: code, fields: [] } }, { status });

const settle = (ms = 0) => vi.advanceTimersByTimeAsync(ms);
const show = (state: typeof visible) => {
  visible = state;
  document.dispatchEvent(new Event("visibilitychange"));
};
/** The app starts: a new page, which knows nothing of the round before. */
async function startApp(before?: () => unknown) {
  stop?.();
  vi.resetModules();
  const old: (() => void)[] = [];
  for (const target of [window, document]) {
    const add = target.addEventListener.bind(target);
    const spy = vi.spyOn(target, "addEventListener").mockImplementation((type: string, listener: unknown) => {
      add(type, listener as EventListener);
      old.push(() => target.removeEventListener(type, listener as EventListener));
    });
    old.push(() => spy.mockRestore());
  }
  stop = () => old.forEach((undo) => undo());
  const { claim: claimAgain } = await import("./wipe");
  await claimAgain(1, false);
  const { start } = await import("./ahead");
  await before?.();
  await start(SEASON);
  asked = [];
  return settle(DELAY_MS);
}

beforeEach(async () => {
  vi.useFakeTimers({ now: new Date("2026-03-12T13:05:00Z"), toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "Date"] });
  localStorage.clear();
  entries = new Map();
  answer = byDefault;
  asked = [];
  underWay = 0;
  most = 0;
  visible = "visible";
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visible);
  Object.defineProperty(navigator, "serviceWorker", { configurable: true, value: { ready: Promise.resolve({}) } });
  const open = (name: string) => entries.get(name) ?? entries.set(name, new Map()).get(name)!;
  vi.stubGlobal("caches", {
    open: async (name: string) => {
      const cache = open(name);
      return {
        put: async (url: string, response: Response) => void cache.set(url, response),
        matchAll: async () => [...cache.values()].map((entry) => entry.clone()),
        keys: async () => [...cache.keys()].map((url) => ({ url })),
        delete: async (url: string) => cache.delete(url),
      };
    },
    match: async (url: string, { cacheName }: { cacheName: string }) => entries.get(cacheName)?.get(url)?.clone(),
    keys: async () => [...entries.keys()],
    delete: async (name: string) => entries.delete(name),
  });
  vi.stubGlobal("fetch", async (request: Request) => {
    const { origin, pathname, search } = new URL(request.url);
    asked.push((origin === window.location.origin ? "" : origin) + pathname + search);
    most = Math.max(most, ++underWay);
    try {
      return await answer(pathname + search);
    } finally {
      underWay--;
    }
  });
  await claim(1, false);
});
afterEach(() => {
  stop?.();
  offline.set({ down: null, oldest: {} });
  Reflect.deleteProperty(navigator, "serviceWorker");
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

const area = (id: number) => [`/api/v1/areas/${id}/map`, `/api/v1/areas/${id}/ridden`, `/api/v1/areas/${id}/ridden?season=${SEASON}`];
const LISTS = ["map-config", "days?page=1&page_size=50", "season", "areas", `areas?season=${SEASON}`, "areas/totals", `areas/totals?season=${SEASON}`, "areas/most-ridden", `areas/most-ridden?season=${SEASON}`, "badges"].map(
  (path) => `/api/v1/${path}`,
);
const openArea = (id: number) => api.GET("/api/v1/areas/{area_id}/map", { params: { path: { area_id: id } } });
const stored = () => [...(entries.get(cacheOf("1"))?.keys() ?? [])].map((url) => url.slice(window.location.origin.length));

test("the lists, the 10 newest analysed days with their maps and the areas opened before, one after the other", async () => {
  localStorage.setItem("slopelog-areas", "[7,3]");
  answer = async (path) => {
    await new Promise((resolve) => setTimeout(resolve, 10));
    return byDefault(path);
  };
  await startApp();
  await settle(2000);
  const newest = [100, 98, 97, 96, 95, 94, 93, 92, 91, 90];
  expect(asked).toEqual([...LISTS, ...newest.flatMap((id) => [`/api/v1/days/${id}`, `/api/v1/days/${id}/map`]), ...area(7), ...area(3)]);
  expect(most).toBe(1);
  expect(stored().toSorted()).toEqual(asked.toSorted());
});

test("the addresses are those of the screens", async () => {
  localStorage.setItem("slopelog-areas", "[7]");
  await startApp();
  const ahead = asked.filter((path) => !/days\/(?!100)/.test(path)).toSorted();
  asked = [];
  const client = createQueryClient();
  await client.fetchInfiniteQuery(daysQuery);
  const all = [mapConfigQuery, seasonQuery, allAreasQuery, seasonAreasQuery(SEASON), allTotalsQuery, seasonTotalsQuery(SEASON), dayQuery(100)];
  all.push(allMostRiddenQuery as never, seasonMostRiddenQuery(SEASON) as never, badgesQuery as never);
  all.push(dayMapQuery(100) as never, areaMapQuery(7) as never, allRiddenQuery(7) as never, seasonRiddenQuery(7, SEASON) as never);
  for (const query of all) await client.fetchQuery(query as typeof seasonQuery);
  expect(asked.toSorted()).toEqual(ahead);
});

test("not again within 24 hours; then, and after a new build, everything", async () => {
  await startApp();
  const first = asked;
  await settle(FRESH_MS - DELAY_MS * 2);
  await startApp();
  expect(asked).toEqual([]);
  await settle(DELAY_MS * 2);
  await startApp();
  expect(asked).toEqual(first);
  entries.clear();
  await startApp();
  expect(asked).toEqual(first);
});

test("only what is missing", async () => {
  await startApp();
  entries.get(cacheOf("1"))!.delete(`${window.location.origin}/api/v1/days/97/map`);
  await startApp();
  expect(asked).toEqual(["/api/v1/days/97/map"]);
});

test.each<[string, () => unknown]>([
  ["hidden", () => (visible = "hidden")],
  ["offline", () => vi.spyOn(navigator, "onLine", "get").mockReturnValue(false)],
  // `resetModules` gives the app a state of its own
  ["without an answer from the server", async () => (await import("./state")).offline.set({ down: "server", oldest: {} })],
  ["saving data", () => Object.defineProperty(navigator, "connection", { configurable: true, value: { saveData: true } })],
  ["without the app's worker", () => Reflect.deleteProperty(navigator, "serviceWorker")],
])("nothing is asked for %s", async (_, set) => {
  await startApp(set);
  await settle(DELAY_MS * 2);
  expect(asked).toEqual([]);
  Reflect.deleteProperty(navigator, "connection");
});

test("stops when the app is hidden, and goes on 5 seconds after it is shown again", async () => {
  let release: (() => void) | undefined;
  answer = async (path) => {
    if (path === "/api/v1/season") await new Promise<void>((resolve) => (release = resolve));
    return byDefault(path);
  };
  await startApp();
  expect(asked).toEqual(LISTS.slice(0, 3));
  show("hidden");
  release!();
  await settle(DELAY_MS * 2);
  expect(asked).toHaveLength(3);
  answer = byDefault;
  show("visible");
  await settle(DELAY_MS - 1);
  expect(asked).toHaveLength(3);
  await settle(1);
  expect(asked).toHaveLength(LISTS.length + 20 + (asked.length - new Set(asked).size));
});

test("of two windows only one asks", async () => {
  const request = vi.fn<(name: string, options: LockOptions, work: (lock: unknown) => unknown) => unknown>((_name, _options, work) => work(null));
  Object.defineProperty(navigator, "locks", { configurable: true, value: { request } });
  await startApp();
  expect(asked).toEqual([]);
  request.mockImplementation((_name, _options, work) => work({}));
  await startApp();
  expect(asked).not.toEqual([]);
  Reflect.deleteProperty(navigator, "locks");
});

test("a failed request ends the round, and no screen is told", async () => {
  answer = (path) => (path === "/api/v1/areas" ? refusal(503) : byDefault(path));
  await startApp();
  await settle(DELAY_MS * 3);
  expect(asked.at(-1)).toBe("/api/v1/areas");
  answer = () => Promise.reject(new TypeError("Failed to fetch"));
  await startApp();
  expect(asked).toHaveLength(1);
  expect((await import("./state")).offline.now()).toEqual({ down: null, oldest: {} });
});

test("a day or an area whose answer always fails doesn't keep the others from coming, and isn't forgotten", async () => {
  localStorage.setItem("slopelog-areas", "[7,3]");
  answer = (path) => (/areas\/7\/map$|days\/100\/map$/.test(path) ? refusal(500) : byDefault(path));
  await startApp();
  await settle(DELAY_MS);
  expect(asked).toContain("/api/v1/days/98/map");
  expect(asked).toContain("/api/v1/areas/3/map");
  expect(localStorage.getItem("slopelog-areas")).toBe("[7,3]");
});

test("a server that fails at everything gets three requests, and the next ones an hour later", async () => {
  localStorage.setItem("slopelog-areas", "[7,3]");
  answer = () => refusal(500);
  await startApp();
  await settle(DELAY_MS);
  expect(asked).toEqual(LISTS.slice(0, 3));
  const showAgain = () => {
    show("hidden");
    show("visible");
    return settle(DELAY_MS);
  };
  await showAgain();
  await showAgain();
  expect(asked).toHaveLength(3);
  answer = byDefault;
  await settle(PAUSE_MS);
  await showAgain();
  expect(asked.slice(3, 3 + LISTS.length)).toEqual(LISTS);
});

test("a good answer or a refusal in between: the failures before it don't count", async () => {
  localStorage.setItem("slopelog-areas", "[7,3]");
  answer = (path) => {
    if (/map-config$|page_size=50$|areas$|areas\?|areas\/7\/map$/.test(path)) return refusal(500);
    return path.startsWith("/api/v1/areas/totals") ? refusal(404) : byDefault(path);
  };
  await startApp();
  await settle(DELAY_MS);
  expect(asked).toEqual([...LISTS, "/api/v1/areas/7/map", ...area(3)]);
});

test("a plan without all time: this season only, and the refusal is asked for once", async () => {
  localStorage.setItem("slopelog-areas", "[7]");
  answer = (path) => (/areas(\/totals|\/7\/ridden)?$/.test(path) ? refusal(403, "plan_limit") : byDefault(path));
  await startApp();
  const all = new Set(["/api/v1/areas/totals", "/api/v1/areas/7/ridden", "/api/v1/badges"]);
  expect(asked.filter((path) => all.has(path))).toEqual([]);
  expect(asked.slice(-2)).toEqual(["/api/v1/areas/7/map", `/api/v1/areas/7/ridden?season=${SEASON}`]);
});

test("a day or an area that is gone is left out; the area isn't asked for again", async () => {
  localStorage.setItem("slopelog-areas", "[7,3]");
  answer = (path) => (/areas\/7\/map$|days\/100$/.test(path) ? refusal(404) : byDefault(path));
  await startApp();
  expect(asked).not.toContain("/api/v1/days/100/map");
  expect(asked.slice(-4)).toEqual(["/api/v1/areas/7/map", ...area(3)]);
  expect(localStorage.getItem("slopelog-areas")).toBe("[3]");
});

test.each([
  ["signed out", async () => wipe()],
  [
    "signed out in another tab",
    async () => {
      localStorage.removeItem("slopelog-owner");
      entries.clear();
    },
  ],
])("%s while it runs: it stops, and nothing is left", async (_, leave) => {
  localStorage.setItem("slopelog-areas", "[7]");
  let gone = false;
  answer = async (path) => {
    if (path === "/api/v1/season") {
      await leave();
      gone = true;
    }
    return byDefault(path);
  };
  await startApp();
  await settle(DELAY_MS * 3);
  expect(gone).toBe(true);
  expect(asked.at(-1)).toBe("/api/v1/season");
  expect(stored()).toEqual([]);
});

test("the areas opened are kept by id, newest first, 20 of them, and go with the rest", async () => {
  for (let id = 1; id <= 22; id++) await openArea(id);
  await openArea(5);
  const kept = JSON.parse(localStorage.getItem("slopelog-areas")!) as number[];
  expect(kept).toHaveLength(20);
  expect(kept.slice(0, 3)).toEqual([5, 22, 21]);
  await wipe();
  expect(localStorage.getItem("slopelog-areas")).toBeNull();
  await openArea(9);
  expect(localStorage.getItem("slopelog-areas")).toBeNull();
});

test("large areas: stops before it would push out what it has just fetched, now and at the next start", async () => {
  localStorage.setItem("slopelog-areas", "[1,2,3,4,5,6]");
  const large = JSON.stringify("x".repeat(LIMIT / 5));
  answer = (path) => (/\/areas\/\d\/map/.test(path) ? new Response(large, { headers: { "X-Slopelog-User": "1" } }) : byDefault(path));
  await startApp();
  await settle(1000);
  expect(asked.at(-1)).toBe("/api/v1/areas/4/map");
  expect(stored()).toEqual(asked);
  await startApp();
  expect(asked).toEqual([]);
});

test("the installed app asks once that its storage stays; a tab never does", async () => {
  const persist = vi.fn<() => Promise<boolean>>(async () => true);
  Object.defineProperty(navigator, "storage", { configurable: true, value: { persist } });
  await startApp();
  expect(persist).not.toHaveBeenCalled();
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query.includes("standalone"), addEventListener: () => {} }));
  await startApp();
  await startApp();
  expect(persist).toHaveBeenCalledOnce();
  Reflect.deleteProperty(navigator, "storage");
});

const OLDER = "slopelog-data-1-index-old.js";

test("once the list and the last days are there, what only an older build could read goes", async () => {
  await startApp(() => entries.set(OLDER, new Map()));
  expect(asked).toContain("/api/v1/days/91/map");
  expect([...entries.keys()]).not.toContain(OLDER);
});

test("with one of the last days missing, what an older build stored stays", async () => {
  answer = (path) => (path === "/api/v1/days/96/map" ? refusal(500) : byDefault(path));
  await startApp(() => entries.set(OLDER, new Map()));
  expect(asked).toContain("/api/v1/days/91/map");
  expect([...entries.keys()]).toContain(OLDER);
});

test("what another build stored isn't counted as this one's own", async () => {
  const url = `${window.location.origin}/api/v1/season`;
  const headers = { "X-Stored-At": String(Date.now()), "X-Stored-Size": "2", "X-Stored-Shape": SHAPE };
  await startApp(() => entries.set(OLDER, new Map([[url, new Response("{}", { headers })]])));
  expect(asked).toContain("/api/v1/season");
});
