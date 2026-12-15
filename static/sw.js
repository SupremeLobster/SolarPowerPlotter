const worker = /** @type {ServiceWorkerGlobalScope & typeof self} */ (self);

/** Replace the pre-authentication offline worker immediately. */
worker.addEventListener("install", (event) => {
  event.waitUntil(worker.skipWaiting());
});

/** Discard cached shells and let the server authorize all navigation and data requests. */
worker.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      for (const name of await caches.keys()) {
        if (name.startsWith("solarview-shell-")) await caches.delete(name);
      }
      await worker.clients.claim();
    })(),
  );
});
