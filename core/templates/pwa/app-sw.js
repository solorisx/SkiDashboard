// The worker of the new client, served at /app/sw.js with scope /app/. It stores program files only: never an answer
// of /api/, never a page with user data, never a map tile. core/client_shell.py fills in the three values.
const CACHE = {{ cache }}; // one per build
const SHELL = {{ shell }}; // the page as the build wrote it, the same for everyone
const ASSETS = {{ assets }};

// What the server sends with the page, for the built-in one
const HEADERS = {
  "Content-Type": "text/html; charset=utf-8",
  "Cross-Origin-Opener-Policy": "same-origin",
  "Referrer-Policy": "same-origin",
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
};
// Marked, so that the client gives it the stored theme: the server's page comes with its own
const PAGE = SHELL.replace('<html lang="en">', '<html lang="en" data-stored>');
const ENTRY = /<script[^>]* src="([^"]+)"/.exec(SHELL)?.[1];
// Shown when there is neither the stored page nor an answer: never an empty window
const NOTE = `<!doctype html><html lang="en"><meta charset="utf-8"><title>Slopelog</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">
<body style="font: 1.125rem/1.5 system-ui, sans-serif; margin: 2rem 1rem; text-align: center">
<p>Slopelog couldn't load. Check your connection.</p>
<p><a href="" style="display: inline-block; padding: 0.75rem 1.5rem; color: inherit">Try again</a></p>`;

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

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const { origin, pathname } = new URL(request.url);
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
