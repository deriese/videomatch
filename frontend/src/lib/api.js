/**
 * api.js — thin wrapper around fetch for all backend calls.
 *
 * Access token is stored in memory (module-level variable).
 * Refresh token is an HttpOnly cookie managed by the browser — we never touch it.
 * On 401, we attempt one silent refresh before failing.
 */

let _accessToken = null

export function setAccessToken(token) {
  _accessToken = token
}

export function getAccessToken() {
  return _accessToken
}

async function _request(method, path, body, retry = true) {
  const headers = { 'Content-Type': 'application/json' }
  if (_accessToken) headers['Authorization'] = `Bearer ${_accessToken}`

  const res = await fetch(path, {
    method,
    headers,
    credentials: 'include', // needed for refresh_token cookie
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })

  // Silent token refresh on 401
  if (res.status === 401 && retry) {
    const refreshed = await _refresh()
    if (refreshed) return _request(method, path, body, false)
  }

  return res
}

async function _refresh() {
  const res = await fetch('/auth/refresh', {
    method: 'POST',
    credentials: 'include',
  })
  if (!res.ok) {
    _accessToken = null
    return false
  }
  const data = await res.json()
  _accessToken = data.access_token
  return true
}

export const api = {
  post: (path, body) => _request('POST', path, body),
  get:  (path)       => _request('GET',  path),
  delete: (path, body) => _request('DELETE', path, body),
}

/** Try to restore session on page load via the refresh cookie. */
export async function tryRestoreSession() {
  const ok = await _refresh()
  return ok
}

/** Build an absolute WebSocket URL (works with Vite proxy and prod Caddy). */
export function buildWsUrl(path) {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${protocol}//${window.location.host}${path}`
}

/** Store token in memory AND expose for WS callers that need it directly. */
export function getTokenForWs() {
  return _accessToken ?? ''
}
