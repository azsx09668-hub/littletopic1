// 極簡 Service Worker：只快取圖示等靜態檔，Gradio 的即時請求一律走網路
const CACHE = "fx-linebot-v1";
const PRECACHE = ["/static/icons/icon-192.png", "/static/icons/icon-512.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(PRECACHE)));
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || !url.pathname.startsWith("/static/icons/")) return;
  e.respondWith(caches.match(e.request).then((hit) => hit || fetch(e.request)));
});
