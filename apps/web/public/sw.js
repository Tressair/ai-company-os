// AI Company OS phone app service worker (see docs/PHONE_APP.md).
// Deliberately small: it only shows a friendly offline page when the PC cannot be reached.
// It never stores API answers or pages, so no company data is kept on the phone.
const CACHE = "aico-shell-v1";
const SHELL = ["/offline.html", "/icons/icon-192.png"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  // The offline page's own picture comes from the small cache above (it holds no company data).
  if (url.origin === self.location.origin && SHELL.includes(url.pathname) && url.pathname !== "/offline.html") {
    event.respondWith(caches.match(req).then((hit) => hit || fetch(req)));
    return;
  }
  // Only page loads get the offline fallback. API calls, the live event stream and everything else go
  // straight to the network, untouched.
  if (req.mode !== "navigate") return;
  event.respondWith(fetch(req).catch(() => caches.match("/offline.html")));
});
