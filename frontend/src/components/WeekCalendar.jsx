/**
 * WeekCalendar — Outlook-style availability picker with staged commit.
 *
 * Changes (review 2026):
 *  - match blocks are now exactly 1 slot (15 min) tall to accurately represent
 *    the call duration. Previous code forced SLOT_PX * 2 (30 min) minimum.
 *  - aggregate prop: a map of ISO timestamp → count of other users' pending
 *    availability that covers that 15-min slot. Rendered as a subtle green
 *    heat overlay so users can see where an instant match is likely.
 *  - All ✕ text buttons replaced with inline SVG <IconClose />.
 */
import { useRef, useState } from 'react'

function IconClose() {
  return (
    <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" aria-hidden="true">
      <line x1="18" y1="6" x2="6" y2="18"/>
      <line x1="6" y1="6" x2="18" y2="18"/>
    </svg>
  )
}

const DAY_START   = 7
const DAY_END     = 23
const SLOT_MIN    = 15
const SLOTS_PER_H = 60 / SLOT_MIN
const TOTAL_SLOTS = (DAY_END - DAY_START) * SLOTS_PER_H
const SLOT_PX     = 13      // compact height per 15-min slot
const COL_H       = TOTAL_SLOTS * SLOT_PX
const HOUR_PX     = SLOTS_PER_H * SLOT_PX

const DAY_NAMES   = ['Sun','Mon','Tue','Wed','Thu','Fri','Sat']
const MONTH_NAMES = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']

function today7() {
  const base = new Date(); base.setHours(0,0,0,0)
  return Array.from({ length: 7 }, (_, i) => {
    const d = new Date(base); d.setDate(base.getDate() + i); return d
  })
}

function yToSlot(y)    { return Math.max(0, Math.min(TOTAL_SLOTS - 1, Math.floor(y / SLOT_PX))) }
function slotToY(s)    { return s * SLOT_PX }
function slotToMins(s) { return DAY_START * 60 + s * SLOT_MIN }
function slotToTime(dayDate, slot) {
  const m = slotToMins(slot), d = new Date(dayDate)
  d.setHours(Math.floor(m / 60), m % 60, 0, 0); return d
}
function timeToSlot(dt) {
  return Math.round((dt.getHours() * 60 + dt.getMinutes() - DAY_START * 60) / SLOT_MIN)
}
function fmtSlot(slot) {
  const m = slotToMins(slot)
  return `${String(Math.floor(m/60)).padStart(2,'0')}:${String(m%60).padStart(2,'0')}`
}
function fmtDate(d) {
  return `${DAY_NAMES[d.getDay()]} ${d.getDate()} ${MONTH_NAMES[d.getMonth()]}`
}

