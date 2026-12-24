/* Keeps the app's own files, so it opens at once and can say it is offline.
   Prices, stock and orders always come from the shop. */
const CACHE = 'app-{{v}}';
const SHELL = ['./', 'static/app.css?v={{v}}', 'static/app.js?v={{v}}', 'static/logo.svg'];
self.addEventListener('install', e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting())));
self.addEventListener('activate', e => e.waitUntil(caches.keys()
  .then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.origin !== location.origin || u.pathname.includes('/api/') || u.pathname.includes('/photo/')) return;
  if (e.request.mode === 'navigate') return e.respondWith(fetch(e.request).catch(() => caches.match('./')));
  e.respondWith(caches.match(e.request).then(hit => hit || fetch(e.request)));
});
