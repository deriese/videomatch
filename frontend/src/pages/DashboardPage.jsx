import { useState, useEffect, useCallback, useRef } from 'react'
import { api, getAccessToken } from '../lib/api'
import WeekCalendar from '../components/WeekCalendar'
import ChatPanel    from '../components/ChatPanel'

const DAY_SHORT = ['Sun','Mon','Tue','Wed','Thu','Fri','Sat']

// ---------------------------------------------------------------------------
// Inline SVG icons
// ---------------------------------------------------------------------------

function IconClose() {
  return (
    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" aria-hidden="true">
      <line x1="18" y1="6" x2="6" y2="18"/>
      <line x1="6" y1="6" x2="18" y2="18"/>
    </svg>
  )
}

function IconPlus() {
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" aria-hidden="true">
      <line x1="12" y1="5" x2="12" y2="19"/>
      <line x1="5" y1="12" x2="19" y2="12"/>
    </svg>
  )
}

function IconCalendar() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="3" y="4" width="18" height="18" rx="2" ry="2"/>
      <line x1="16" y1="2" x2="16" y2="6"/>
      <line x1="8"  y1="2" x2="8"  y2="6"/>
      <line x1="3"  y1="10" x2="21" y2="10"/>
    </svg>
  )
}

function fmtTime(iso) {
  const d = new Date(iso)
  return `${String(d.getHours()).padStart(2,'0')}:${String(d.getMinutes()).padStart(2,'0')}`
}
function fmtDate(iso) {
  const d = new Date(iso)
  return `${DAY_SHORT[d.getDay()]} ${String(d.getDate()).padStart(2,'0')}.${String(d.getMonth()+1).padStart(2,'0')}.`
}
function fmtDateTime(iso) {
  return new Date(iso).toLocaleString(undefined, {
    weekday:'short', month:'short', day:'numeric', hour:'2-digit', minute:'2-digit',
  })
}
function statusBadge(status) {
  const labels = { matched:'Scheduled', joined:'In call', completed:'Done', no_show:'Missed', cancelled:'Cancelled' }
  return <span className={`badge badge-${status}`}>{labels[status] ?? status}</span>
}
function groupByDay(avails) {
  const map = {}
  avails.forEach(a => {
    const key = fmtDate(a.start_time)
    if (!map[key]) map[key] = []
    map[key].push(a)
  })
  return Object.entries(map).sort()
}

function ICalButton({ matchId }) {
  const tok = getAccessToken() || ''
  const url = `/schedule/match/${matchId}/ical${tok ? `?token=${encodeURIComponent(tok)}` : ``}`
  return (
    <a href={url} download className="btn-ghost btn-sm" title="Add to Calendar"
       style={{ textDecoration:'none', display:'inline-flex', alignItems:'center', gap:'.3rem' }}>
      <IconCalendar /> iCal
    </a>
  )
}

/* ── Cancel Modal ── */
function CancelModal({ match, onConfirm, onClose }) {
  const [reason, setReason] = useState('')
  const [busy,   setBusy]   = useState(false)
  const [err,    setErr]    = useState(null)
  const max = 500

  async function submit() {
    if (!reason.trim()) { setErr('Please enter a reason.'); return }
    setBusy(true)
    const ok = await onConfirm(match.match_id, reason.trim())
    if (!ok) { setBusy(false); setErr('Could not cancel – please try again.') }
  }

  return (
    <div className="modal-overlay" onClick={e => e.target === e.currentTarget && onClose()}>
      <div className="modal-box">
        <h3>Cancel call with {match.partner_display_name}</h3>
        <p>Please let {match.partner_display_name} know why you're cancelling. They'll see this in their dashboard.</p>
        <textarea
          placeholder="e.g. Something came up at work, really sorry!"
          value={reason}
          onChange={e => { setReason(e.target.value.slice(0,max)); setErr(null) }}
          rows={4}
          autoFocus
        />
        <div className="char-count">{reason.length}/{max}</div>
        {err && <p className="error">{err}</p>}
        <div className="modal-actions">
          <button className="btn-ghost" onClick={onClose} disabled={busy}>Keep call</button>
          <button className="btn-primary btn-danger" onClick={submit} disabled={busy || !reason.trim()}>
            {busy ? 'Cancelling…' : 'Cancel call'}
          </button>
        </div>
      </div>
    </div>
  )
}

