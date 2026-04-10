/**
 * useWebRTC — manages the full WebRTC lifecycle for a 1:1 video call.
 *
 * Offer/answer flow
 * -----------------
 * The caller (lower user-id string) is always the offerer.
 * Two distinct server messages drive the handshake:
 *
 *   peer-present → sent to the peer who JUST joined, only if someone was
 *                  already in the room. If the new joiner is the caller,
 *                  they send an offer.
 *
 *   peer-joined  → sent to peers ALREADY in the room when someone new joins.
 *                  If the receiver is the caller, they send a fresh offer.
 *
 * The caller NEVER sends an offer from ws.onopen. This eliminates the race
 * where onopen and an incoming peer-joined arrive in the same event-loop turn,
 * causing two simultaneous offers and chaotic signaling state.
 *
 * Camera / mic muting
 * -------------------
 * Mic mute:   track.enabled=false (industry standard; mic indicator stays on).
 *             RTCRtpSender.replaceTrack → silent placeholder for the remote.
 *
 * Camera off: track.stop() to release the camera hardware and OS indicator.
 *             RTCRtpSender.replaceTrack → black placeholder for the remote.
 *             Re-enable calls getUserMedia({video:true}) for a fresh track.
 *             buildPC() handles reconnect when the video track is ended.
 *
 * Camera release on hang-up
 * -------------------------
 * stopAllTracks(stream?) accepts the stream directly as belt-and-suspenders,
 * avoiding any dependency on React state timing. CallPage passes localStream
 * explicitly from _cleanLeave before calling hangUp().
 */
import { useEffect, useRef, useState, useCallback } from 'react'
import { getAccessToken } from '../lib/api'

const RECONNECT_DELAY_MS = 3000
const NO_RECONNECT_CODES = new Set([4001, 4002, 4003, 4004])

// ---------------------------------------------------------------------------
// Module-level pure helpers (no ref access needed)
// ---------------------------------------------------------------------------

async function _fetchIceServers() {
  const servers = []
  try {
    const r = await fetch('/config')
    if (r.ok) {
      const cfg = await r.json()
      const host = cfg.turn_server_host
      if (host && host !== 'turn.example.com') {
        servers.push({ urls: `stun:${host}:3478` })
      }
    }
  } catch (_) {}
  try {
    const res = await fetch('/turn/credentials', {
      headers: { Authorization: `Bearer ${getAccessToken()}` },
    })
    if (res.ok) {
      const c = await res.json()
      c.uris.forEach(uri =>
        servers.push({ urls: uri, username: c.username, credential: c.password })
      )
    }
  } catch (_) {}
  return servers
}

function _createSilentTrack() {
  const ctx  = new AudioContext()
  const osc  = ctx.createOscillator()
  const gain = ctx.createGain()
  gain.gain.value = 0
  osc.connect(gain)
  const dest = gain.connect(ctx.createMediaStreamDestination())
  osc.start()
  const track = dest.stream.getAudioTracks()[0]
  track._audioCtx = ctx
  return track
}

function _createBlackTrack() {
  const canvas = document.createElement('canvas')
  canvas.width = 2; canvas.height = 2
  const ctx = canvas.getContext('2d')
  ctx.fillStyle = 'black'; ctx.fillRect(0, 0, 2, 2)
  const stream = canvas.captureStream(1)
  const track  = stream.getVideoTracks()[0]
  // Repaint at 1fps to prevent Safari from marking the track ended when idle
  const interval = setInterval(() => ctx.fillRect(0, 0, 2, 2), 1000)
  track._repaintInterval = interval
  track.addEventListener('ended', () => clearInterval(interval), { once: true })
  return track
}

async function _initiateOffer(pc, ws) {
  try {
    const offer = await pc.createOffer()
    await pc.setLocalDescription(offer)
    ws.send(JSON.stringify({ type: 'offer', payload: offer }))
  } catch (e) {
    console.warn('[WebRTC] createOffer failed:', e)
  }
}

