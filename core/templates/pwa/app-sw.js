// The worker of the new client, served at /app/sw.js with scope /app/. It stores program files only: never an answer
// of /api/, never a page with user data, never a map tile. core/client_shell.py fills in the values.
// It also takes the files another app shares: they wait in a cache of their own for a tap (web/src/import/shared.ts).
const CACHE = {{ cache }}; // one per build
const SHELL = {{ shell }}; // the page as the build wrote it, the same for everyone
const ASSETS = {{ assets }};
const POLICY = {{ policy }}; // as the server's page: {} when switched off
const LANGUAGE = {{ language }}; // of this build: another one has an address of its own (`?lang`)
const TEXTS = {{ texts }};

// What the server sends with the page, for the built-in one
const HEADERS = {
  "Content-Type": "text/html; charset=utf-8",
  "Cross-Origin-Opener-Policy": "same-origin",
  "Referrer-Policy": "same-origin",
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  ...POLICY,
};
// Marked, so that the client gives it the stored theme: the server's page comes with its own
const PAGE = SHELL.replace(`<html lang="${LANGUAGE}">`, `<html lang="${LANGUAGE}" data-stored>`);
const ENTRY = /<script[^>]* src="([^"]+)"/.exec(SHELL)?.[1];
// Shown when there is neither the stored page nor an answer: never an empty window
const NOTE = `<!doctype html><html lang="${LANGUAGE}"><meta charset="utf-8"><title>Slopelog</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">
<body style="font: 1.125rem/1.5 system-ui, sans-serif; margin: 2rem 1rem; text-align: center">
<p>${TEXTS.failed}</p>
<p><a href="" style="display: inline-block; padding: 0.75rem 1.5rem; color: inherit">${TEXTS.again}</a></p>
<p><a href="/old-app/" style="display: inline-block; padding: 0.75rem 1.5rem; color: inherit">${TEXTS.old_app}</a></p>`;

const match = (path) => caches.match(path, { cacheName: CACHE, ignoreVary: true });

// Other code on this site can delete the cache (the current app's worker in older versions did), and the browser can
const complete = () => Promise.all(ASSETS.map(match)).then((hits) => hits.every(Boolean), () => false);

const store = () => caches.open(CACHE).then((cache) => cache.addAll(ASSETS));

/** The built-in page if all its files are stored; else `otherwise`, what the server or the network says. */
const builtIn = (otherwise) =>
  complete().then((all) => (all ? new Response(PAGE, { headers: HEADERS }) : otherwise()));

/** Files gone while the server still has this build: stored again. All or nothing, as at install. */
async function refill(response) {
  if (!response.ok || (await complete())) return;
  if ((await response.text()).includes(ENTRY)) await store();
}

// All or nothing: with a file missing the install fails and the old worker goes on. No skipWaiting here
self.addEventListener("install", (event) => {
  event.waitUntil(store());
});

// Only this worker's caches of other builds
self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) => names.filter((name) => name.startsWith("slopelog-app-") && name !== CACHE))
      .then((names) => Promise.all(names.map((name) => caches.delete(name))))
      .then(() => self.clients.claim()),
  );
});

// A page asks whether this is its build. If so there is nothing to tell anyone; if not, it waits for "Reload"
self.addEventListener("message", (event) => {
  const { type, entry } = event.data;
  const mine = Boolean(entry) && SHELL.includes(entry); // the page's own entry file
  if (mine || type === "activate") self.skipWaiting();
  event.ports[0]?.postMessage({ mine });
});

const SHARED = "slopelog-share";
const KEPT_MS = 24 * 3600 * 1000;
const MAX_FILES = 20;
const MAX_BYTES = 100 * 1024 * 1024;

/** A name too long for the card is cut in the middle, so that its ending stays. By letters: half a one can't be kept. */
function short(name) {
  const letters = Array.from(name);
  return letters.length > 120 ? `${letters.slice(0, 100).join("")}…${letters.slice(-12).join("")}` : name;
}

/** Keeps what there is room for, and returns how many files there wasn't room for. */
async function keep(files, owner) {
  const cache = await caches.open(SHARED);
  let count = 0;
  let bytes = 0;
  for (const key of await cache.keys()) {
    const { headers } = await cache.match(key);
    const theirs = headers.get("X-Owner");
    if ((owner && theirs && theirs !== owner) || Date.now() - headers.get("X-Time") >= KEPT_MS) await cache.delete(key);
    else {
      count += 1;
      bytes += Number(headers.get("X-Size"));
    }
  }
  let left = 0;
  for (const file of files) {
    // The limits are for all that waits, so that posting again and again can't fill the device
    if (count >= MAX_FILES || bytes + file.size > MAX_BYTES) {
      left += 1;
      continue;
    }
    count += 1;
    bytes += file.size;
    const headers = {
      "X-Name": encodeURIComponent(short(file.name)),
      "X-Owner": owner,
      "X-Time": String(Date.now()),
      "X-Size": String(file.size),
    };
    await cache.put(`/app/shared/${crypto.randomUUID()}`, new Response(file, { headers }));
  }
  return left;
}

const redirect = (address) => Response.redirect(new URL(address, self.location.origin).href, 303);

/**
 * Any site can post a form here, so nothing is done with the files but to keep them on the device. They are the
 * signed-in user's; without an answer of who that is, or with nobody signed in, of whoever signs in next.
 */
async function receive(request) {
  try {
    const files = (await request.formData()).getAll("files").filter((file) => typeof file !== "string");
    if (!files.length) return redirect("/app/import?shared=0");
    const me = await fetch("/api/v1/me", { cache: "no-store", signal: AbortSignal.timeout(5000) }).catch(() => undefined);
    // The client isn't for this user
    if (me?.status === 404) return redirect("/app/");
    const owner = me?.status === 200 ? String((await me.json()).id) : "";

    // One post after the other, or each would find the same room
    const left = await navigator.locks.request(SHARED, () => keep(files, owner));
    const address = `/app/import?shared=1${left ? `&left=${left}` : ""}`;
    // Signed out: not by way of /app/, whose redirect clears the device
    return redirect(me?.status === 401 ? `/accounts/login/?next=${encodeURIComponent(address)}` : address);
  } catch {
    return redirect("/app/import?shared=0");
  }
}

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const { origin, pathname } = new URL(request.url);
  if (request.method === "POST" && origin === self.location.origin && pathname === "/app/share") {
    event.respondWith(receive(request));
    return;
  }
  if (request.method !== "GET" || origin !== self.location.origin) return;
  if (request.mode === "navigate") {
    if (!pathname.startsWith("/app/")) return;
    // Network first, so that sign-in, the 404 and the allow-list still decide
    const live = fetch(request);
    const note = () => new Response(NOTE, { headers: HEADERS });
    const passed = () => live.catch(note);
    const first = live.then(
      (response) => (response.status >= 502 && response.status <= 504 ? builtIn(() => response) : response),
      () => builtIn(note),
    );
    const late = new Promise((resolve) => setTimeout(resolve, 3000)).then(() => builtIn(passed));
    event.respondWith(Promise.race([first, late]));
    // A copy, taken before the browser reads the answer. Failing is harmless: the next start tries again
    event.waitUntil(live.then((response) => refill(response.clone())).catch(() => {}));
  } else if (ASSETS.includes(pathname)) {
    event.respondWith(match(pathname).then((hit) => hit || fetch(request)));
  }
});
