// The root worker, switched off: served at /sw.js once the new client is for everyone. It removes the offline page it
// stored and then itself. It deletes nothing else: slopelog-app-* and slopelog-data-* are the new client's own.
self.addEventListener("install", () => self.skipWaiting());

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) => names.filter((name) => name.startsWith("slopelog-shell-")))
      .then((names) => Promise.all(names.map((name) => caches.delete(name))))
      .then(() => self.registration.unregister()),
  );
});
