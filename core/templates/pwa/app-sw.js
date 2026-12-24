// The worker of the new client, served at /app/sw.js with scope /app/. It stores program files only: never an answer
// of /api/, never a page with user data, never a map tile. core/client_shell.py fills in the three values.
const CACHE = {{ cache }}; // one per build
const SHELL = {{ shell }}; // the page as the build wrote it, the same for everyone
const ASSETS = {{ assets }};

// What the server sends with the page, for the built-in one
const HEADERS = {
  "Content-Type": "text/html; charset=utf-8",
  "Referrer-Policy": "same-origin",
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
};
const page = () => new Response(SHELL, { headers: HEADERS });

// All or nothing: with a file missing the install fails and the old worker goes on. No skipWaiting here
self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(ASSETS)));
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
    const late = new Promise((resolve) => setTimeout(() => resolve(page()), 3000));
    const live = fetch(request)
      .then((response) => (response.status >= 502 && response.status <= 504 ? page() : response))
      .catch(page);
    event.respondWith(Promise.race([live, late]));
  } else if (ASSETS.includes(pathname)) {
    event.respondWith(
      caches.match(pathname, { cacheName: CACHE, ignoreVary: true }).then((hit) => hit || fetch(request)),
    );
  }
});
