// The new client's worker, switched off: it removes what the client stored on the device and then itself.
// Served at /app/sw.js in place of app-sw.js; a 404 there would leave the old worker on the device.
self.addEventListener("install", () => self.skipWaiting());

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) => names.filter((name) => name.startsWith("slopelog-app-") || name.startsWith("slopelog-data-")))
      .then((names) => Promise.all(names.map((name) => caches.delete(name))))
      .then(() => self.registration.unregister()),
  );
});
