/**
 * The answers kept on the device, for reading without a signal. They belong to one user and one build
 * (`cacheOf`, wipe.ts). Loaded on demand.
 *
 * Which user: every answer about somebody says whose it is (`X-Slopelog-User`). It is kept only for the user who holds
 * the device, and that is looked at again after writing, as a sign-out or another sign-in can come in between.
 */
import { api, ApiError } from "../api/client";
// Nothing is stored that couldn't be deleted: this file only loads together with signing out without a signal
import "./SignedOut";
import { offline, type State } from "./state";
import { cacheOf, holder } from "./wipe";

/** An answer that takes longer is replaced by the stored one. */
export const WAIT_MS = 5000;
export const ASK_MS = 30_000;
export const LIMIT = 20 * 1024 * 1024;

/** The same for everyone: these answers name no user. */
const SHARED = /\/(map-config|areas\/\d+\/map)$/;
const ME = /\/me$/;
/** Their age says nothing about what is shown. */
const AGELESS = /\/(me|map-config)$/;

const pathOf = (url: string) => new URL(url).pathname;

/** Only a good answer to a GET, from client.ts. Never throws: a full or refused storage leaves the app as it is. */
export async function keep(url: string, response: Response): Promise<void> {
  try {
    const user = holder();
    const about = response.headers.get("X-Slopelog-User");
    if (!user || (about ? about !== user : !SHARED.test(pathOf(url)))) return;
    const body = await response.arrayBuffer();
    if (body.byteLength > LIMIT) return;
    const headers = {
      "Content-Type": "application/json",
      "X-Slopelog-User": user,
      "X-Stored-At": String(Date.now()),
      "X-Stored-Size": String(body.byteLength),
      "X-Stored-Url": url,
    };
    const name = cacheOf(user);
    const cache = await caches.open(name);
    try {
      await cache.put(url, new Response(body, { headers }));
    } finally {
      if (holder() !== user) await caches.delete(name);
    }
    await shrink(cache);
  } catch {
    // Not kept
  }
}

/** Down to the limit, oldest first. Without `/me` nothing else could be shown, so that one stays. */
async function shrink(cache: Cache) {
  const entries = (await cache.matchAll()).map(({ headers }) => ({
    url: headers.get("X-Stored-Url")!,
    size: Number(headers.get("X-Stored-Size")),
    at: Number(headers.get("X-Stored-At")),
  }));
  let size = entries.reduce((sum, entry) => sum + entry.size, 0);
  for (const entry of entries.toSorted((a, b) => a.at - b.at)) {
    if (size <= LIMIT) return;
    if (ME.test(pathOf(entry.url))) continue;
    await cache.delete(entry.url);
    size -= entry.size;
  }
}

async function stored(url: string): Promise<Response | undefined> {
  try {
    const user = holder();
    const hit = user ? await caches.match(url, { cacheName: cacheOf(user) }) : undefined;
    // Somebody may have signed out meanwhile
    return holder() === user ? hit : undefined;
  } catch {
    return undefined;
  }
}

/** From the proxy: Slopelog itself doesn't answer. */
const isGateway = ({ status }: Response) => status >= 502 && status <= 504;

let timer = 0;
/** Asks whether the server answers again: the answer itself, not the stored one, ends the state (`answer`). */
const ask = () => void api.GET("/api/v1/me").catch(() => {});
const askIfSeen = () => document.visibilityState === "visible" && ask();

function lose(down: State["down"]) {
  if (offline.now().down === down) return;
  offline.set({ ...offline.now(), down });
  if (timer) return;
  timer = window.setInterval(askIfSeen, ASK_MS);
  window.addEventListener("online", ask);
}

function regain() {
  if (!offline.now().down) return;
  clearInterval(timer);
  timer = 0;
  window.removeEventListener("online", ask);
  offline.set({ down: null, oldest: {} });
  offline.back();
}

/** The stored answer, and on the page that asked how old it is. */
function show(kept: Response, url: string, page: string): Response {
  if (!AGELESS.test(pathOf(url))) {
    const { down, oldest } = offline.now();
    const at = Math.min(Number(kept.headers.get("X-Stored-At")), oldest[page] ?? Infinity);
    if (oldest[page] !== at) offline.set({ down, oldest: { ...oldest, [page]: at } });
  }
  return kept;
}

/**
 * What a GET is answered with. `live` is under way already. The server comes first; without a network, without the server
 * or after five seconds it is the stored answer. Once that has happened the stored one comes at once, and `live` only
 * tells whether the server is back. Any other answer, also a refusal, is a real one.
 */
export async function answer(request: Request, live: Promise<Response>, page: string): Promise<Response> {
  const { url, signal } = request;
  const wasDown = offline.now().down;
  if (wasDown) {
    live.then((response) => isGateway(response) || regain()).catch(() => {});
    const kept = await stored(url);
    if (kept) return show(kept, url, page);
  }

  let late = 0;
  const silence = new Promise<"silent">((resolve) => (late = window.setTimeout(resolve, WAIT_MS, "silent")));
  const first = await Promise.race([live.catch((error: unknown) => ({ error })), silence]);
  clearTimeout(late);
  if (first instanceof Response && !isGateway(first)) return first;
  // Given up by the screen itself
  if (signal.aborted) return live;

  const down = first === "silent" || first instanceof Response ? "server" : "offline";
  const kept = wasDown ? undefined : await stored(url);
  if (kept) {
    lose(down);
    // Too late for the screen, but newer than what is stored
    if (first === "silent") live.then((response) => (response.ok ? keep(url, response) : undefined)).catch(() => {});
    return show(kept, url, page);
  }
  // Slow, and there is nothing else
  if (first === "silent" && !wasDown) return live;
  lose(down);
  // The first time as ever, so that it is tried again
  if (!wasDown) return live;
  throw new ApiError(0, { code: down, message: down, fields: [] });
}
