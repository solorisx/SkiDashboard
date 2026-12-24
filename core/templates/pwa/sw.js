// Slopelog service worker. Deliberately minimal: it precaches only the offline
// page and icons. Navigations are network-only (offline.html on failure), so no
// authenticated HTML or API response is ever stored. Everything else is left to
// the browser.
const CACHE_VERSION = "v3";
const CACHE_NAME = "slopelog-shell-" + CACHE_VERSION;
const OFFLINE_URL = "/static/pwa/offline.html";
const PRECACHE_URLS = [
  OFFLINE_URL,
  "/static/pwa/icon-192.png",
  "/static/pwa/icon-512.png",
  "/static/pwa/icon-maskable-512.png",
  "/static/pwa/apple-touch-icon.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE_URLS)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((key) => key.startsWith("slopelog-shell-") && key !== CACHE_NAME).map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET" || request.mode !== "navigate") {
    return; // not handled: the browser does its normal thing
  }
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) {
    return;
  }
  const path = url.pathname;
  if (path.startsWith("/app/") || path.startsWith("/api/") || path.startsWith("/admin/") || path.startsWith("/accounts/") || path.startsWith("/static/")) {
    return;
  }
  event.respondWith(
    fetch(request).catch(() => caches.match(OFFLINE_URL, { cacheName: CACHE_NAME }))
  );
});
