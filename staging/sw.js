/* Receipts service worker.
   - Keeps a copy of the whole app (page, fonts, Supabase library, icons)
     so it opens and works with no signal.
   - A new deploy changes VERSION, so the browser installs the new worker in
     the background; the page then shows "New version ready" and only swaps
     when the lifter taps it, never mid-set.
   - Requests to other sites (Supabase, analytics) always go to the network.
   - Shows the lock-screen rest alert the server pushes when the clock
     runs out, and a tap on it opens the app.
   - The live app and the test copy (staging/) share one website, so each
     names its cache after itself and only ever clears its own old ones,
     and the live worker leaves the test copy's pages alone. */
const VERSION = '2026.12.09-2';
const SCOPE = new URL(self.registration.scope).pathname;
const TAG = /\/staging\/$/.test(SCOPE) ? 'staging' : 'live';
const CACHE = 'receipts-' + TAG + '-' + VERSION;
const SHELL = [
  './', './index.html', './manifest.webmanifest',
  './icon-192.png', './icon-512.png', './apple-touch-icon.png',
  './vendor/supabase.js',
  './fonts/archivo.woff2', './fonts/martian-mono.woff2',
  './fonts/instrument-serif.woff2', './fonts/instrument-serif-italic.woff2'
];

self.addEventListener('install', e => {
  /* cache:'reload' skips the browser's HTTP cache, so a new worker never
     stores a stale copy of the page */
  e.waitUntil(caches.open(CACHE).then(c =>
    Promise.all(SHELL.map(u => fetch(new Request(u, { cache: 'reload' })).then(r => {
      if (!r.ok) throw new Error(u + ' ' + r.status);
      return c.put(u, r);
    })))));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== CACHE && (k.startsWith('receipts-' + TAG + '-') || /^receipts-\d/.test(k))).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('message', e => {
  if (e.data && e.data.type === 'SKIP_WAITING') self.skipWaiting();
});

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (TAG === 'live' && url.pathname.startsWith(SCOPE + 'staging/')) return;
  if (req.mode === 'navigate') {
    e.respondWith(caches.open(CACHE)
      .then(c => c.match('./index.html'))
      .then(hit => hit || fetch(req)));
    return;
  }
  e.respondWith(caches.open(CACHE).then(c => c.match(req, { ignoreSearch: true }).then(hit => hit || fetch(req))));
});

/* the rest alert. iPhone requires every push to show a notification. */
self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { title: e.data ? e.data.text() : '' }; }
  e.waitUntil(self.registration.showNotification(d.title || 'Rest is up', {
    body: d.body || '',
    tag: d.tag || 'rest',
    renotify: true,
    icon: 'icon-192.png',
    badge: 'icon-192.png',
    vibrate: [220, 90, 220],
    data: { url: self.registration.scope }
  }));
});

self.addEventListener('notificationclick', e => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || self.registration.scope;
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(list => {
    for (const c of list) { if (c.url.indexOf(self.registration.scope) === 0 && 'focus' in c) return c.focus(); }
    return self.clients.openWindow(url);
  }));
});
