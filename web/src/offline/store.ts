/**
 * The answers kept on the device, for reading without a signal. They belong to one user and one build
 * (`cacheOf`, wipe.ts). Loaded on demand.
 *
 * Which user: every answer about somebody says whose it is (`X-Slopelog-User`). It is kept only for the user who holds
 * the device, and that is looked at again after writing, as a sign-out or another sign-in can come in between.
 */
import { api, ApiError, live as send, sentAt } from "../api/client";
// Nothing is stored that couldn't be deleted: this file only loads together with signing out without a signal
import "./SignedOut";
import { offline, type State } from "./state";
import { ASSETS, cacheOf, cachesOf, dropAnswers, holder } from "./wipe";

/** An answer that takes longer is replaced by the stored one. */
export const WAIT_MS = 5000;
/** How often the server is asked while it doesn't answer; `TICK_MS` while it may be starting. */
export const ASK_MS = 30_000;
const TICK_MS = 5000;
/** A starting server isn't called unreachable before so many ticks with the page seen: a minute. */
const TRIES = 12;
/** A question that gets no answer is given up, so that the next one can be asked. */
const GIVE_UP_MS = 20_000;
/** A failure that comes later is no missing network: the request was on its way. */
const AT_ONCE_MS = 1000;
/** So long after an answer, a 502 is taken to be about its address alone. */
const THERE_MS = 10_000;
export const LIMIT = 20 * 1024 * 1024;
/** Since it was last loaded. Later it is neither shown nor kept; while the app stays closed nothing can delete it. */
export const MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;
/** Any season can be looked at, and an empty answer has hardly a size: so many answers of a season stay at most. */
export const MOST_OF_SEASONS = 100;
const OF_A_SEASON = /[?&]season=/;

/**
 * The shape of the answers (api/schema/v1.json): a build may read what another one stored in the same shape. A test
 * fails when the schemas change, and says what to put here. It sees the schemas only: change this by hand when an address
 * gets another of them, or a field another meaning with the same type.
 */
export const SHAPE = "7fad4b4d6138";

/** The same for everyone: these answers name no user. */
const SHARED = /\/(map-config|areas\/\d+\/map)$/;
/** Their age says nothing about what is shown. */
const AGELESS = /\/(me|map-config)$/;

/** Goes last when space runs out: without the lists nothing leads to the rest, and without `/me` nothing is shown at all. */
const FIRST = /\/(me|map-config|days|areas)$/;
/** The areas opened last, newest first: they are fetched ahead (ahead.ts). Only ids; `wipe()` deletes it. */
const AREAS = "slopelog-areas";
const MOST_AREAS = 20;

const pathOf = (url: string) => new URL(url).pathname;
export const timeOf = ({ headers }: Response) => Number(headers.get("X-Stored-At"));
/** Also when dated more than an hour ahead: the device's clock was wrong, and the age isn't known. */
const isOld = (entry: Response) => {
  const age = Date.now() - timeOf(entry);
  return age > MAX_AGE_MS || age < -60 * 60 * 1000;
};

/**
 * Every change of the stored answers. Opening a cache makes it, also one that a sign-out has just deleted: if the device
 * is no longer the user's, it goes.
 */
async function change(user: string, by: (cache: Cache) => Promise<unknown>, name = cacheOf(user)) {
  const cache = await caches.open(name);
  try {
    await by(cache);
  } finally {
    if (holder() !== user) await caches.delete(name);
  }
}

/** The names of the user's stored answers, of every build. */
const buildsOf = async (user: string) => (await caches.keys()).filter((name) => name.startsWith(cachesOf(user)));

/** The same change for every build: none may go on showing what is gone. Where it fails, that build's answers go. */
async function everywhere(user: string, by: (cache: Cache) => Promise<unknown>) {
  const names = await buildsOf(user);
  await Promise.all(names.map((name) => change(user, by, name).catch(() => caches.delete(name))));
}

/** Gone, or no longer for this user: the stored answer goes too, and with a day or an area what belongs to it. */
export const isGone = ({ status }: Response) => status === 403 || status === 404;

async function forget(url: string, cache: Cache) {
  const path = pathOf(url);
  await cache.delete(url);
  if (!/\d$/.test(path)) return;
  for (const { url: other } of await cache.keys()) if (pathOf(other).startsWith(`${path}/`)) await cache.delete(other);
}

