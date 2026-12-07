// Dropcut service worker: shows a notification when the studio finishes a film and opens that film on tap.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));

self.addEventListener('push', e => {
  let d = {};
  try {
    d = e.data.json();
  } catch (err) {
    d = {};
  }
  e.waitUntil(self.registration.showNotification(d.title || 'Dropcut', {
    body: d.body || '', tag: d.job || 'dropcut', icon: 'icon-192.png', badge: 'icon-192.png', data: {job: d.job || ''},
  }));
});

self.addEventListener('notificationclick', e => {
  e.notification.close();
  const job = (e.notification.data && e.notification.data.job) || '';
  e.waitUntil((async () => {
    const open = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
    for (const c of open) {
      if ('focus' in c) {
        if (job) c.postMessage({open: job});
        return c.focus();
      }
    }
    return self.clients.openWindow('./' + (job ? `#j=${job}` : ''));
  })());
});
