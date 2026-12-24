// Biflok console service worker: makes the console installable and keeps a
// copy of the shell for when the network drops. The API (/admin, /v1, /me)
// is never cached: every answer comes live from the server.
// Biflok keeps its own shell cache; activation removes every other cache name.
const SHELL = "biflok-shell-v1";
// The Mail window (/mail-app/) is its own page with its own manifest; it is cached apart from "/".
const pageKey = url => (url.pathname.startsWith("/mail-app") ? "/mail-app/" : "/");

self.addEventListener("install", event => {
  event.waitUntil(caches.open(SHELL).then(cache => cache.addAll(["/", "/mail-app/"])).then(() => self.skipWaiting()));
});

self.addEventListener("activate", event => {
  event.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(key => key !== SHELL).map(key => caches.delete(key))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", event => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (request.mode === "navigate") {
    // Network first for the page itself, so a new release shows at once.
    const key = pageKey(url);
    event.respondWith(fetch(request)
      .then(response => {
        if (response.ok && !response.redirected) { const copy = response.clone(); caches.open(SHELL).then(cache => cache.put(key, copy)); }
        return response;
      })
      .catch(() => caches.match(key).then(hit => hit || caches.match("/"))));
    return;
  }
  if (url.pathname.startsWith("/assets/") && !url.pathname.startsWith("/assets/animal-sounds/")) {
    // Hashed build files never change under one name.
    event.respondWith(caches.match(request).then(hit => hit || fetch(request).then(response => {
      if (response.ok) { const copy = response.clone(); caches.open(SHELL).then(cache => cache.put(request, copy)); }
      return response;
    })));
  }
});