/** The lists and sums a day counts in. */
const COUNTED = /\/(badges|days|recap|seasons?|trips(\/\d+)?|areas(\/totals|\/most-ridden|\/\d+\/ridden)?)$/;

/** When a day was last changed, in any tab. An answer about days that was asked for before may not know of it. */
const CHANGED = "slopelog-changed";

function isOutdated(url: string, sent: number) {
  const path = pathOf(url);
  const changed = Number(localStorage.getItem(CHANGED));
  // A time in the future is from a clock that was wrong
  return (COUNTED.test(path) || /\/days\/\d/.test(path)) && sent <= changed && changed <= Date.now();
}

/** After a write: what it made wrong goes, and no answer asked for before is stored (`isOutdated`). Never throws. */
async function written(drop: (cache: Cache) => Promise<unknown>) {
  try {
    const user = holder();
    if (!user) return;
    localStorage.setItem(CHANGED, String(Date.now()));
    await everywhere(user, drop);
  } catch {
    // Without storage nothing is stored
  }
}

/** After every write to a day (api/client.ts): it goes, and with it every list and sum that still has it as it was. */
export const dropDay = (id: string): Promise<void> =>
  written(async (cache) => {
    await forget(`${window.location.origin}/api/v1/days/${id}`, cache);
    for (const { url } of await cache.keys()) if (COUNTED.test(pathOf(url))) await cache.delete(url);
  });

/** After a write to a trip's name (api/client.ts): the trips and that trip's days, which alone say it, go. */
export const dropTrips = (dayIds: number[]): Promise<void> =>
  written(async (cache) => {
    for (const { url } of await cache.keys()) {
      const path = pathOf(url);
      if (/\/trips(\/\d+)?$/.test(path) || dayIds.some((id) => path.endsWith(`/days/${id}`))) await cache.delete(url);
    }
  });

/** A good answer to a GET, or one that `isGone`. Never throws: a full or refused storage leaves the app as it is. */
export async function keep(url: string, response: Response, sent = Date.now()): Promise<void> {
  try {
    const user = holder();
    const about = response.headers.get("X-Slopelog-User");
    if (!user || (about ? about !== user : !SHARED.test(pathOf(url)))) return;
    if (isGone(response)) return await everywhere(user, (cache) => forget(url, cache));
    if (!response.ok) return;
    const body = await response.arrayBuffer();
    if (body.byteLength > LIMIT || isOutdated(url, sent)) return;
    const headers = {
      "Content-Type": "application/json",
      "X-Slopelog-User": user,
      "X-Stored-At": String(Date.now()),
      "X-Stored-Size": String(body.byteLength),
      "X-Stored-Url": url,
      "X-Stored-Shape": SHAPE,
    };
    await change(user, async (cache) => {
      await cache.put(url, new Response(body, { headers }));
      // Changed while it was written
      if (isOutdated(url, sent)) await cache.delete(url);
      await shrink(cache);
    });
  } catch {
    // Not kept
  }
}

const last = ({ url }: { url: string }) => Number(FIRST.test(pathOf(url)));

/** What is too old goes, and the oldest of the seasons beyond their number, then the oldest down to the limit. */
async function shrink(cache: Cache) {
  const entries: { url: string; size: number; at: number }[] = [];
  for (const entry of await cache.matchAll()) {
    const url = entry.headers.get("X-Stored-Url")!;
    if (isOld(entry)) await cache.delete(url);
    else entries.push({ url, size: Number(entry.headers.get("X-Stored-Size")), at: timeOf(entry) });
  }
  const seasonal = entries.filter(({ url }) => OF_A_SEASON.test(url)).toSorted((a, b) => b.at - a.at);
  const beyond = new Set(seasonal.slice(MOST_OF_SEASONS));
  for (const { url } of beyond) await cache.delete(url);
  const stay = entries.filter((entry) => !beyond.has(entry));
  let size = stay.reduce((sum, entry) => sum + entry.size, 0);
  for (const entry of stay.toSorted((a, b) => last(a) - last(b) || a.at - b.at)) {
    if (size <= LIMIT) return;
    await cache.delete(entry.url);
    size -= entry.size;
  }
}

