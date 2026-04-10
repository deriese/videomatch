/**
 * push.js — VAPID Web Push subscription management.
 *
 * Called once after login. Registers the service worker, subscribes to
 * push notifications using the server's VAPID public key, and sends
 * the subscription to POST /push/subscribe.
 */

import { api } from './api'

function _urlB64ToUint8Array(base64String) {
  const padding = '='.repeat((4 - (base64String.length % 4)) % 4)
  const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/')
  const raw = atob(base64)
  return Uint8Array.from([...raw].map(c => c.charCodeAt(0)))
}

export async function subscribeToPush() {
  if (!('serviceWorker' in navigator) || !('PushManager' in window)) return

  try {
    // Fetch VAPID public key
    const res = await api.get('/push/vapid-public-key')
    if (!res.ok) return // VAPID not configured on server
    const { public_key } = await res.json()

    const reg = await navigator.serviceWorker.ready
    const existing = await reg.pushManager.getSubscription()
    if (existing) {
      // Already subscribed — re-send to server in case it was lost
      await _sendSubscriptionToServer(existing)
      return
    }

    const subscription = await reg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: _urlB64ToUint8Array(public_key),
    })
    await _sendSubscriptionToServer(subscription)
  } catch (err) {
    console.warn('Push subscription failed:', err)
  }
}

async function _sendSubscriptionToServer(sub) {
  const json = sub.toJSON()
  await api.post('/push/subscribe', {
    endpoint: json.endpoint,
    p256dh:   json.keys.p256dh,
    auth:     json.keys.auth,
  })
}
