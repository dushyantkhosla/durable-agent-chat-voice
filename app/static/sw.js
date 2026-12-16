/* Minimal PWA service worker: network-first, cache only successful static GETs.
   Never cache API responses or SSE streams. */
const CACHE = 'agent-blueprint-v1';
const STATIC_PATHS = ['/manifest.json', '/icons/icon-192.png', '/icons/icon-512.png'];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) =>
        Promise.allSettled(
          STATIC_PATHS.map(async (url) => {
            const response = await fetch(url, { cache: 'reload' });
            if (response.ok && !response.redirected) await cache.put(url, response);
          })
        )
      )
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/')) return;

  event.respondWith(
    fetch(request)
      .then((response) => {
        if (
          response.ok &&
          !response.redirected &&
          (url.pathname.startsWith('/_app/') ||
            url.pathname.startsWith('/icons/') ||
            STATIC_PATHS.includes(url.pathname))
        ) {
          const copy = response.clone();
          caches.open(CACHE).then((cache) => cache.put(request, copy)).catch(() => undefined);
        }
        return response;
      })
      .catch(async () => {
        const cached = await caches.match(request);
        if (cached) return cached;
        return new Response('Offline', { status: 503, headers: { 'content-type': 'text/plain' } });
      })
  );
});
