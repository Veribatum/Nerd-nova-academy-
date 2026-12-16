// Nerd Nova Academy offline browser workstation, v1.4.25.
// The browser simulation and saved local progress remain available offline.
// Real VM verification, external docs, and cloud sync require their respective connections.
const CACHE = 'nerd-nova-academy-offline-v1.4.25';
const CORE = [
  './', './index.html', './css/academy.css',
  './js/app.js', './js/core/marine-hub.js', './js/core/progress.js',
  './js/core/sync.js', './js/lab/companion.js',
  './js/sim/config.js', './js/sim/engine.js', './js/sim/pcap.js', './js/sim/wifi.js',
  './js/data/missions.js', './js/data/config-missions.js', './js/data/wifi-missions.js',
  './js/data/crew.js', './js/data/manual.js', './js/data/real-labs.js',
  './js/ui/screens.js', './js/ui/config-editor.js', './js/ui/crew-screens.js',
  './js/ui/work-mode.js', './js/ui/utils.js', './assets/academy-mark.svg'
];
self.addEventListener('install', event => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await cache.addAll(CORE.map(path => new Request(new URL(path,self.registration.scope), {cache:'reload'})));
    await self.skipWaiting();
  })());
});
self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys.filter(k => k.startsWith('nerd-nova-academy-offline-') && k !== CACHE).map(k => caches.delete(k)));
    await self.clients.claim();
  })());
});
self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin || !url.pathname.startsWith(new URL(self.registration.scope).pathname)) return;
  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    const cached = await cache.match(request,{ignoreSearch:true});
    if (request.mode === 'navigate') {
      try {
        const response = await fetch(request);
        if(response.ok) await cache.put(new URL('./index.html',self.registration.scope).href,response.clone());
        return response;
      } catch {
        return cached || await cache.match(new URL('./index.html',self.registration.scope).href) || Response.error();
      }
    }
    // Serve the installed core and images offline; refresh the saved copy when online.
    try {
      const response = await fetch(request);
      if (response.ok && response.type === 'basic') await cache.put(request,response.clone());
      return response;
    } catch { return cached || Response.error(); }
  })());
});
