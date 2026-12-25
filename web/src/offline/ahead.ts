/**
 * What is fetched before it is opened: the last days and the areas opened before, with their maps, so that they are there
 * without a signal. Never a map tile. Loaded on demand, and only useful where the client's worker starts the app offline.
 *
 * One request at a time through the normal client, which stores the answers (store.ts) and reacts to a 401 or to somebody
 * else's session. Live only, so a failure sets no offline line; it ends the round, and nobody is told.
 */
import { api, ApiError, live } from "../api/client";
import type { DayRow } from "../api/days";
import { offline } from "./state";
import { dropOlder, forgetArea, LIMIT, openedAreas, stored, timeOf } from "./store";
import { holder } from "./wipe";

export const DELAY_MS = 5000;
/** What is younger isn't asked for again. */
export const FRESH_MS = 24 * 60 * 60 * 1000;
/** So many answers of 500 in a row: it isn't the one address, but the server. */
const MOST_FAILED = 3;
/** Then the server is left alone for so long, however often the app is shown. */
export const PAUSE_MS = 60 * 60 * 1000;
const DAYS = 10;
/** Left free for what the user opens: else each round would push out what the last one brought. */
const BUDGET = LIMIT * 0.75;
/** `navigator.storage.persist()` was asked for: some browsers ask the user. */
const ASKED = "slopelog-persist";

let season = "";
let timer = 0;
let failedAt = -Infinity;
let running: AbortController | null = null;

type Connection = { connection?: { saveData?: boolean } };
const mayRun = () =>
  document.visibilityState === "visible" &&
  navigator.onLine &&
  !offline.now().down &&
  !(navigator as Connection).connection?.saveData;

/** The round of one user. Each step is a request at most; `null` where the answer is a refusal of just this address, "" where it fails. */
async function round(user: string, signal: AbortSignal) {
  let size = 0;
  let limited = false;
  let failed = 0;
  const get = async (path: string): Promise<string | null> => {
    const url = window.location.origin + path;
    const kept = await stored(url, true);
    if (signal.aborted || !mayRun() || holder() !== user || size > BUDGET) throw new Error("Stopped");
    if (kept && Date.now() - timeOf(kept) < FRESH_MS) {
      size += Number(kept.headers.get("X-Stored-Size"));
      return kept.text();
    }
    try {
      const { data } = await api.GET(path as "/api/v1/days", { fetch: live, signal, parseAs: "text" });
      const text = data as unknown as string;
      size += text.length;
      failed = 0;
      return text;
    } catch (error) {
      if (!(error instanceof ApiError) || ![403, 404, 500].includes(error.status)) throw error;
      limited ||= error.code === "plan_limit";
      failed = error.status === 500 ? failed + 1 : 0;
      if (failed === MOST_FAILED) {
        failedAt = Date.now();
        throw error;
      }
      return failed ? "" : null;
    }
  };
  /** All time, which a limited plan doesn't include, and this season. */
  const both = async (path: string) => {
    const all = limited ? null : await get(path);
    return (await get(`${path}?season=${season}`)) ?? all;
  };

  await get("/api/v1/map-config");
  // The addresses are those of the screens: api/days.ts and api/areas.ts
  const list = await get("/api/v1/days?page=1&page_size=50");
  await get("/api/v1/season");
  await both("/api/v1/areas");
  await both("/api/v1/areas/totals");
  await both("/api/v1/areas/most-ridden");
  // All time only
  if (!limited) await get("/api/v1/badges");
  const days = list ? (JSON.parse(list) as { items: DayRow[] }).items.filter((day) => day.processed) : [];
  let complete = !!list;
  for (const { id } of days.slice(0, DAYS)) {
    const day = await get(`/api/v1/days/${id}`);
    const map = day ? await get(`/api/v1/days/${id}/map`) : day;
    complete &&= day !== "" && map !== "";
  }
  if (complete) await dropOlder();
  for (const id of openedAreas()) {
    const map = await get(`/api/v1/areas/${id}/map`);
    if (map) await both(`/api/v1/areas/${id}/ridden`);
    // No longer an area of the app
    else if (map === null) forgetArea(id);
  }
}

/** The installed app asks once that the browser doesn't clear its storage by itself; a tab never asks. */
async function persist() {
  if (!window.matchMedia?.("(display-mode: standalone)").matches || localStorage.getItem(ASKED)) return;
  localStorage.setItem(ASKED, "1");
  await navigator.storage?.persist?.();
}

async function run() {
  const user = holder();
  if (running || !user || !mayRun() || Math.abs(Date.now() - failedAt) < PAUSE_MS) return;
  running = new AbortController();
  const { signal } = running;
  try {
    await persist().catch(() => {});
    // Two windows would ask for the same
    if (navigator.locks) await navigator.locks.request("slopelog-ahead", { ifAvailable: true }, (lock) => (lock ? round(user, signal) : undefined));
    else await round(user, signal);
  } catch {
    // The next time the app is shown
  }
  running = null;
}

/** Also later, as an installed app is shown and hidden for days without starting anew. */
function plan() {
  clearTimeout(timer);
  if (mayRun()) timer = window.setTimeout(() => void run(), DELAY_MS);
  else running?.abort();
}

/** After the first screen. `current` is the user's season. */
export async function start(current: string) {
  const first = !season;
  season = current;
  if (!first || !("caches" in window)) return;
  // Without the worker the app doesn't start offline. At the first visit it takes a moment
  if (!(await navigator.serviceWorker?.ready)) return;
  for (const event of ["online", "offline"]) window.addEventListener(event, plan);
  document.addEventListener("visibilitychange", plan);
  plan();
}
