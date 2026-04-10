import { useState } from 'react'
import { api, setAccessToken } from '../lib/api'
import { subscribeToPush } from '../lib/push'

const LANGUAGES = [
  { code: 'de', label: 'DE', name: 'Deutsch' },
  { code: 'en', label: 'EN', name: 'English' },
  { code: 'tr', label: 'TR', name: 'Türkçe' },
  { code: 'ar', label: 'AR', name: 'العربية' },
  { code: 'ru', label: 'RU', name: 'Русский' },
  { code: 'pl', label: 'PL', name: 'Polski' },
  { code: 'it', label: 'IT', name: 'Italiano' },
  { code: 'fr', label: 'FR', name: 'Français' },
  { code: 'es', label: 'ES', name: 'Español' },
  { code: 'fa', label: 'FA', name: 'فارسی' },
  { code: 'ro', label: 'RO', name: 'Română' },
  { code: 'nl', label: 'NL', name: 'Nederlands' },
]

function parseError(detail) {
  if (!detail) return 'Unknown error'
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return detail.map(e => e.msg ?? JSON.stringify(e)).join(' · ')
  return JSON.stringify(detail)
}

export default function LoginPage({ onLogin }) {
  const [mode,      setMode]      = useState('login')
  const [email,     setEmail]     = useState('')
  const [password,  setPassword]  = useState('')
  const [password2, setPassword2] = useState('')
  const [name,      setName]      = useState('')
  const [langs,     setLangs]     = useState(['en'])
  const [error,     setError]     = useState(null)
  const [loading,   setLoading]   = useState(false)

  function toggleLang(code) {
    setLangs(prev => {
      if (prev.includes(code)) return prev.length > 1 ? prev.filter(c => c !== code) : prev
      if (prev.length >= 5) return prev
      return [...prev, code]
    })
  }

  function validate() {
    if (mode === 'register') {
      if (name.trim().length < 2)     return 'Display name must be at least 2 characters'
      if (password.length < 8)        return 'Password must be at least 8 characters'
      if (password !== password2)     return 'Passwords do not match'
      if (langs.length === 0)         return 'Select at least one language'
      // Basic email format check
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return 'Please enter a valid email address'
    }
    return null
  }

  async function handleSubmit() {
    const ve = validate()
    if (ve) { setError(ve); return }
    setError(null)
    setLoading(true)
    try {
      if (mode === 'register') {
        const res = await api.post('/auth/register', {
          email, password, display_name: name.trim(), languages: langs,
        })
        if (!res.ok) {
          setError(parseError((await res.json()).detail) || 'Registration failed')
          return
        }
      }

      const res = await api.post('/auth/login', { email, password })
      if (!res.ok) {
        setError(parseError((await res.json()).detail) || 'Invalid email or password')
        return
      }
      const { access_token } = await res.json()
      setAccessToken(access_token)
      subscribeToPush().catch(() => {})
      const me = await (await api.get('/auth/me')).json()
      onLogin(me)
    } catch {
      setError('Network error — is the server running?')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="auth-page">
      <div className="auth-card">
        <div className="auth-logo">VM</div>
        <h1>VideoMatch</h1>
        <p className="auth-sub">1:1 conversations, scheduled.</p>

        <div className="tab-bar">
          <button className={mode === 'login'    ? 'active' : ''} onClick={() => { setMode('login');    setError(null) }}>Sign in</button>
          <button className={mode === 'register' ? 'active' : ''} onClick={() => { setMode('register'); setError(null) }}>Create account</button>
        </div>

        <div className="form">
          {mode === 'register' && (
            <>
              <label>Display name
                <input value={name} onChange={e => setName(e.target.value)}
                  placeholder="Your name (min. 2 characters)" autoComplete="name" />
              </label>

              <div className="lang-field">
                <span className="field-label">Languages you speak <em>(up to 5)</em></span>
                <div className="lang-chips">
                  {LANGUAGES.map(l => (
                    <button
                      key={l.code}
                      type="button"
                      title={l.name}
                      className={`lang-chip ${langs.includes(l.code) ? 'selected' : ''}`}
                      onClick={() => toggleLang(l.code)}
                    >
                      {l.label}
                    </button>
                  ))}
                </div>
              </div>
            </>
          )}

          <label>Email
            <input type="email" value={email} onChange={e => setEmail(e.target.value)}
              placeholder="you@example.com" autoComplete="email" />
          </label>
          <label>{mode === 'register' ? 'Password (min. 8 characters)' : 'Password'}
            <input type="password" value={password} onChange={e => setPassword(e.target.value)}
              placeholder="••••••••"
              autoComplete={mode === 'register' ? 'new-password' : 'current-password'}
              onKeyDown={e => mode === 'login' && e.key === 'Enter' && handleSubmit()} />
          </label>
          {mode === 'register' && (
            <label>Confirm password
              <input type="password" value={password2} onChange={e => setPassword2(e.target.value)}
                placeholder="••••••••" autoComplete="new-password"
                onKeyDown={e => e.key === 'Enter' && handleSubmit()} />
            </label>
          )}

          {error && <p className="error">{error}</p>}

          <button className="btn-primary" onClick={handleSubmit} disabled={loading}>
            {loading ? 'Please wait…' : mode === 'login' ? 'Sign in' : 'Create account'}
          </button>
        </div>
      </div>
    </div>
  )
}
