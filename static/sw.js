// Retire the pre-authentication offline shell on existing installations.
// Navigation and all data requests must go through the server.
self.addEventListener("install", (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      for (const name of await caches.keys()) {
        if (name.startsWith("solarview-shell-")) await caches.delete(name);
      }
      await self.clients.claim();
    })(),
  );
});
