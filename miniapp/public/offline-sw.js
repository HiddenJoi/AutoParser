// Narrow registration scope ./offline. Never intercept the app, its API or Telegram.
const CACHE = 'autoparser-offline-reader-v1';
const resource = path => new URL(path, self.location.href).href;
const reader = resource('offline.html');
const cleanReader = resource('offline');
const assets = [reader, ...['offline.css', 'offline.js', 'style.css', 'SourceSans3.woff2'].map(resource)];
const mathAssets = ['markup.js', 'katex.min.js'].map(resource);

self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));

// Only the explicit save action prepares the offline reader. addAll replaces
// the whole shell atomically, retaining a usable previous copy on failure.
self.addEventListener('message', event => {
  const port = event.ports[0];
  if (!port || event.data?.type !== 'prepare-reader' || event.origin !== self.location.origin) return;
  event.waitUntil((async () => {
    try {
      const cache = await caches.open(CACHE);
      const shell = event.data.math === true ? [...assets, ...mathAssets] : assets;
      await cache.addAll(shell.map(url => new Request(url, {
        credentials: 'omit', mode: 'same-origin', cache: 'no-store',
      })));
      port.postMessage({ ready: true });
    } catch {
      port.postMessage({ ready: false });
    }
  })());
});

self.addEventListener('fetch', event => {
  const { request } = event;
  const url = request.url === cleanReader ? reader : request.url;
  if (request.method !== 'GET' || !(assets.includes(url) || mathAssets.includes(url))) return;
  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    const cached = await cache.match(url);
    if (!cached) return fetch(request);
    // Static hosts may redirect /offline.html to the extensionless URL.
    if (cached.redirected) return new Response(cached.body, { headers: cached.headers });
    return cached;
  })());
});