async function _replaceSenderTrack(pc, kind, replacement) {
  if (!pc) return
  const sender = pc.getSenders().find(s => s.track?.kind === kind)
  if (!sender) return
  await sender.replaceTrack(replacement).catch(e => console.warn('[WebRTC] replaceTrack:', e))
}

// ---------------------------------------------------------------------------
// Hook
// ---------------------------------------------------------------------------

export function useWebRTC(roomId, myUserId, partnerUserId) {
  const [localStream,  setLocalStream]  = useState(null)
  const [remoteStream, setRemoteStream] = useState(null)
  const [callState,    setCallState]    = useState('idle')
  const [error,        setError]        = useState(null)
  const [micMuted,     setMicMuted]     = useState(false)
  const [camOff,       setCamOff]       = useState(false)

  const pcRef          = useRef(null)
  const wsRef          = useRef(null)
  const localStreamRef = useRef(null)   // set synchronously in start(), not via useEffect
  const cancelledRef   = useRef(false)
  const reconnectTimer = useRef(null)
  const silentTrackRef = useRef(null)
  const blackTrackRef  = useRef(null)
  const micMutedRef    = useRef(false)
  const camOffRef      = useRef(false)

  const isCaller = String(myUserId) < String(partnerUserId)

  // ---------------------------------------------------------------------------
  // buildPC — creates a fresh RTCPeerConnection, adds current stream tracks,
  // and wires ICE / track events. Defined inside hook so it can access refs.
  // Handles ended video tracks (camera was stopped via toggleCam).
  // ---------------------------------------------------------------------------
  function _buildPC(stream, iceServers, ws) {
    pcRef.current?.close()
    const pc = new RTCPeerConnection({ iceServers })
    pcRef.current = pc

    stream.getTracks().forEach(t => {
      if (t.readyState !== 'ended') {
        pc.addTrack(t, stream)
      } else if (t.kind === 'video' && camOffRef.current) {
        // Camera track was deliberately stopped; add a black placeholder
        // so there is a sender that _reapplyMuteState can replaceTrack on.
        if (!blackTrackRef.current || blackTrackRef.current.readyState === 'ended') {
          blackTrackRef.current = _createBlackTrack()
        }
        pc.addTrack(blackTrackRef.current, stream)
      }
      // Ended audio tracks shouldn't occur (we use enabled=false for mic)
    })

    const remote = new MediaStream()
    setRemoteStream(remote)
    pc.ontrack = e => e.streams[0].getTracks().forEach(t => remote.addTrack(t))

    pc.onicecandidate = e => {
      if (e.candidate && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: 'ice-candidate', payload: e.candidate.toJSON() }))
      }
    }

    pc.onconnectionstatechange = () => {
      const s = pc.connectionState
      if (s === 'connected')                       setCallState('connected')
      if (s === 'failed' || s === 'disconnected')  setCallState('reconnecting')
    }

    return pc
  }

  // Re-apply mute/cam-off state after every PC rebuild so new senders match
  async function _reapplyMuteState(pc, stream) {
    if (micMutedRef.current) {
      if (!silentTrackRef.current || silentTrackRef.current.readyState === 'ended') {
        silentTrackRef.current = _createSilentTrack()
      }
      await _replaceSenderTrack(pc, 'audio', silentTrackRef.current)
    }
    if (camOffRef.current) {
      if (!blackTrackRef.current || blackTrackRef.current.readyState === 'ended') {
        blackTrackRef.current = _createBlackTrack()
      }
      await _replaceSenderTrack(pc, 'video', blackTrackRef.current)
    }
  }

  // ---------------------------------------------------------------------------
  // stopAllTracks — accepts the stream directly to avoid React state timing
  // issues (CallPage passes localStream prop before calling hangUp).
  // Also cleans up silent/black placeholder tracks.
  // ---------------------------------------------------------------------------
  const stopAllTracks = useCallback((streamArg) => {
    // Stop the real camera/mic stream via the explicit arg first, then the ref.
    // Using both covers every code path (direct from prop vs. hook-internal).
    const s = streamArg ?? localStreamRef.current
    s?.getTracks().forEach(t => t.stop())
    localStreamRef.current = null

    const silent = silentTrackRef.current
    silentTrackRef.current = null
    silent?._audioCtx?.close()
    silent?.stop()

    const black = blackTrackRef.current
    blackTrackRef.current = null
    if (black) {
      clearInterval(black._repaintInterval)
      black.stop()
    }
  }, [])

  const hangUp = useCallback((streamArg) => {
    cancelledRef.current = true
    clearTimeout(reconnectTimer.current)
    wsRef.current?.close()
    pcRef.current?.close()
    stopAllTracks(streamArg)
    setCallState('ended')
  }, [stopAllTracks])

  // ---------------------------------------------------------------------------
  // Camera toggle — stops the real track to release the OS indicator.
  // Re-enable requests a fresh getUserMedia track (the stopped track is gone).
  // ---------------------------------------------------------------------------
  const toggleCam = useCallback(async () => {
    const stream = localStreamRef.current
    if (!stream) return
    if (!camOffRef.current) {
      // Turn off: replace sender with black, then stop the real track so the
      // OS camera indicator turns off. The track stays in localStream as
      // ended so buildPC can detect it on reconnect.
      if (!blackTrackRef.current || blackTrackRef.current.readyState === 'ended') {
        blackTrackRef.current = _createBlackTrack()
      }
      await _replaceSenderTrack(pcRef.current, 'video', blackTrackRef.current)
      stream.getVideoTracks().forEach(t => t.stop())   // releases OS indicator
      camOffRef.current = true
      setCamOff(true)
    } else {
      // Turn on: request a fresh camera track (old one was stopped)
      try {
        const newStream = await navigator.mediaDevices.getUserMedia({ video: true })
        const newTrack  = newStream.getVideoTracks()[0]
        // Replace the ended track in localStream so the local video updates
        stream.getVideoTracks().forEach(t => stream.removeTrack(t))
        stream.addTrack(newTrack)
        await _replaceSenderTrack(pcRef.current, 'video', newTrack)
        camOffRef.current = false
        setCamOff(false)
      } catch (e) {
        console.warn('[WebRTC] Failed to re-acquire camera:', e)
      }
    }
  }, [])

  // ---------------------------------------------------------------------------
  // Mic toggle — keep enabled=false (industry standard; mic indicator stays on)
  // ---------------------------------------------------------------------------
  const toggleMic = useCallback(async () => {
    const stream = localStreamRef.current
    if (!stream) return
    if (!micMutedRef.current) {
      if (!silentTrackRef.current || silentTrackRef.current.readyState === 'ended') {
        silentTrackRef.current = _createSilentTrack()
      }
      await _replaceSenderTrack(pcRef.current, 'audio', silentTrackRef.current)
      stream.getAudioTracks().forEach(t => { t.enabled = false })
      micMutedRef.current = true
      setMicMuted(true)
    } else {
      const real = stream.getAudioTracks()[0]
      if (real) { real.enabled = true; await _replaceSenderTrack(pcRef.current, 'audio', real) }
      micMutedRef.current = false
      setMicMuted(false)
    }
  }, [])

  // ---------------------------------------------------------------------------
  // Main effect — acquire media, fetch ICE, open signaling WS
  // ---------------------------------------------------------------------------
  useEffect(() => {
    if (!roomId || !myUserId || !partnerUserId) return
    cancelledRef.current = false
    const instanceId = Symbol()

    function isStale() {
      return cancelledRef.current || wsRef.current?._instanceId !== instanceId
    }

    async function start() {
      try {
        setCallState('connecting')

        // getUserMedia only once per mount
        if (!localStreamRef.current) {
          const stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: true })
          if (cancelledRef.current) { stream.getTracks().forEach(t => t.stop()); return }
          setLocalStream(stream)
          localStreamRef.current = stream   // set synchronously, not via useEffect
        }

        const iceServers = await _fetchIceServers()
        connectSignaling(localStreamRef.current, iceServers)
      } catch (err) {
        if (!cancelledRef.current) { setError(err.message); setCallState('error') }
      }
    }

    function connectSignaling(stream, iceServers) {
      if (cancelledRef.current) return
      const tok   = getAccessToken()
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      const ws    = new WebSocket(`${proto}://${location.host}/ws/signaling/${roomId}?token=${tok}`)
      ws._instanceId = instanceId
      wsRef.current  = ws

      _buildPC(stream, iceServers, ws)   // initial PC (replaced by peer-present/joined)

      ws.onopen = () => {
        if (isStale()) return
        setCallState('connecting')
        // Do NOT send an offer here. Offers are sent ONLY in response to
        // peer-present (we joined, partner already there) or peer-joined
        // (partner joined, we were already there as caller). This eliminates
        // the race between onopen and an incoming peer-joined arriving in the
        // same event-loop turn (which caused double offers and chaotic state).
      }

      ws.onmessage = async ({ data }) => {
        if (isStale()) return
        const msg = JSON.parse(data)

        if (msg.type === 'server-restart') {
          setCallState('server-restart'); return
        }

        // We just joined — partner was already waiting. Caller sends offer.
        if (msg.type === 'peer-present') {
          const pc = _buildPC(stream, iceServers, ws)
          await _reapplyMuteState(pc, stream)
          if (isCaller) await _initiateOffer(pc, ws)
          setCallState('connecting'); return
        }

        // Partner just joined/re-joined. If we're the caller, rebuild and offer.
        if (msg.type === 'peer-joined') {
          const pc = _buildPC(stream, iceServers, ws)
          await _reapplyMuteState(pc, stream)
          if (isCaller) await _initiateOffer(pc, ws)
          setCallState('connecting'); return
        }

        if (msg.type === 'peer-left') {
          if (String(msg.from) !== String(myUserId)) setCallState('partner-left')
          return
        }

        const pc = pcRef.current
        if (!pc) return

        if (msg.type === 'offer' && !isCaller) {
          if (pc.signalingState !== 'stable') {
            await pc.setLocalDescription({ type: 'rollback' }).catch(() => {})
          }
          await pc.setRemoteDescription(new RTCSessionDescription(msg.payload))
          const answer = await pc.createAnswer()
          await pc.setLocalDescription(answer)
          ws.send(JSON.stringify({ type: 'answer', payload: answer }))
          await _reapplyMuteState(pc, stream)
        } else if (msg.type === 'answer' && isCaller) {
          if (pc.signalingState === 'have-local-offer') {
            await pc.setRemoteDescription(new RTCSessionDescription(msg.payload))
          }
        } else if (msg.type === 'ice-candidate') {
          try { await pc.addIceCandidate(new RTCIceCandidate(msg.payload)) } catch (_) {}
        }
      }

      ws.onerror = () => { /* onclose fires next with the real code */ }

      ws.onclose = (e) => {
        if (isStale()) return
        if (e.code === 1000 || e.code === 4000) return   // intentional close
        if (NO_RECONNECT_CODES.has(e.code)) {
          setError(`Connection refused (${e.code}): ${e.reason}`)
          setCallState('error'); return
        }
        setCallState('reconnecting')
        reconnectTimer.current = setTimeout(() => {
          if (!cancelledRef.current) connectSignaling(stream, iceServers)
        }, RECONNECT_DELAY_MS)
      }
    }

    start()

    return () => {
      cancelledRef.current = true
      clearTimeout(reconnectTimer.current)
      wsRef.current?.close()
      pcRef.current?.close()
      stopAllTracks()       // no arg: uses localStreamRef (may already be null if
                            // _cleanLeave stopped it first — that's fine, no-op)
      setLocalStream(null)
      setRemoteStream(null)
      setCallState('idle')
    }
  }, [roomId, myUserId, partnerUserId]) // eslint-disable-line

  return { localStream, remoteStream, callState, error, micMuted, camOff,
           toggleMic, toggleCam, hangUp, stopAllTracks }
}
