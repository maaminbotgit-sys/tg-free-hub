/* apk_service_worker: the app opens at once even on a slow connection.
   - CSS, JS, fonts and icons: stale-while-revalidate (from the cache at once, refreshed in the background)
   - the pages themselves: network first, and the cached copy when the network is slow (3s) or gone
   - /api/* is never cached (it is always the live data)
   Registered by web/core/apk-x.js only while the switch is on, and removed when it goes off. */
"use strict";
const VERSION = "hub-shell-v1";
const STATIC = /\.(?:css|js|woff2?|ttf|png|svg|webp|ico|jpg)$/i;
const PAGES = /\/(?:index|movies|music|my|me|status|features|download|terms|privacy)\.html$|\/$/;

self.addEventListener("install", (e) => {
  self.skipWaiting();
  e.waitUntil(caches.open(VERSION).then((c) => c.addAll(["core/ui.css", "core/features.js", "core/ux.js", "config.js"]).catch(() => {})));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k.startsWith("hub-shell-") && k !== VERSION).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

function swr(req) {
  return caches.open(VERSION).then((c) => c.match(req).then((hit) => {
    const net = fetch(req).then((r) => { if (r && r.ok && r.type === "basic") c.put(req, r.clone()); return r; }).catch(() => hit);
    return hit || net;
  }));
}
function networkFirst(req) {
  return caches.open(VERSION).then((c) => new Promise((ok) => {
    let done = false;
    const slow = setTimeout(() => c.match(req).then((hit) => { if (hit && !done) { done = true; ok(hit); } }), 3000);
    fetch(req).then((r) => {
      clearTimeout(slow);
      if (r && r.ok) c.put(req, r.clone());
      if (!done) { done = true; ok(r); }
    }).catch(() => { clearTimeout(slow); c.match(req).then((hit) => { if (!done) { done = true; ok(hit || Response.error()); } }); });
  }));
}
self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin || url.pathname.startsWith("/api/") || url.pathname.startsWith("/metrics")) return;
  if (STATIC.test(url.pathname)) { e.respondWith(swr(req)); return; }
  if (req.mode === "navigate" || PAGES.test(url.pathname)) e.respondWith(networkFirst(req));
});
