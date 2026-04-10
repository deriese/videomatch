/**
 * CallPage — full-screen video call with sidebar chat.
 *
 * Call flow phases (all times relative to match.scheduled_time):
 *   waiting  — before scheduled_time: black overlay, countdown to start
 *   present  — 0:00–1:00:  both sit silently together
 *   speakA   — 1:00–8:00:  one person speaks, the other listens
 *   speakB   — 8:00–15:00: roles swap
 * Speaker/listener assignment is deterministic: the "caller" (lower user-id
 * string) speaks first. Both peers compute the same result independently.
 *
 * Local video PIP rendered inside .video-local-wrap (position:absolute,
 * bottom-right) so it overlays the remote video correctly.
 *
 * Chat WS reconnects automatically on drop and re-fetches history so
 * messages sent while disconnected aren't missed.
 */
import { useEffect, useRef, useState, useCallback } from 'react'
import { useWebRTC } from '../hooks/useWebRTC'
import { api, getAccessToken } from '../lib/api'

const CALL_DURATION_SEC = 15 * 60   // 15 minutes from scheduled_time

function fmt(secs) {
  if (secs < 0) secs = 0
  const m = Math.floor(secs / 60)
  const s = secs % 60
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
}

// ---------------------------------------------------------------------------
// Phase logic
//
// isSpeakerFirst: true for the "caller" (lower user-id string). Both peers
// independently compute the same value so there's no coordination needed.
// ---------------------------------------------------------------------------
function getPhase(secondsUntilStart, elapsedSec, isSpeakerFirst) {
  if (secondsUntilStart > 0) {
    return {
      key: 'waiting',
      prompt: `Session starts in ${fmt(secondsUntilStart)}`,
      showTimer: false,
    }
  }
  if (elapsedSec < 60) {
    return {
      key: 'present',
      prompt: 'Be present with each other — no talking yet 🤫',
      showTimer: true,
    }
  }
  if (elapsedSec < 8 * 60) {
    return {
      key: 'speakA',
      prompt: isSpeakerFirst
        ? 'Your turn to speak — share your day 💬'
        : 'Your turn to listen — give your full attention 👂',
      showTimer: true,
    }
  }
  return {
    key: 'speakB',
    prompt: isSpeakerFirst
      ? 'Now listen — your partner will share 👂'
      : 'Your turn to speak — share your day 💬',
    showTimer: true,
  }
}

