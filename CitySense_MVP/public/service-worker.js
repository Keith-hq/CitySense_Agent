const staticCache = 'citysense-offline-v2';

self.addEventListener('install', event => {
  event.waitUntil(caches.open(staticCache).then(cache => cache.addAll(['/offline.html', '/styles.css'])));
});

self.addEventListener('activate', event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(
    keys.filter(key => key.startsWith('citysense-offline-') && key !== staticCache).map(key => caches.delete(key))
  )).then(() => self.clients.claim()));
});

self.addEventListener('fetch', event => {
  if (event.request.method !== 'GET') return;
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin || url.pathname.startsWith('/api/')) return;
  if (event.request.mode === 'navigate') {
    event.respondWith(fetch(event.request).catch(() => caches.match('/offline.html')));
  } else if (url.pathname === '/styles.css') {
    event.respondWith(fetch(event.request).catch(() => caches.match('/styles.css')));
  }
});
