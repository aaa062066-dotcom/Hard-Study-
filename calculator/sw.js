const CACHE_NAME = "hard-study-calculator-v2";
const APP_FILES = ["./", "./index.html"];

self.addEventListener("install", event => {
  event.waitUntil(
    caches.open(CACHE_NAME).then(cache => cache.addAll(APP_FILES))
  );
  self.skipWaiting();
});

self.addEventListener("activate", event => {
  event.waitUntil(
    caches.keys().then(keys =>
      Promise.all(
        keys
          .filter(key => key.startsWith("hard-study-calculator-") && key !== CACHE_NAME)
          .map(key => caches.delete(key))
      )
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", event => {
  const request = event.request;
  if (request.method !== "GET" || new URL(request.url).origin !== self.location.origin) return;

  if (request.mode === "navigate") {
    event.respondWith((async () => {
      const cache = await caches.open(CACHE_NAME);
      const cached = await cache.match("./index.html");

      const networkUpdate = fetch(request).then(response => {
        if (response && response.ok) {
          cache.put("./index.html", response.clone());
        }
        return response;
      });

      if (cached) {
        event.waitUntil(networkUpdate.then(() => {}).catch(() => {}));
        return cached;
      }

      return networkUpdate;
    })());
  }
});