// ---------------------------------------------------------------------------
// SVG icons
// ---------------------------------------------------------------------------
function IconMic({ muted }) {
  return muted ? (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <line x1="1" y1="1" x2="23" y2="23"/>
      <path d="M9 9v3a3 3 0 0 0 5.12 2.12M15 9.34V4a3 3 0 0 0-5.94-.6"/>
      <path d="M17 16.95A7 7 0 0 1 5 12v-2m14 0v2a7 7 0 0 1-.11 1.23"/>
      <line x1="12" y1="19" x2="12" y2="23"/><line x1="8" y1="23" x2="16" y2="23"/>
    </svg>
  ) : (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"/>
      <path d="M19 10v2a7 7 0 0 1-14 0v-2"/>
      <line x1="12" y1="19" x2="12" y2="23"/><line x1="8" y1="23" x2="16" y2="23"/>
    </svg>
  )
}
function IconCamera({ off }) {
  return off ? (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <line x1="1" y1="1" x2="23" y2="23"/>
      <path d="M21 21H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h3m3-3h6l2 3h4a2 2 0 0 1 2 2v9.34"/>
      <circle cx="12" cy="13" r="3"/>
    </svg>
  ) : (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M23 7l-7 5 7 5V7z"/>
      <rect x="1" y="5" width="15" height="14" rx="2" ry="2"/>
    </svg>
  )
}
function IconLeave() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M10.68 13.31a16 16 0 0 0 3.41 2.6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7 2 2 0 0 1 1.72 2v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07A19.42 19.42 0 0 1 4.43 9.64a19.79 19.79 0 0 1-3.07-8.7A2 2 0 0 1 3.34 1h3a2 2 0 0 1 2 1.72c.127.96.361 1.903.7 2.81a2 2 0 0 1-.45 2.11L7.31 8.91"/>
      <line x1="17" y1="3" x2="23" y2="9"/><line x1="23" y1="3" x2="17" y2="9"/>
    </svg>
  )
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------
export default function CallPage({ match, user, onLeave }) {
  const isSpeakerFirst = String(user.id) < String(match.partner_id)

  // scheduledMs/callEndMs declared first — referenced by everything below
  // (windowOpenMs, phase computation, timer effect). Keeping them here avoids
  // the temporal dead zone: const is not hoisted, so any reference before this
  // line would be a ReferenceError at render time (white screen).
  const scheduledMs = new Date(match.scheduled_time).getTime()
  const callEndMs   = scheduledMs + CALL_DURATION_SEC * 1000

  // Only open the signaling socket once the join window is open (5 min before start).
  // Before that, useWebRTC is a no-op (roomId=null) and the waiting overlay is shown.
  // This prevents 403 spam in the server logs and pointless reconnect loops.
  const EARLY_JOIN_WINDOW_MS = 5 * 60 * 1000
  const windowOpenMs = scheduledMs - EARLY_JOIN_WINDOW_MS
  const [windowOpen, setWindowOpen] = useState(() => Date.now() >= windowOpenMs)

  useEffect(() => {
    if (windowOpen) return
    const delay = Math.max(0, windowOpenMs - Date.now())
    const t = setTimeout(() => setWindowOpen(true), delay)
    return () => clearTimeout(t)
  }, [windowOpen, windowOpenMs])

  const { localStream, remoteStream, callState, error,
          micMuted, camOff, toggleMic, toggleCam, hangUp } =
    useWebRTC(windowOpen ? match.room_id : null, user.id, match.partner_id)

  const [messages, setMessages] = useState([])
  const [text,     setText]     = useState('')
  const [tick,     setTick]     = useState(0)    // drives timer re-render

  const localVideoRef  = useRef(null)
  const remoteVideoRef = useRef(null)
  const wsChatRef      = useRef(null)
  const chatEndRef     = useRef(null)
  const timerRef       = useRef(null)
  const chatCancelRef  = useRef(false)

  // Attach streams to video elements whenever they change
  useEffect(() => {
    if (localVideoRef.current  && localStream)  localVideoRef.current.srcObject  = localStream
    if (remoteVideoRef.current && remoteStream) remoteVideoRef.current.srcObject = remoteStream
  }, [localStream, remoteStream])

  // Phase is computed before any useEffect that references it — see comment
  // at scheduledMs declaration above.
  const nowMs             = Date.now()
  const secondsUntilStart = Math.ceil((scheduledMs - nowMs) / 1000)
  const elapsedSec        = Math.max(0, Math.floor((nowMs - scheduledMs) / 1000))
  const remainingSec      = Math.max(0, Math.floor((callEndMs - nowMs) / 1000))
  const phase             = getPhase(secondsUntilStart, elapsedSec, isSpeakerFirst)
  const timerUrgent       = remainingSec <= 120 && phase.key !== 'waiting'

  // Mute remote audio/video during waiting phase so the partner cannot be
  // heard or clearly seen before the session officially starts.
  // The remote <video> muted attribute is set imperatively because React does
  // not synchronise the muted prop after the element is first mounted.
  useEffect(() => {
    if (remoteVideoRef.current) {
      remoteVideoRef.current.muted = (phase.key === 'waiting')
    }
  }, [phase.key])

  // Scroll chat to bottom on new messages
  useEffect(() => { chatEndRef.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages])

  // ---------------------------------------------------------------------------
  // Wall-clock timer — ticks every second, drives phase computation.
  // All phase boundaries are absolute (scheduled_time ± offset), so reconnects
  // never reset anything — both peers always see the same state.
  // ---------------------------------------------------------------------------
  useEffect(() => {
    timerRef.current = setInterval(() => {
      if (Date.now() >= callEndMs) {
        clearInterval(timerRef.current)
        _cleanLeave()
      } else {
        setTick(t => t + 1)
      }
    }, 1000)
    return () => clearInterval(timerRef.current)
  }, []) // eslint-disable-line



  // ---------------------------------------------------------------------------
  // Chat WebSocket — reconnects automatically on drop.
  // Re-fetches history on reconnect to surface messages missed while offline.
  // ---------------------------------------------------------------------------
  const fetchChatHistory = useCallback(async () => {
    try {
      const r = await api.get(`/chat/${match.match_id}/history`)
      if (r.ok) setMessages(await r.json())
    } catch (_) {}
  }, [match.match_id])

  useEffect(() => {
    chatCancelRef.current = false
    let retryTimer = null

    function connectChat() {
      if (chatCancelRef.current) return
      const tok   = getAccessToken()
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      const ws    = new WebSocket(`${proto}://${location.host}/ws/chat/${match.match_id}?token=${tok}`)

      ws.onmessage = ({ data }) => {
        const msg = JSON.parse(data)
        setMessages(prev => prev.some(m => m.id === msg.id) ? prev : [...prev, msg])
      }
      ws.onerror = () => {}
      ws.onclose = () => {
        if (chatCancelRef.current) return
        // Re-fetch history to recover any messages received while disconnected,
        // then reconnect the live WS after a short delay.
        fetchChatHistory()
        retryTimer = setTimeout(connectChat, 3000)
      }
      wsChatRef.current = ws
    }

    fetchChatHistory()
    connectChat()

    return () => {
      chatCancelRef.current = true
      clearTimeout(retryTimer)
      wsChatRef.current?.close()
    }
  }, [match.match_id, fetchChatHistory])

  function sendMessage() {
    const ws = wsChatRef.current
    if (!text.trim() || ws?.readyState !== WebSocket.OPEN) return
    ws.send(JSON.stringify({ text: text.trim() }))
    setText('')
  }

  // ---------------------------------------------------------------------------
  // Leave — stop tracks before nulling srcObject (Firefox), null srcObject
  // after (Safari). Then close WS/PC.
  // ---------------------------------------------------------------------------
  function _cleanLeave() {
    clearInterval(timerRef.current)
    chatCancelRef.current = true
    wsChatRef.current?.close()
    localStream?.getTracks().forEach(t => t.stop())
    if (localVideoRef.current)  localVideoRef.current.srcObject  = null
    if (remoteVideoRef.current) remoteVideoRef.current.srcObject = null
    hangUp(localStream)
    onLeave()
  }

  const stateLabels = {
    idle:             'Preparing…',
    connecting:       'Connecting…',
    connected:        null,              // phase prompt handles this
    reconnecting:     'Reconnecting…',
    'partner-left':   'Partner disconnected — waiting for reconnect…',
    'server-restart': 'Server restarting — refresh in ~15 s',
    ended:            'Call ended',
    error:            `Error: ${error}`,
  }

  return (
    <div className="call-page">

      {/* ── Video area ── */}
      <div className="videos">
        <video ref={remoteVideoRef} className="video-remote" autoPlay playsInline />

        {/* Local PIP — wrapped so CSS can position it bottom-right */}
        <div className="video-local-wrap">
          <video ref={localVideoRef} className="video-local" autoPlay playsInline muted />
          {camOff && (
            <div className="video-cam-off-overlay">
              <IconCamera off />
            </div>
          )}
        </div>

        {/* Pre-start overlay — covers both videos with a dark panel */}
        {phase.key === 'waiting' && (
          <div className="call-waiting-overlay">
            <p className="call-waiting-text">{phase.prompt}</p>
          </div>
        )}

        {/* State badge — hidden when connected (phase prompt shows instead) */}
        {stateLabels[callState] && (
          <div className={`call-state-badge state-${callState}`}>
            {stateLabels[callState]}
          </div>
        )}

        {/* Phase prompt */}
        {callState === 'connected' && phase.key !== 'waiting' && (
          <div className="call-prompt">{phase.prompt}</div>
        )}

        {/* Countdown timer */}
        {callState === 'connected' && phase.showTimer && (
          <div className={`call-timer${timerUrgent ? ' urgent' : ''}`}>
            {fmt(remainingSec)}
          </div>
        )}
      </div>

      {/* ── Controls ── */}
      <div className="call-controls">
        <button className={`ctrl-btn${micMuted ? ' off' : ''}`} onClick={toggleMic}
                title={micMuted ? 'Unmute' : 'Mute'}>
          <IconMic muted={micMuted} />
        </button>
        <button className={`ctrl-btn${camOff ? ' off' : ''}`} onClick={toggleCam}
                title={camOff ? 'Camera on' : 'Camera off'}>
          <IconCamera off={camOff} />
        </button>
        {callState === 'connected' && phase.showTimer && (
          <div className="ctrl-timer-sm">{fmt(remainingSec)}</div>
        )}
        <button className="ctrl-btn ctrl-end" onClick={_cleanLeave} title="Leave call">
          <IconLeave /><span>Leave</span>
        </button>
      </div>

      {/* ── Chat sidebar ── */}
      <div className="chat-sidebar">
        <div className="chat-header">
          Chat · {match.partner_display_name}
        </div>
        <div className="chat-messages">
          {messages.map((m, i) => {
            const mine = String(m.sender_id) === String(user.id)
            return (
              <div key={m.id ?? i} className={`chat-msg${mine ? ' mine' : ''}`}>
                <span className="chat-author">{mine ? 'You' : (m.display_name || match.partner_display_name)}</span>
                <span className="chat-text">{m.text}</span>
              </div>
            )
          })}
          <div ref={chatEndRef} />
        </div>
        <div className="chat-input-row">
          <input value={text} onChange={e => setText(e.target.value)}
                 placeholder="Message…"
                 onKeyDown={e => e.key === 'Enter' && !e.shiftKey && sendMessage()} />
          <button className="btn-primary btn-sm" onClick={sendMessage}>Send</button>
        </div>
      </div>

    </div>
  )
}
