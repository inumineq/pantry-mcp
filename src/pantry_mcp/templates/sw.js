const SCOPE = self.registration.scope;
const CACHE_PREFIX = `pantry-${new URL(SCOPE).pathname.replaceAll("/", "_")}-`;
const CACHE = CACHE_PREFIX + {{ build|tojson }};
const STATIC = {{ static|tojson }};
const SHELL = {{ shell|tojson }};
const SHOPPING = new URL("indkoeb", SCOPE).href;
const LIST_SHELL = new URL("indkoeb/offline", SCOPE).href;
const OFFLINE = new URL("offline", SCOPE).href;

self.addEventListener("install", event => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await cache.addAll([...SHELL, OFFLINE, LIST_SHELL].map(url => new Request(url, {cache: "reload"})));
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", event => {
  event.waitUntil((async () => {
    for (const name of await caches.keys()) {
      if (name.startsWith(CACHE_PREFIX) && name !== CACHE) await caches.delete(name);
    }
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", event => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname === new URL(SHOPPING).pathname &&
      (request.mode === "navigate" || request.headers.get("HX-Request") === "true")) {
    event.respondWith(networkOrShell(request, LIST_SHELL, 3000));
  } else if (request.mode === "navigate" || request.headers.get("HX-Boosted") === "true") {
    event.respondWith(networkOrShell(request, OFFLINE));
  } else if (url.pathname.startsWith(STATIC)) {
    event.respondWith((async () => {
      const cache = await caches.open(CACHE);
      return (await cache.match(request, {ignoreSearch: true})) ?? fetch(request);
    })());
  }
});

async function networkOrShell(request, shell, timeout = 0) {
  const cache = await caches.open(CACHE);
  const fallback = await cache.match(shell);
  const controller = new AbortController();
  const timer = timeout && fallback ? setTimeout(() => controller.abort(), timeout) : null;
  try {
    return await fetch(request, {signal: controller.signal});
  } catch {
    return fallback ?? Response.error();
  } finally {
    clearTimeout(timer);
  }
}
