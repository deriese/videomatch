/**
 * ChatPanel — shows all partners from the last 30 days (including cancelled matches).
 * Unread dot per partner based on last-seen timestamp.
 */
import { useState, useEffect, useRef, useCallback } from 'react'
import { api, buildWsUrl, getTokenForWs } from '../lib/api'

const CHAT_DAYS = 30

function fmtTs(iso) {
  const d = new Date(iso)
  const now = new Date()
  if (d.toDateString() === now.toDateString()) {
    return `${String(d.getHours()).padStart(2,'0')}:${String(d.getMinutes()).padStart(2,'0')}`
  }
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

function Avatar({ name }) {
  const letter = (name || '?')[0].toUpperCase()
  return <div className="cpanel-avatar">{letter}</div>
}

function PartnerInfo({ matches }) {
  const now = new Date()
  const past    = matches.filter(m => new Date(m.scheduled_time) < now)
  const upcoming = matches.filter(m => ['matched','joined'].includes(m.status) && new Date(m.scheduled_time) >= now)
  const parts = []
  if (past.length)     parts.push(`${past.length} past call${past.length > 1 ? 's' : ''}`)
  if (upcoming.length) parts.push(`Next: ${new Date(upcoming[0].scheduled_time).toLocaleDateString(undefined, { weekday:'short', month:'short', day:'numeric', hour:'2-digit', minute:'2-digit' })}`)
  return <span className="cpanel-callhist">{parts.join(' · ') || 'No calls yet'}</span>
}

export default function ChatPanel({ matches, currentUserId }) {
  // Collect unique partners across all matches within the last 30 days
  const cutoff = new Date(Date.now() - CHAT_DAYS * 24 * 3600 * 1000)
  const partnerMap = {}
  matches.forEach(m => {
    if (new Date(m.scheduled_time) < cutoff) return
    if (!partnerMap[m.partner_id]) {
      partnerMap[m.partner_id] = { partnerId: m.partner_id, name: m.partner_display_name, matches: [] }
    }
    partnerMap[m.partner_id].matches.push(m)
  })
  const partners = Object.values(partnerMap)

  const [selectedId,    setSelectedId]    = useState(partners[0]?.partnerId ?? null)
  const [messages,      setMessages]      = useState([])
  const [input,         setInput]         = useState('')
  const [unreadByPartner, setUnreadByPartner] = useState({})
  const wsRef       = useRef(null)
  const bottomRef   = useRef(null)
  const lastSeenKey = useRef({})

  const selectedPartner = partners.find(p => p.partnerId === selectedId)

  // Active match for the selected partner (for WS connection)
  const activeMatch = selectedPartner?.matches
    .filter(m => ['matched','joined'].includes(m.status))
    .sort((a,b) => new Date(b.scheduled_time) - new Date(a.scheduled_time))[0] ?? null

  // Load history for selected partner
  const loadHistory = useCallback(async (partnerId) => {
    if (!partnerId) return
    const res = await api.get(`/chat/partner/${partnerId}/history`)
    if (res.ok) {
      const msgs = await res.json()
      setMessages(msgs)
      // Mark as read — record last message time for unread tracking
      if (msgs.length) {
        const latest = msgs[msgs.length - 1].timestamp
        lastSeenKey.current[partnerId] = latest
        setUnreadByPartner(prev => ({ ...prev, [partnerId]: 0 }))
      }
    }
  }, [])

  useEffect(() => { loadHistory(selectedId) }, [selectedId, loadHistory])

  // Scroll to bottom when messages change
  useEffect(() => { bottomRef.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages])

  // WebSocket for active match
  useEffect(() => {
    if (wsRef.current) { wsRef.current.close(); wsRef.current = null }
    if (!activeMatch) return

    const token = getTokenForWs()
    const ws = new WebSocket(buildWsUrl(`/ws/chat/${activeMatch.match_id}?token=${token}`))
    wsRef.current = ws

    ws.onmessage = e => {
      const msg = JSON.parse(e.data)
      setMessages(prev => [...prev, msg])
      if (String(msg.sender_id) !== String(currentUserId)) {
        // If partner panel not open, mark unread
        setUnreadByPartner(prev => ({ ...prev, [selectedId]: 0 }))
      }
    }
    ws.onerror = () => {}
    return () => ws.close()
  }, [activeMatch?.match_id])

  function sendMessage() {
    const text = input.trim()
    if (!text || !wsRef.current || wsRef.current.readyState !== 1) return
    wsRef.current.send(JSON.stringify({ text }))
    setInput('')
  }

  function selectPartner(pid) {
    setSelectedId(pid)
    setUnreadByPartner(prev => ({ ...prev, [pid]: 0 }))
  }

  if (partners.length === 0) {
    return (
      <div className="card">
        <p className="hint" style={{ padding: '1rem 0' }}>
          No conversations yet. Once you have a match, you can chat here.
        </p>
      </div>
    )
  }

  const isCancelled = activeMatch === null
    && selectedPartner?.matches.every(m => ['cancelled','completed','no_show'].includes(m.status))

  return (
    <div className="cpanel">
      {/* Partner list */}
      <div className="cpanel-list">
        {partners.map(p => (
          <button
            key={p.partnerId}
            className={`cpanel-partner${selectedId === p.partnerId ? ' active' : ''}`}
            onClick={() => selectPartner(p.partnerId)}
          >
            <Avatar name={p.name} />
            <span className="cpanel-name">{p.name}</span>
            {unreadByPartner[p.partnerId] > 0 && <span className="cpanel-unread-dot" />}
          </button>
        ))}
      </div>

      {/* Conversation */}
      <div className="cpanel-conv">
        {selectedPartner && (
          <div className="cpanel-callhist">
            <PartnerInfo matches={selectedPartner.matches} />
            {isCancelled && <span style={{ marginLeft: '.5rem', fontSize: '.73rem', color: 'var(--accent)' }}>• call cancelled</span>}
          </div>
        )}

        <div className="cpanel-messages">
          {messages.length === 0 && (
            <div style={{ color: 'var(--muted)', fontSize: '.85rem', textAlign: 'center', marginTop: '2rem' }}>
              No messages yet
            </div>
          )}
          {messages.map(msg => {
            const mine = String(msg.sender_id) === String(currentUserId)
            return (
              <div key={msg.id} className={`cpanel-msg${mine ? ' mine' : ''}`}>
                {!mine && <span className="cpanel-msg-author">{msg.display_name}</span>}
                <div className="cpanel-msg-text">{msg.text}</div>
                <span style={{ fontSize: '.65rem', color: 'var(--muted)', marginTop: '1px' }}>{fmtTs(msg.timestamp)}</span>
              </div>
            )
          })}
          <div ref={bottomRef} />
        </div>

        {activeMatch ? (
          <div className="cpanel-input-row">
            <input
              value={input}
              onChange={e => setInput(e.target.value)}
              onKeyDown={e => e.key === 'Enter' && !e.shiftKey && sendMessage()}
              placeholder="Type a message…"
            />
            <button className="btn-primary btn-sm" onClick={sendMessage}>Send</button>
          </div>
        ) : (
          <div style={{ padding: '.5rem .8rem', fontSize: '.78rem', color: 'var(--muted)', borderTop: '1px solid var(--border)', background: 'var(--surface2)' }}>
            {isCancelled ? 'This call was cancelled — messages are read-only.' : 'No active match — chat is read-only.'}
          </div>
        )}
      </div>
    </div>
  )
}