export function openedAreas(): number[] {
  try {
    const ids = JSON.parse(localStorage.getItem(AREAS) ?? "[]") as unknown;
    return Array.isArray(ids) ? ids.filter((id) => Number.isInteger(id)) : [];
  } catch {
    return [];
  }
}

const saveAreas = (ids: number[]) => localStorage.setItem(AREAS, JSON.stringify(ids.slice(0, MOST_AREAS)));

export const forgetArea = (id: number) => holder() && saveAreas(openedAreas().filter((other) => other !== id));

/** A screen asks for the map of an area: its page, or that of one of its lines. */
function noteArea(url: string) {
  const id = Number(/\/areas\/(\d+)\/map$/.exec(pathOf(url))?.[1]);
  try {
    if (id && holder()) saveAreas([id, ...openedAreas().filter((other) => other !== id)]);
  } catch {
    // Without storage nothing is fetched ahead
  }
}

/**
 * Whether a worker has stored the program of the build whose answers these are: then the app can start as that build
 * without a signal. The worker stores all files or none, and deletes those of other builds when it takes over.
 */
async function canStart(user: string, name: string): Promise<boolean> {
  const entry = new URL(name.slice(cachesOf(user).length), ASSETS);
  return !!(await caches.match(entry.href, { ignoreVary: true }));
}

const isReadable = (entry: Response) => entry.headers.get("X-Stored-Shape") === SHAPE && !isOld(entry);

/** The newest answer to `url` that another build of the user stored and this one can read. */
async function borrowed(user: string, url: string) {
  let newest: Response | undefined;
  for (const name of await buildsOf(user)) {
    const hit = await caches.match(url, { cacheName: name });
    if (hit && isReadable(hit) && (!newest || timeOf(hit) > timeOf(newest))) newest = hit;
  }
  return newest;
}

/**
 * This build has its own list and last days (ahead.ts): the answers of builds that can't start any more are of no use.
 */
export async function dropOlder() {
  const user = holder();
  if (!user) return;
  for (const name of await buildsOf(user)) {
    if (name !== cacheOf(user) && !(await canStart(user, name))) await caches.delete(name);
  }
}

/** The list of the days, not that of one lift or piste. */
const LIST = /\/api\/v1\/days(\?(?!.*_id=)|$)/;

/**
 * Of other builds' answers: those of a build that can still start without a signal stay. If this build can read the list
 * of the days in none of them, the newest that has one it can read stays too, until it has its own (`dropOlder`):
 * without that round, as with data saving on, there would be one more after every update. Where no build has the list,
 * any answer counts. None stays longer than any stored answer.
 */
async function thin(user: string) {
  const others: { name: string; starts: boolean; any: number; list: number }[] = [];
  for (const name of await buildsOf(user)) {
    if (name === cacheOf(user)) continue;
    const starts = await canStart(user, name);
    await change(user, shrink, name);
    const readable = (await (await caches.open(name)).matchAll()).filter(isReadable);
    const list = readable.filter(({ headers }) => LIST.test(headers.get("X-Stored-Url")!));
    others.push({ name, starts, any: Math.max(0, ...readable.map(timeOf)), list: Math.max(0, ...list.map(timeOf)) });
  }
  const by = others.some(({ list }) => list) ? "list" : "any";
  const served = others.some((other) => other.starts && other[by]);
  const rest = others.filter(({ starts }) => !starts).toSorted((a, b) => b[by] - a[by]);
  const spare = !served && rest[0]?.[by] ? rest[0] : undefined;
  for (const other of rest) if (other !== spare) await caches.delete(other.name);
}

/** At the start of the app, which loads this file. */
export async function sweep() {
  try {
    const user = holder();
    // Those of others aren't read any more
    await dropAnswers(user ?? undefined);
    if (!user) return;
    // Makes this build's, if there is none yet
    await change(user, shrink);
    await thin(user);
  } catch {
    // Nothing can be read then either
  }
}
void sweep();

