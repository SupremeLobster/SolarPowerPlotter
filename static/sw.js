const worker = /** @type {ServiceWorkerGlobalScope & typeof self} */ (self);

/** Activate the offline handler for already open dashboards. */
worker.addEventListener("install", (event) => {
  event.waitUntil(worker.skipWaiting());
});

/** Retire incompatible shells without removing this release. */
worker.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      for (const name of await caches.keys()) {
        if (
          name.startsWith("solarview-shell-") &&
          name !== "solarview-shell-v2"
        )
          await caches.delete(name);
      }
      await worker.clients.claim();
    })(),
  );
});

/** Only a failed network navigation may fall back to the empty dashboard.
 * An HTTP denial or login redirect always wins. Never intercept API or authentication traffic.
 */
worker.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== worker.location.origin) return;
  const shell = request.mode === "navigate" && url.pathname === "/";
  const asset = /^\/static\/[a-f0-9]{16}\//.test(url.pathname);
  if (!shell && !asset) return;
  event.respondWith(
    (async () => {
      if (asset) {
        const match = await caches
          .match(request, { cacheName: "solarview-shell-v2" })
          .catch(() => undefined);
        return match ?? fetch(request);
      }
      try {
        return await fetch(request);
      } catch (error) {
        const page = await caches.match("/", {
          cacheName: "solarview-shell-v2",
        });
        if (page) return page;
        throw error;
      }
    })(),
  );
});
