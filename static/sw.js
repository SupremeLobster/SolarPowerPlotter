// Only the dashboard shell is available offline. Never store readings or exports.
const cacheName = "solarview-shell-v1";
const shell = [
  "/",
  "/static/dashboard.css",
  "/static/dashboard.js",
  "/static/solar.svg",
  "/static/manifest.webmanifest",
  "/static/icon-192.png",
  "/static/icon-512.png",
  "/static/maskable.png",
  "/static/apple-touch-icon.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(cacheName).then((cache) => cache.addAll(shell)));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      for (const name of await caches.keys()) {
        if (name.startsWith("solarview-shell-") && name !== cacheName) {
          await caches.delete(name);
        }
      }
      await self.clients.claim();
    })(),
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (
    request.method !== "GET" ||
    url.origin !== self.location.origin ||
    url.search ||
    !shell.includes(url.pathname)
  )
    return;

  event.respondWith(
    (async () => {
      try {
        return await fetch(request);
      } catch (error) {
        const fallback = await caches.match(request, { cacheName });
        if (!fallback) throw error;
        return fallback;
      }
    })(),
  );
});