export default function WeekCalendar({ availabilities = [], matches = [], onAdd, onDelete, minAdvanceHours = 1, aggregate = {} }) {
  const days    = today7()
  const dragRef = useRef(null)
  const colRefs = useRef([])
  const [preview, setPreview] = useState(null)     // { dayIdx, loSlot, hiSlot }
  const [drafts,  setDrafts]  = useState([])        // [{ dayIdx, loSlot, hiSlot, id }]
  const [toast,   setToast]   = useState(null)

  function showToast(msg) { setToast(msg); setTimeout(() => setToast(null), 2500) }

  const now = new Date()
  // Absolute cutoff: the earliest moment a slot may start.
  // Used for both the grey zone and the pointer-down / drag-up guards.
  const cutoffDt = new Date(now.getTime() + minAdvanceHours * 3600 * 1000)

  // Per-column helper: how many px of the top of this day's timeline should
  // be greyed out?  The column represents [DAY_START, DAY_END) on `day`.
  function pastPxForDay(day) {
    const colStart = new Date(day)
    colStart.setHours(DAY_START, 0, 0, 0)
    const colEnd = new Date(day)
    colEnd.setHours(DAY_END, 0, 0, 0)

    if (cutoffDt <= colStart) return 0          // cutoff is before this column
    if (cutoffDt >= colEnd)   return COL_H      // entire column is blocked
    // Cutoff falls inside this column
    const minsIntoCol = (cutoffDt - colStart) / 60000
    return Math.ceil(minsIntoCol / SLOT_MIN) * SLOT_PX
  }



  // Build aggregate heat blocks for a given day column.
  // Returns [{s0, s1, count}] for slots that have any other-user availability.
  function getHeatBlocks(dayIdx) {
    if (!aggregate || Object.keys(aggregate).length === 0) return []
    const day = days[dayIdx]
    const blocks = []
    let runStart = null, runCount = 0

    // Walk every 15-min slot in the visible range for this day
    for (let s = 0; s < TOTAL_SLOTS; s++) {
      const slotDt  = slotToTime(day, s)
      const isoKey  = slotDt.toISOString()
      // The backend keys are UTC ISO; local-time keys may differ — try both
      const utcKey  = new Date(slotDt).toISOString()
      const count   = aggregate[isoKey] ?? aggregate[utcKey] ?? 0

      if (count > 0) {
        if (runStart === null) { runStart = s; runCount = count }
        else runCount = Math.max(runCount, count)
      } else if (runStart !== null) {
        blocks.push({ s0: runStart, s1: s, count: runCount })
        runStart = null; runCount = 0
      }
    }
    if (runStart !== null) blocks.push({ s0: runStart, s1: TOTAL_SLOTS, count: runCount })
    return blocks
  }

  const matchedDays = new Set(
    matches
      .filter(m => ['matched','joined'].includes(m.status))
      .map(m => { const d = new Date(m.scheduled_time); d.setHours(0,0,0,0); return d.toDateString() })
  )

  function getSavedBlocks(dayIdx) {
    const day = days[dayIdx]
    return availabilities.map(a => {
      const start = new Date(a.start_time), end = new Date(a.end_time)
      const sd = new Date(start); sd.setHours(0,0,0,0)
      if (sd.toDateString() !== day.toDateString()) return null
      const s0 = Math.max(0, timeToSlot(start)), s1 = Math.min(TOTAL_SLOTS, timeToSlot(end))
      return s1 > s0 ? { id: a.id, status: a.status, s0, s1 } : null
    }).filter(Boolean)
  }


  function getMatchBlocks(dayIdx) {
    const day = days[dayIdx]
    return matches
      .filter(m => ['matched','joined'].includes(m.status))
      .map(m => {
        const st = new Date(m.scheduled_time)
        const sd = new Date(st); sd.setHours(0,0,0,0)
        if (sd.toDateString() !== day.toDateString()) return null
        const s0 = Math.max(0, timeToSlot(st))
        const s1 = Math.min(TOTAL_SLOTS, s0 + 1)  // 15-min block
        return { matchId: m.match_id, s0, s1, partnerName: m.partner_display_name }
      }).filter(Boolean)
  }

  function getDraftBlocks(dayIdx) {
    return drafts.filter(d => d.dayIdx === dayIdx)
  }

  function overlapsExisting(dayIdx, lo, hi) {
    // Check saved blocks
    for (const b of getSavedBlocks(dayIdx)) {
      if (lo < b.s1 && hi > b.s0) return true
    }
    // Check other drafts on same day
    for (const d of getDraftBlocks(dayIdx)) {
      if (lo < d.hiSlot && hi > d.loSlot) return true
    }
    return false
  }

  function getColY(e, dayIdx) {
    const col = colRefs.current[dayIdx]
    if (!col) return 0
    return (e.touches ? e.touches[0].clientY : e.clientY) - col.getBoundingClientRect().top
  }

  function handlePointerDown(e, dayIdx) {
    if (matchedDays.has(days[dayIdx].toDateString())) return
    if (e.button !== undefined && e.button !== 0) return
    const slot = yToSlot(getColY(e, dayIdx))
    // Block clicks inside the greyed zone on any day (not just today)
    const slotDt = slotToTime(days[dayIdx], slot)
    if (slotDt < cutoffDt) {
      showToast(minAdvanceHours > 0
        ? `Must be at least ${minAdvanceHours}h in advance`
        : 'This time has already passed')
      return
    }
    e.preventDefault()
    dragRef.current = { dayIdx, startSlot: slot }
    e.currentTarget.setPointerCapture(e.pointerId)
    setPreview({ dayIdx, loSlot: slot, hiSlot: slot + 1 })
  }

  function handlePointerMove(e, dayIdx) {
    if (!dragRef.current || dragRef.current.dayIdx !== dayIdx) return
    const slot = yToSlot(getColY(e, dayIdx))
    setPreview({ dayIdx, loSlot: Math.min(dragRef.current.startSlot, slot), hiSlot: Math.max(dragRef.current.startSlot, slot) + 1 })
  }

  function handlePointerUp(e, dayIdx) {
    if (!dragRef.current || dragRef.current.dayIdx !== dayIdx) return
    const endSlot = yToSlot(getColY(e, dayIdx))
    const lo = Math.min(dragRef.current.startSlot, endSlot)
    const hi = Math.max(dragRef.current.startSlot, endSlot) + 1
    dragRef.current = null
    setPreview(null)

    const startDt = slotToTime(days[dayIdx], lo)
    const endDt   = slotToTime(days[dayIdx], hi)
    if (startDt < cutoffDt) {
      showToast(minAdvanceHours > 0
        ? `Must be at least ${minAdvanceHours}h in advance`
        : "Can't schedule in the past")
      return
    }
    if (endDt - startDt < 15 * 60 * 1000)  { showToast('Select at least 15 minutes');          return }
    if (overlapsExisting(dayIdx, lo, hi))   { showToast('This overlaps an existing slot');      return }

    setDrafts(prev => [...prev, { dayIdx, loSlot: lo, hiSlot: hi, id: Date.now() + Math.random() }])
  }

  function handlePointerCancel(e, dayIdx) {
    if (dragRef.current?.dayIdx === dayIdx) { dragRef.current = null; setPreview(null) }
  }

  function removeDraft(id) { setDrafts(prev => prev.filter(d => d.id !== id)) }

  async function commitDrafts() {
    const toSave = [...drafts]
    setDrafts([])
    for (const d of toSave) {
      const startDt = slotToTime(days[d.dayIdx], d.loSlot)
      const endDt   = slotToTime(days[d.dayIdx], d.hiSlot)
      await onAdd(startDt.toISOString(), endDt.toISOString())
    }
  }

  const hours = Array.from({ length: DAY_END - DAY_START }, (_, i) => DAY_START + i)

  return (
    <div style={{ position: 'relative' }}>
      {toast && <div className="wcal-toast">{toast}</div>}

      <div className="wcal">
        <div className="wcal-time-col">
          <div className="wcal-header-cell" />
          {hours.map(h => (
            <div key={h} className="wcal-hour-label" style={{ height: HOUR_PX }}>
              {String(h).padStart(2,'0')}
            </div>
          ))}
        </div>

        {days.map((day, dayIdx) => {
          const dayStr    = day.toDateString()
          const isLocked  = matchedDays.has(dayStr)
          const isToday   = dayStr === now.toDateString()
          const saved     = getSavedBlocks(dayIdx)
          const draftBlks = getDraftBlocks(dayIdx)
          const matchBlocks = getMatchBlocks(dayIdx)
          const heatBlks  = getHeatBlocks(dayIdx)
          const prev      = preview?.dayIdx === dayIdx ? preview : null
          const pastPx    = pastPxForDay(day)

          return (
            <div key={dayIdx} className={`wcal-day-col${isLocked ? ' locked' : ''}`}>
              <div className={`wcal-header-cell${isToday ? ' today' : ''}`}>
                <span className="wcal-day-name">{DAY_NAMES[day.getDay()]}</span>
                <span className="wcal-day-num">{day.getDate()} {MONTH_NAMES[day.getMonth()]}</span>
              </div>
              <div
                className="wcal-timeline"
                style={{ height: COL_H }}
                ref={el => colRefs.current[dayIdx] = el}
                onPointerDown={e => handlePointerDown(e, dayIdx)}
                onPointerMove={e => handlePointerMove(e, dayIdx)}
                onPointerUp={e => handlePointerUp(e, dayIdx)}
                onPointerCancel={e => handlePointerCancel(e, dayIdx)}
              >
                {hours.map((_, i) => <div key={i} className="wcal-hour-line" style={{ top: i * HOUR_PX }} />)}

                {pastPx > 0 && <div className="wcal-past-zone" style={{ height: pastPx }} />}

                {/* Aggregate heat overlay — shows where others are available */}
                {heatBlks.map((b, i) => {
                  const opacity = Math.min(0.08 + b.count * 0.07, 0.45)
                  return (
                    <div key={i} className="wcal-heat"
                      style={{
                        top: slotToY(b.s0),
                        height: slotToY(b.s1) - slotToY(b.s0),
                        opacity,
                      }}
                    />
                  )
                })}

                {saved.map(b => (
                  <div key={b.id} className={`wcal-block wcal-block-${b.status}`}
                    style={{ top: slotToY(b.s0), height: Math.max(slotToY(b.s1) - slotToY(b.s0), SLOT_PX) }}>
                    <span className="wcal-block-time">{fmtSlot(b.s0)}–{fmtSlot(b.s1)}</span>
                    {b.status === 'pending' && (
                      <button className="wcal-block-del"
                        onPointerDown={e => e.stopPropagation()}
                        onClick={e => { e.stopPropagation(); onDelete(b.id) }}
                        aria-label="Remove slot"><IconClose /></button>
                    )}
                  </div>
                ))}

                {matchBlocks.map(b => (
                  <div key={b.matchId} className="wcal-block wcal-block-match"
                    style={{ top: slotToY(b.s0), height: Math.max(slotToY(b.s1) - slotToY(b.s0), SLOT_PX) }}>
                    <span className="wcal-block-time">{b.partnerName}</span>
                  </div>
                ))}

                {draftBlks.map(d => (
                  <div key={d.id} className="wcal-block wcal-block-draft"
                    style={{ top: slotToY(d.loSlot), height: Math.max(slotToY(d.hiSlot) - slotToY(d.loSlot), SLOT_PX) }}>
                    <span className="wcal-block-time">{fmtSlot(d.loSlot)}–{fmtSlot(d.hiSlot)}</span>
                  </div>
                ))}

                {prev && (
                  <div className="wcal-block wcal-block-preview"
                    style={{ top: slotToY(prev.loSlot), height: Math.max(slotToY(prev.hiSlot) - slotToY(prev.loSlot), SLOT_PX) }}>
                    <span className="wcal-block-time">{fmtSlot(prev.loSlot)}–{fmtSlot(prev.hiSlot)}</span>
                  </div>
                )}

                {isLocked && (
                  <div className="wcal-locked-overlay">
                    <span>Match scheduled<br/>↑ See above</span>
                  </div>
                )}
              </div>
            </div>
          )
        })}
      </div>

      {/* Draft commit bar */}
      {drafts.length > 0 && (
        <div className="wcal-draft-bar">
          <strong>{drafts.length} unsaved slot{drafts.length > 1 ? 's' : ''}:</strong>
          <div className="wcal-draft-slots">
            {drafts.map(d => (
              <span key={d.id} className="wcal-draft-chip">
                {fmtDate(days[d.dayIdx])} {fmtSlot(d.loSlot)}–{fmtSlot(d.hiSlot)}
                <button onClick={() => removeDraft(d.id)} aria-label="Remove draft"><IconClose /></button>
              </span>
            ))}
          </div>
          <div className="wcal-draft-actions">
            <button className="btn-ghost btn-sm" onClick={() => setDrafts([])}>Discard</button>
            <button className="btn-primary btn-sm" onClick={commitDrafts}>
              Save {drafts.length} slot{drafts.length > 1 ? 's' : ''}
            </button>
          </div>
        </div>
      )}

      <p className="wcal-legend">
        <span className="wcal-legend-item"><span className="wcal-legend-dot pending" /> Searching</span>
        <span className="wcal-legend-item"><span className="wcal-legend-dot matched" /> Matched</span>
        <span className="wcal-legend-item"><span className="wcal-legend-dot draft"   /> Unsaved draft</span>
        <span className="wcal-legend-item"><span className="wcal-legend-dot past"    /> Not bookable</span>
        <span className="wcal-legend-item"><span className="wcal-legend-dot heat"    /> Others available</span>
      </p>
    </div>
  )
}
