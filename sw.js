// Service worker: offline support for MN Sales Tax Lookup.
//  - App files: network first, fall back to the saved copy when offline.
//  - data/manifest.json and data/status.json: network first; a saved copy is
//    marked with the "x-sw-cache: 1" header so the app can say it's offline.
//  - data/datasets/<id>/...: never change once published, so cache first.

const APP_CACHE = "mn-tax-app-v2";
const DATA_CACHE = "mn-tax-data";
const SHELL = [
  "./", "index.html", "styles.css", "app.js", "lookup.js", "manifest.webmanifest",
  "icons/icon-192.png", "icons/icon-512.png", "icons/apple-touch-icon.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(APP_CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key !== APP_CACHE && key !== DATA_CACHE) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});

async function markFromCache(res) {
  const headers = new Headers(res.headers);
  headers.set("x-sw-cache", "1");
  return new Response(await res.blob(), { status: res.status, statusText: res.statusText, headers });
}

async function networkFirst(request, cacheName, mark) {
  const cache = await caches.open(cacheName);
  try {
    const res = await fetch(request);
    if (res.ok) cache.put(request, res.clone());
    return res;
  } catch (err) {
    const cached = await cache.match(request, { ignoreSearch: true });
    if (cached) return mark ? markFromCache(cached) : cached;
    if (request.mode === "navigate") {
      const shell = await caches.match("index.html");
      if (shell) return shell;
    }
    throw err;
  }
}

async function cacheFirst(request) {
  const cache = await caches.open(DATA_CACHE);
  const cached = await cache.match(request);
  if (cached) return cached;
  const res = await fetch(request);
  if (res.ok) cache.put(request, res.clone());
  return res;
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  if (url.pathname.includes("/data/datasets/")) {
    event.respondWith(cacheFirst(req));
  } else if (url.pathname.includes("/data/")) {
    event.respondWith(networkFirst(req, DATA_CACHE, true));
  } else {
    event.respondWith(networkFirst(req, APP_CACHE, false));
  }
});
