// The store app's service worker (PRD v1.5 section 9). It makes the app installable and keeps
// only the page shell: the pages (their CSS and script are inline), the manifest and the icons.
// Nothing under /api/ is ever cached or answered from here: cart and orders are always live.
const CACHE = 'store-shell-v2';
const SHELL = ['/', '/cart', '/orders', '/categories', '/search', '/manifest.webmanifest',
  '/icons/icon-192.png', '/icons/icon-512.png'];
const OFFLINE = '<!doctype html><html lang="en"><meta charset="utf-8">' +
  '<meta name="viewport" content="width=device-width, initial-scale=1"><title>No connection</title>' +
  '<body style="margin:0;padding:32px 16px;text-align:center;background:#f6f4ee;color:#1f2a24;' +
  'font:18px/1.4 system-ui,sans-serif"><h1 style="font-size:22px">No connection</h1>' +
  '<p>Check the internet and try again.</p></body></html>';

self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', event => {
  event.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(key => key !== CACHE).map(key => caches.delete(key))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', event => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== 'GET' || url.origin !== self.location.origin) return;
  // Live data: straight to the network, never cached, never answered from a cache.
  if (url.pathname.startsWith('/api/')) return;
  const inShell = SHELL.includes(url.pathname);
  if (request.mode === 'navigate') {
    // Network first, so a page is always the newest. Offline: the cached shell, or "No connection".
    event.respondWith(fetch(request).then(response => {
      if (response.ok && inShell) {
        const copy = response.clone();
        caches.open(CACHE).then(cache => cache.put(url.pathname, copy));
      }
      return response;
    // Every page is the same app shell, so any cached page can stand in for an aisle or order.
    }).catch(() => caches.match(url.pathname).then(hit => hit || caches.match('/'))
      .then(hit => hit || new Response(OFFLINE,
      {status: 503, headers: {'content-type': 'text/html; charset=utf-8'}}))));
    return;
  }
  if (inShell) {
    event.respondWith(caches.match(url.pathname).then(hit => hit || fetch(request)));
  }
});
