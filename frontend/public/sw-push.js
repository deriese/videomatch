/**
 * sw.js — Service Worker for Web Push notifications.
 *
 * Vite PWA (Workbox) generates its own SW for caching; this file handles
 * the push event that arrives when APScheduler fires a reminder.
 * Both are merged by vite-plugin-pwa via the `injectManifest` strategy,
 * but the simplest setup uses `generateSW` (default) and relies on the
 * pushnotificationhandler below being included via additionalManifestEntries.
 *
 * For now this is a standalone SW registered separately in main.jsx so that
 * push handling works even without the full Workbox build.
 */

self.addEventListener('push', event => {
  if (!event.data) return
  let data
  try { data = event.data.json() }
  catch { data = { title: 'VideoMatch', body: event.data.text() } }

  event.waitUntil(
    self.registration.showNotification(data.title ?? 'VideoMatch', {
      body: data.body ?? '',
      icon: '/pwa-192.png',
      badge: '/pwa-192.png',
      tag: 'videomatch-push',
      renotify: true,
    })
  )
})

self.addEventListener('notificationclick', event => {
  event.notification.close()
  event.waitUntil(clients.openWindow('/'))
})
