// Scoped to /login. Never intercept the document, authentication or other assets.
const cacheName = 'autodev-login-films-v1';
const film = /^https:\/\/auto-dev-oss\.oss-cn-chengdu\.aliyuncs\.com\/autodev-static\/v1\/login\/(seasons|surf)\.[a-f0-9]{20}\.mp4$/;
self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));

self.addEventListener('fetch', event => {
  const request = event.request;
  const match = film.exec(request.url);
  if (!match || request.destination !== 'video' || request.method !== 'GET' || request.mode !== 'no-cors') return;
  // Store one *whole* immutable response. A browser's 206 Range request cannot
  // be put in Cache Storage. This public OSS bucket does not require CORS.
  const cache = caches.open(cacheName);
  const result = cache.then(async store => {
    const hit = await store.match(request.url);
    if (hit) return {response: hit};
    const response = await fetch(request.url, {mode: 'no-cors', credentials: 'omit'});
    const save = store.put(request.url, response.clone()).then(async () => {
      for (const key of await store.keys()) {
        if (key.url !== request.url && film.exec(key.url)?.[1] === match[1]) await store.delete(key);
      }
    });
    return {response, save};
  });
  event.respondWith(result.then(({response}) => response, () => fetch(request)));
  event.waitUntil(result.then(({save}) => save).catch(() => {}));
});

// Opaque responses hide HTTP status. Discard any entry the decoder rejected.
self.addEventListener('message', event => {
  const url = event.data?.failedFilm;
  if (typeof url === 'string' && film.test(url)) {
    event.waitUntil(caches.open(cacheName).then(store => store.delete(url)));
  }
});