/** This build's answer; else, unless `own`, one that another build stored. */
export async function stored(url: string, own = false): Promise<Response | undefined> {
  try {
    const user = holder();
    let hit = user ? await caches.match(url, { cacheName: cacheOf(user) }) : undefined;
    if (!hit && user && !own) hit = await borrowed(user, url);
    if (hit && isOld(hit)) {
      await change(user!, (cache) => cache.delete(url));
      return undefined;
    }
    // Somebody may have signed out meanwhile
    return holder() === user ? hit : undefined;
  } catch {
    return undefined;
  }
}

/** From the proxy: Slopelog itself doesn't answer. */
const isGateway = ({ status }: Response) => status >= 502 && status <= 504;

/** Counts the answers of the server: one that comes while another is waited for says that it is there. */
let answers = 0;
let answeredAt = 0;
function heard() {
  answers++;
  answeredAt = Date.now();
  release("answer");
}
/** A request failed for lack of a network: the browser says so, or at once. */
const isCut = (sent: number) => !navigator.onLine || Date.now() - sent < AT_ONCE_MS;
/** What is shown from the store: page and address. */
const shown = new Set<string>();

let timer = 0;
/** Ticks with the page seen, since the timer started. */
let ticks = 0;
/** The open question: the timer that gives it up. */
let asking = 0;

/** Asks whether the server answers again: the server itself, not what is stored. One question at a time. */
function ask() {
  if (asking) return;
  const given = new AbortController();
  const late = window.setTimeout(() => {
    asking = 0;
    given.abort();
  }, GIVE_UP_MS);
  asking = late;
  const sent = Date.now();
  let response: Response | undefined;
  const fetch = async (request: Request) => (response = await send(request));
  void api
    .GET("/api/v1/me", { fetch, signal: given.signal })
    // A refusal too is an answer
    .catch(() => {})
    .then(() => {
      clearTimeout(late);
      if (asking === late) asking = 0;
      if (response && isGateway(response)) return lose("waiting");
      if (!response) return !given.signal.aborted && isCut(sent) ? lose("offline") : undefined;
      heard();
      regain();
    });
}

function tick() {
  if (document.visibilityState !== "visible") return;
  ticks++;
  const waiting = offline.now().down === "waiting";
  if (waiting && ticks === TRIES) lose("server");
  if (waiting || ticks % (ASK_MS / TICK_MS) === 0) ask();
}

/** The held requests: told of each answer, of its end with one (`null`), and of its end without. */
const held = new Set<(event: State["down"] | "answer") => void>();
const release = (event: State["down"] | "answer") => held.forEach((tell) => tell(event));

function lose(down: NonNullable<State["down"]>) {
  const before = offline.now().down;
  // Once it is called unreachable, only an answer changes that
  if (before === down || (down === "waiting" && before === "server")) return;
  offline.set({ ...offline.now(), down });
  if (down !== "waiting") release(down);
  else {
    // Each wait counts from its start
    clearInterval(timer);
    timer = 0;
  }
  if (timer) return;
  ticks = 0;
  timer = window.setInterval(tick, TICK_MS);
  window.addEventListener("online", ask);
}

function regain() {
  if (!offline.now().down) return;
  clearInterval(timer);
  timer = 0;
  window.removeEventListener("online", ask);
  shown.clear();
  offline.set({ down: null, oldest: {} });
  offline.back();
  // After `back`: a query that is still waiting for this answer isn't asked a second time
  release(null);
}

/** The stored answer, and on the page that asked how old it is. */
function show(kept: Response, url: string, page: string): Response {
  if (!AGELESS.test(pathOf(url))) {
    const { down, oldest } = offline.now();
    shown.add(`${page} ${url}`);
    const at = Math.min(timeOf(kept), oldest[page] ?? Infinity);
    if (oldest[page] !== at) offline.set({ down, oldest: { ...oldest, [page]: at } });
  }
  return kept;
}

/** Answered in time: without another stored answer the page has no age any more. */
function showLive(url: string, page: string) {
  if (!shown.delete(`${page} ${url}`) || [...shown].some((entry) => entry.startsWith(`${page} `))) return;
  const { [page]: _, ...oldest } = offline.now().oldest;
  offline.set({ ...offline.now(), oldest });
}

const unreachable = (code: string) => new ApiError(0, { code, message: code, fields: [] });

/**
 * A request that nothing is stored for, while the server may be starting. What comes first counts: its own answer, the
 * end of the wait without the server, or the server's answer to another. After that answer a refused request is sent
 * once more, and a silent one that stays so is sent a second time, as it may be lost. Never a third time.
 */
