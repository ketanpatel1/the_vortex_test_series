const STATIC_CACHE = 'vortex-test-static-v1';
const PAGE_CACHE = 'vortex-test-pages-v1';
const MEDIA_CACHE = 'vortex-test-media-v1';

self.addEventListener('install', (event) => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(
        keys
          .filter((k) => ![STATIC_CACHE, PAGE_CACHE, MEDIA_CACHE].includes(k))
          .map((k) => caches.delete(k))
      )
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('message', (event) => {
  const data = event.data || {};
  if (data.type === 'PRECACHE_PAPER' && Array.isArray(data.urls)) {
    event.waitUntil(
      Promise.all(
        data.urls.map(async (url) => {
          try {
            const cacheName = url.includes('/static/images/')
              ? MEDIA_CACHE
              : url.includes('/static/')
                ? STATIC_CACHE
                : PAGE_CACHE;
            const cache = await caches.open(cacheName);
            const existing = await cache.match(url);
            if (!existing) {
              const resp = await fetch(url, { credentials: 'same-origin' });
              if (resp && resp.ok) {
                await cache.put(url, resp);
              }
            }
          } catch (_) {
            // Ignore individual failures; will retry or load normally.
          }
        })
      )
    );
  } else if (data.type === 'CLEAR_PAPER_CACHE' && Array.isArray(data.urls)) {
    event.waitUntil(
      caches.open(MEDIA_CACHE).then((cache) =>
        Promise.all(data.urls.map((url) => cache.delete(url)))
      )
    );
  }
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Never intercept API calls or auth endpoints
  if (url.pathname.startsWith('/api/')) return;

  // Cache-first for static assets & question/option images
  if (url.pathname.startsWith('/static/')) {
    const cacheName = url.pathname.startsWith('/static/images/') ? MEDIA_CACHE : STATIC_CACHE;
    event.respondWith(
      caches.match(req).then((cached) => {
        if (cached) return cached;
        return fetch(req).then((resp) => {
          if (resp && resp.ok) {
            const copy = resp.clone();
            caches.open(cacheName).then((c) => c.put(req, copy));
          }
          return resp;
        });
      })
    );
    return;
  }

  // Network-first (with 4s timeout fallback to cache) for /test/<id> pages
  if (url.pathname.startsWith('/test/')) {
    event.respondWith(
      new Promise((resolve) => {
        let settled = false;
        const timer = setTimeout(() => {
          if (settled) return;
          caches.match(req).then((cached) => {
            if (cached && !settled) {
              settled = true;
              resolve(cached);
            }
          });
        }, 4000);

        fetch(req)
          .then((resp) => {
            clearTimeout(timer);
            if (!settled) {
              settled = true;
              if (resp && resp.ok) {
                const copy = resp.clone();
                caches.open(PAGE_CACHE).then((c) => c.put(req, copy));
              }
              resolve(resp);
            }
          })
          .catch(() => {
            clearTimeout(timer);
            if (!settled) {
              settled = true;
              caches.match(req).then((cached) => {
                resolve(cached || new Response('Offline — please reconnect to load this test.', { status: 503 }));
              });
            }
          });
      })
    );
  }
});