/* ── Main Dashboard ── */
export default function DashboardPage({ user, onJoinCall, onLogout, onUnreadChange }) {
  const [matches,        setMatches]        = useState([])
  const [availabilities, setAvailabilities] = useState([])
  const [aggregate,      setAggregate]      = useState({})
  const [notice,         setNotice]         = useState(null)
  const [tab,            setTab]            = useState('schedule')
  const [calOpen,        setCalOpen]        = useState(false)
  const [cancelTarget,   setCancelTarget]   = useState(null)
  const [unread,         setUnread]         = useState(0)
  const [config,         setConfig]         = useState({ min_advance_hours: 1, call_duration_minutes: 15 })
  const lastSeenRef  = useRef(localStorage.getItem('chat_last_seen') || new Date(0).toISOString())
  const prevMatchIds = useRef(new Set())

  const load = useCallback(async () => {
    const [mRes, aRes, agRes] = await Promise.all([
      api.get('/schedule/matches'),
      api.get('/schedule/pending'),
      api.get('/schedule/availability/aggregate'),
    ])
    if (mRes.ok) {
      const newMatches = await mRes.json()
      newMatches.forEach(m => {
        if (!prevMatchIds.current.has(m.match_id) && prevMatchIds.current.size > 0) {
          setNotice({ msg: `New match with ${m.partner_display_name}!`, type: 'success' })
        }
      })
      prevMatchIds.current = new Set(newMatches.map(m => m.match_id))
      setMatches(newMatches)
    }
    if (aRes.ok)  setAvailabilities(await aRes.json())
    if (agRes.ok) {
      // Python datetime.isoformat() uses "+00:00" for UTC; JS toISOString() uses "Z".
      // Normalise all keys to JS format so WeekCalendar lookups match.
      const raw = await agRes.json()
      const norm = {}
      for (const [k, v] of Object.entries(raw)) norm[new Date(k).toISOString()] = v
      setAggregate(norm)
    }
  }, [])

  const pollUnread = useCallback(async () => {
    const since = lastSeenRef.current
    const res = await api.get(`/chat/unread?since=${encodeURIComponent(since)}`)
    if (res.ok) {
      const { unread: n } = await res.json()
      setUnread(n)
      onUnreadChange?.(n)
    }
  }, [onUnreadChange])

  useEffect(() => {
    // Fetch runtime config for calendar cutoff
    fetch('/config').then(r => r.json()).then(c => setConfig(c)).catch(() => {})
    load(); pollUnread()
    const t1 = setInterval(load, 10_000)
    const t2 = setInterval(pollUnread, 15_000)
    return () => { clearInterval(t1); clearInterval(t2) }
  }, [load, pollUnread])

  function markChatRead() {
    const now = new Date().toISOString()
    lastSeenRef.current = now
    localStorage.setItem('chat_last_seen', now)
    setUnread(0)
    onUnreadChange?.(0)
  }

  async function handleAdd(startISO, endISO) {
    const tempId = 'temp-' + Date.now()
    setAvailabilities(prev => [...prev,
      { id: tempId, start_time: startISO, end_time: endISO, status: 'pending', _temp: true }
    ])
    const res  = await api.post('/schedule/availability', { start_time: startISO, end_time: endISO })
    const data = await res.json()
    setAvailabilities(prev => prev.filter(a => a.id !== tempId))
    if (!res.ok) { setNotice({ msg: data.detail || 'Could not add slot', type: 'warn' }); return }
    if (data.status === 'matched') {
      setNotice({ msg: `🎉 Matched with ${data.match.partner_display_name}!`, type: 'success' })
    }
    await load()
  }

  async function handleDeleteAvail(id) {
    setAvailabilities(prev => prev.filter(a => a.id !== id))
    await api.delete(`/schedule/availability/${id}`)
    await load()
  }

  async function handleCancelMatch(matchId, reason) {
    const res = await api.delete(`/schedule/match/${matchId}`, { reason })
    if (!res.ok) {
      const d = await res.json()
      setNotice({ msg: d.detail || 'Cannot cancel', type: 'warn' })
      return false
    }
    setCancelTarget(null)
    await load()
    return true
  }

  function canJoin(m) {
    const opens = new Date(m.scheduled_time).getTime() - 15 * 60 * 1000
    return Date.now() >= opens && ['matched','joined'].includes(m.status)
  }
  function canCancel(m) {
    return m.status === 'matched' && new Date() < new Date(m.cancel_before)
  }

  const activeMatches    = matches.filter(m => ['matched','joined'].includes(m.status))
  const cancelledMatches = matches.filter(m => m.status === 'cancelled')
  const pastMatches      = matches.filter(m => ['completed','no_show'].includes(m.status))
  const realAvails       = availabilities.filter(a => !a._temp)
  const byDay            = groupByDay(realAvails)

  // Merged upcoming + cancelled, sorted by scheduled_time desc
  const upcomingAndCancelled = [
    ...activeMatches.map(m => ({ ...m, _type: 'active' })),
    ...cancelledMatches.map(m => ({ ...m, _type: 'cancelled' })),
  ].sort((a, b) => new Date(b.scheduled_time) - new Date(a.scheduled_time))

  return (
    <div className="dashboard">
      {cancelTarget && (
        <CancelModal
          match={cancelTarget}
          onConfirm={handleCancelMatch}
          onClose={() => setCancelTarget(null)}
        />
      )}

      <header className="dash-header">
        <span className="dash-logo">VM</span>
        <span className="dash-name">Hey, {user.display_name}</span>
        <div className="dash-tabs">
          <button className={tab === 'schedule' ? 'active' : ''} onClick={() => setTab('schedule')}>
            Schedule
          </button>
          <button
            className={tab === 'chat' ? 'active' : ''}
            onClick={() => { setTab('chat'); markChatRead() }}
            style={{ position:'relative' }}
          >
            Chat
            {unread > 0 && <span className="tab-badge">{unread > 9 ? '9+' : unread}</span>}
          </button>
        </div>
        <button className="btn-ghost" onClick={onLogout}>Sign out</button>
      </header>

      {notice && (
        <div className={`dash-notice ${notice.type}`}>
          {notice.msg}
          <button onClick={() => setNotice(null)} aria-label="Dismiss"><IconClose /></button>
        </div>
      )}

      {tab === 'schedule' && (
        <>
          {/* ── Upcoming + Cancelled combined ── */}
          <section className="card upcoming-card">
            <h2>Calls</h2>
            {upcomingAndCancelled.length === 0 ? (
              <p className="hint">No calls yet — add your availability below.</p>
            ) : (
              <ul className="match-list">
                {upcomingAndCancelled.map(m => {
                  const isCancelled = m._type === 'cancelled'
                  return (
                    <li key={m.match_id} className={`match-item${isCancelled ? ' cancelled-item' : ''}`}>
                      <div className="match-info" style={{ flexDirection:'column', alignItems:'flex-start', gap:'.3rem' }}>
                        <div style={{ display:'flex', alignItems:'center', gap:'.5rem', flexWrap:'wrap' }}>
                          <strong className="match-partner">{m.partner_display_name}</strong>
                          <span className="match-time">{fmtDateTime(m.scheduled_time)}</span>
                          {statusBadge(m.status)}
                          {isCancelled && m.cancelled_by_me && <span className="hint-sm">(you cancelled)</span>}
                        </div>
                        {isCancelled && m.cancel_reason && (
                          <div className="cancel-reason-box">
                            <strong>{m.cancelled_by_me ? 'Your reason:' : `${m.partner_display_name} wrote:`}</strong>{' '}
                            {m.cancel_reason}
                          </div>
                        )}
                      </div>
                      <div className="match-actions">
                        <ICalButton matchId={m.match_id} />
                        {!isCancelled && canJoin(m) && (
                          <button className="btn-primary btn-sm" onClick={() => onJoinCall(m)}>Join →</button>
                        )}
                        {!isCancelled && !canJoin(m) && m.status === 'matched' && (
                          <span className="hint-sm">Opens 15 min before</span>
                        )}
                        {!isCancelled && canCancel(m) && (
                          <button className="btn-ghost btn-sm" onClick={() => setCancelTarget(m)}>Cancel</button>
                        )}
                      </div>
                    </li>
                  )
                })}
              </ul>
            )}
          </section>

          {/* ── Availability overview ── */}
          <section className="card">
            <div className="avail-header">
              <h2>My availability</h2>
              <button
                className={`btn-primary btn-sm${calOpen ? ' active' : ''}`}
                onClick={() => setCalOpen(v => !v)}
                style={{ display:'inline-flex', alignItems:'center', gap:'.35rem' }}
              >
                {calOpen ? <><IconClose /> Close</> : <><IconPlus /> Add availability</>}
              </button>
            </div>

            {byDay.length === 0 && !calOpen ? (
              <p className="hint">No availability set. Click "Add availability" to get started.</p>
            ) : (
              <table className="avail-table">
                <tbody>
                  {byDay.map(([dateLabel, slots]) => (
                    <tr key={dateLabel}>
                      <td className="avail-date">{dateLabel}</td>
                      <td className="avail-slots">
                        {slots.map(a => (
                          <span key={a.id} className={`avail-chip avail-chip-${a.status}`}>
                            {fmtTime(a.start_time)}–{fmtTime(a.end_time)}
                            {a.status === 'pending' && (
                              <button className="avail-chip-del" onClick={() => handleDeleteAvail(a.id)} aria-label="Remove"><IconClose /></button>
                            )}
                          </span>
                        ))}
                        {availabilities.filter(a => a._temp && fmtDate(a.start_time) === dateLabel).map(a => (
                          <span key={a.id} className="avail-chip avail-chip-saving">
                            {fmtTime(a.start_time)}–{fmtTime(a.end_time)} saving…
                          </span>
                        ))}
                      </td>
                      <td className="avail-status">
                        {slots.every(s => s.status === 'matched')
                          ? statusBadge('matched')
                          : <span className="badge badge-pending">Searching…</span>
                        }
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}

            {calOpen && (
              <div className="cal-wrapper">
                <p className="hint cal-hint">
                  Drag to mark free windows. Review your selections below, then click <strong>Save slots</strong>.
                </p>
                <WeekCalendar
                  availabilities={availabilities}
                  matches={activeMatches}
                  onAdd={handleAdd}
                  onDelete={handleDeleteAvail}
                  minAdvanceHours={config.min_advance_hours}
                  aggregate={aggregate}
                />
              </div>
            )}
          </section>

          {/* ── Past calls ── */}
          {pastMatches.length > 0 && (
            <section className="card">
              <h2>Past calls</h2>
              <ul className="match-list">
                {pastMatches.slice(0,5).map(m => (
                  <li key={m.match_id} className="match-item">
                    <div className="match-info">
                      <span className="match-partner">{m.partner_display_name}</span>
                      <span className="match-time">{fmtDateTime(m.scheduled_time)}</span>
                      {statusBadge(m.status)}
                    </div>
                    <ICalButton matchId={m.match_id} />
                  </li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}

      {tab === 'chat' && (
        <ChatPanel matches={matches} currentUserId={user.id} />
      )}
    </div>
  )
}