function hold(request: Request, live: Promise<Response>, heardSince: boolean): Promise<Response> {
  const { signal } = request;
  if (signal.aborted) return live;
  return new Promise((resolve, reject) => {
    let over = false;
    let refused = false;
    let again = 0;
    /** Of the two that were sent, those not refused yet; 0 while there is one only. */
    let open = 0;
    const end = (by: () => void) => {
      over = true;
      clearTimeout(again);
      held.delete(tell);
      signal.removeEventListener("abort", abort);
      by();
    };
    const abort = () => end(() => reject(signal.reason));
    const resend = () =>
      end(() => {
        sentAt.set(request, Date.now());
        // Past `answer`, so that it is never held or sent again: what it gets is its own
        resolve(send(request));
      });
    const refuse = (own: () => void) => {
      if (over) return;
      if (!navigator.onLine) return lose("offline");
      if (open) return void (--open || end(own));
      refused = true;
      clearTimeout(again);
      if (!offline.now().down) resend();
    };
    const take = (sent: Promise<Response>) =>
      void sent.then(
        (response) => {
          if (isGateway(response)) return refuse(() => resolve(response));
          end(() => {
            // Also the second one's, which nothing else counts
            heard();
            regain();
            resolve(response);
          });
        },
        (error: unknown) => refuse(() => reject(error)),
      );
    const sendTwice = () => {
      open = 2;
      take(send(request));
    };
    const tell = (event: State["down"] | "answer") => {
      if (event === "server" || event === "offline") end(() => reject(unreachable(event)));
      else if (refused) {
        if (event === null) resend();
      } else again ||= window.setTimeout(sendTwice, answeredAt + WAIT_MS - Date.now());
    };
    held.add(tell);
    signal.addEventListener("abort", abort);
    take(live);
    if (heardSince) tell("answer");
  });
}

/**
 * What a GET is answered with. `live` is under way already. The server comes first; without a network, without the server
 * or after five seconds it is the stored answer. Once that has happened the stored one comes at once, and `live` only
 * tells whether the server is back. Any other answer, also a refusal, is a real one.
 * If only this address is slow, its stored answer is shown with its age, but the server isn't called down.
 * Where nothing is stored and the server may be starting, the request is held (`hold`).
 */
export async function answer(request: Request, live: Promise<Response>, page: string): Promise<Response> {
  const { url, signal } = request;
  noteArea(url);
  const wasDown = offline.now().down;
  const before = answers;
  const sent = sentAt.get(request) ?? Date.now();
  live.then((response) => isGateway(response) || heard()).catch(() => {});
  if (wasDown) {
    live.then((response) => isGateway(response) || regain()).catch(() => {});
    const kept = await stored(url);
    if (kept) return show(kept, url, page);
  }

  let late = 0;
  const silence = new Promise<"silent">((resolve) => (late = window.setTimeout(resolve, WAIT_MS, "silent")));
  const first = await Promise.race([live.catch((error: unknown) => ({ error })), silence]);
  clearTimeout(late);
  if (first instanceof Response && !isGateway(first)) {
    showLive(url, page);
    return first;
  }
  // Given up by the screen itself
  if (signal.aborted) return live;

  const cut = first !== "silent" && !(first instanceof Response) && isCut(sent);
  const down = cut ? "offline" : "waiting";
  const kept = wasDown ? undefined : await stored(url);
  // The server is there: it has just answered another, so this address alone is at fault
  const alone =
    first === "silent" ? answers !== before : !cut && !offline.now().down && sent - answeredAt < THERE_MS && answeredAt <= Date.now();
  if (!alone) lose(down);
  if (kept) {
    // Too late for the screen, but newer than what is stored
    if (first === "silent") live.then((response) => keep(url, response, sent)).catch(() => {});
    return show(kept, url, page);
  }
  const now = offline.now().down;
  if (!cut && (now === "waiting" || (first === "silent" && !now))) return hold(request, live, answers !== before);
  // Its own error, and the first time as ever, so that it is tried again
  if (!wasDown || (alone && first !== "silent")) return live;
  throw unreachable(cut ? "offline" : "server");
}
