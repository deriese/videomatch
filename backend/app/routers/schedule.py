"""
Schedule router — availability ranges + overlap-based matching.

Key rules:
  - start_time must be ≥ now + settings.min_advance_hours
  - range must be ≥ 15 minutes wide
  - no overlapping pending availabilities for the same user
  - max 1 active match per user per calendar day (UTC)
  - cancel requires a written reason; restores partner's availability if
    it is still far enough in the future; increments canceller's cancelled_count
"""
import asyncio
import uuid
from datetime import date, datetime, timedelta, timezone
from math import ceil

import sqlalchemy as sa
from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from sqlalchemy import cast, Date, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.dependencies import get_current_user
from app.models import Availability, AvailabilityStatus, Match, MatchStatus, User
from app.schemas import AvailabilityRequest, AvailabilityResponse, CancelMatchRequest, MatchInfo

router = APIRouter(prefix="/schedule", tags=["schedule"])

MAX_AHEAD_DAYS    = 7
MIN_RANGE_MINUTES = 15
CANCEL_CUTOFF_MINUTES = 60   # must cancel ≥ 60 min before scheduled_time
# chat_history_days comes from settings (single source of truth)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ceil_to_15min(dt: datetime) -> datetime:
    total_minutes = dt.hour * 60 + dt.minute + (1 if (dt.second or dt.microsecond) else 0)
    rounded = ceil(total_minutes / 15) * 15
    base = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return base + timedelta(minutes=rounded)


async def _has_match_on_day(user_id: uuid.UUID, day: date, db: AsyncSession) -> bool:
    result = await db.execute(
        select(Match).where(
            (Match.user1_id == user_id) | (Match.user2_id == user_id),
            cast(Match.scheduled_time, Date) == day,
            Match.status.in_([MatchStatus.matched, MatchStatus.joined]),
        )
    )
    return result.scalar_one_or_none() is not None


async def _has_overlapping_pending(
    user_id: uuid.UUID, start: datetime, end: datetime, db: AsyncSession
) -> bool:
    """Return True if the user already has a pending availability overlapping [start, end)."""
    result = await db.execute(
        select(Availability).where(
            Availability.user_id == user_id,
            Availability.status == AvailabilityStatus.pending,
            Availability.start_time < end,
            Availability.end_time > start,
        )
    )
    return result.scalar_one_or_none() is not None


async def _push(user_id: uuid.UUID, title: str, body: str) -> None:
    try:
        from app.scheduler import _send_push_to_user
        await _send_push_to_user(user_id, title=title, body=body)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# POST /schedule/availability
# ---------------------------------------------------------------------------

@router.post("/availability", response_model=AvailabilityResponse, status_code=status.HTTP_201_CREATED)
async def create_availability(
    body: AvailabilityRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    now = datetime.now(timezone.utc)

    # Guard: reject naive (timezone-unaware) datetimes
    if body.start_time.tzinfo is None or body.end_time.tzinfo is None:
        raise HTTPException(status_code=400, detail="start_time and end_time must be timezone-aware")

    min_start = now + timedelta(hours=settings.min_advance_hours)

    if body.start_time <= min_start:
        hours = settings.min_advance_hours
        detail = (
            "Cannot schedule availability in the past"
            if hours == 0
            else f"Availability must start at least {hours:g} hour(s) from now"
        )
        raise HTTPException(status_code=400, detail=detail)

    if body.start_time > now + timedelta(days=MAX_AHEAD_DAYS):
        raise HTTPException(status_code=400, detail=f"Cannot schedule more than {MAX_AHEAD_DAYS} days ahead")

    if (body.end_time - body.start_time) < timedelta(minutes=MIN_RANGE_MINUTES):
        raise HTTPException(status_code=400, detail="Range must be at least 15 minutes")

    # Guard: no overlapping pending availabilities for this user
    if await _has_overlapping_pending(current_user.id, body.start_time, body.end_time, db):
        raise HTTPException(
            status_code=409,
            detail="You already have a pending availability that overlaps this time range",
        )

    # Guard: per-user pending slot cap (prevents DB scan amplification)
    pending_count_result = await db.execute(
        select(sa.func.count()).select_from(Availability).where(
            Availability.user_id == current_user.id,
            Availability.status == AvailabilityStatus.pending,
        )
    )
    if pending_count_result.scalar_one() >= settings.max_pending_slots_per_user:
        raise HTTPException(
            status_code=429,
            detail=f"Maximum of {settings.max_pending_slots_per_user} pending slots reached. "
                   "Delete an existing slot before adding a new one.",
        )

    req_day = body.start_time.date()
    if await _has_match_on_day(current_user.id, req_day, db):
        raise HTTPException(
            status_code=409,
            detail="You already have a match on this day. Cancel it first to reschedule.",
        )

    availability = Availability(
        user_id=current_user.id,
        start_time=body.start_time,
        end_time=body.end_time,
    )
    db.add(availability)
    await db.flush()

    candidate_stmt = (
        select(Availability, User)
        .join(User, Availability.user_id == User.id)
        .where(
            Availability.user_id != current_user.id,
            Availability.status == AvailabilityStatus.pending,
            Availability.start_time < body.end_time,
            Availability.end_time > body.start_time,
            sa.or_(*[User.languages.any(lang) for lang in current_user.languages]),
        )
        .order_by(Availability.created_at.asc())
        .with_for_update(skip_locked=True)
    )
    rows = (await db.execute(candidate_stmt)).all()

    matched_avail = matched_user = scheduled_time = None
    for cand_avail, cand_user in rows:
        overlap_start = max(availability.start_time, cand_avail.start_time)
        overlap_end   = min(availability.end_time,   cand_avail.end_time)
        if (overlap_end - overlap_start) < timedelta(minutes=MIN_RANGE_MINUTES):
            continue
        sched = _ceil_to_15min(overlap_start)
        sched_day = sched.date()
        if await _has_match_on_day(current_user.id, sched_day, db):
            continue
        if await _has_match_on_day(cand_user.id, sched_day, db):
            continue
        matched_avail, matched_user, scheduled_time = cand_avail, cand_user, sched
        break

    if matched_avail is None:
        return AvailabilityResponse(
            id=availability.id,
            start_time=body.start_time,
            end_time=body.end_time,
            status="pending",
        )

    room_id = uuid.uuid4()
    match = Match(
        user1_id=matched_avail.user_id,
        user2_id=current_user.id,
        scheduled_time=scheduled_time,
        room_id=room_id,
    )
    db.add(match)
    availability.status  = AvailabilityStatus.matched
    matched_avail.status = AvailabilityStatus.matched
    await db.flush()

    if settings.scheduler_enabled:
        from app.scheduler import schedule_match_jobs
        schedule_match_jobs(match.id, match.scheduled_time)

    asyncio.create_task(_push(
        matched_avail.user_id,
        title="New Match! 🎉",
        body=f"You're matched with {current_user.display_name} on {scheduled_time.strftime('%d.%m. %H:%M')}",
    ))

    cancel_before = scheduled_time - timedelta(minutes=CANCEL_CUTOFF_MINUTES)
    return AvailabilityResponse(
        id=availability.id,
        start_time=body.start_time,
        end_time=body.end_time,
        status="matched",
        match=MatchInfo(
            match_id=match.id,
            partner_id=matched_avail.user_id,
            partner_display_name=matched_user.display_name,
            scheduled_time=scheduled_time,
            room_id=room_id,
            status=MatchStatus.matched.value,
            cancel_before=cancel_before,
        ),
    )


# ---------------------------------------------------------------------------
# GET /schedule/matches  (includes cancelled, last CHAT_HISTORY_DAYS days)
# ---------------------------------------------------------------------------

@router.get("/matches", response_model=list[MatchInfo])
async def get_matches(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from sqlalchemy.orm import aliased
    U1, U2 = aliased(User), aliased(User)

    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.chat_history_days)

    stmt = (
        select(
            Match.id,
            Match.scheduled_time,
            Match.room_id,
            Match.status,
            Match.user1_id,
            Match.user2_id,
            Match.cancel_reason,
            Match.cancelled_by,
            U1.display_name.label("user1_name"),
            U2.display_name.label("user2_name"),
        )
        .join(U1, Match.user1_id == U1.id)
        .join(U2, Match.user2_id == U2.id)
        .where(
            (Match.user1_id == current_user.id) | (Match.user2_id == current_user.id),
            Match.scheduled_time >= cutoff,
        )
        .order_by(Match.scheduled_time.desc())
    )
    rows = (await db.execute(stmt)).all()

    result = []
    for row in rows:
        is_user1     = row.user1_id == current_user.id
        partner_id   = row.user2_id   if is_user1 else row.user1_id
        partner_name = row.user2_name if is_user1 else row.user1_name
        st           = row.status.value if hasattr(row.status, "value") else row.status
        cancel_before = row.scheduled_time - timedelta(minutes=CANCEL_CUTOFF_MINUTES)
        result.append(MatchInfo(
            match_id=row.id,
            partner_id=partner_id,
            partner_display_name=partner_name,
            scheduled_time=row.scheduled_time,
            room_id=row.room_id,
            status=st,
            cancel_before=cancel_before,
            cancel_reason=row.cancel_reason,
            cancelled_by_me=(row.cancelled_by == current_user.id),
        ))
    return result


# ---------------------------------------------------------------------------
# GET /schedule/availability/aggregate  — anonymous heatmap of others' slots
# ---------------------------------------------------------------------------

@router.get("/availability/aggregate")
async def aggregate_availability(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, int]:
    """
    Returns a map of ISO-timestamp → count of OTHER users' pending availability
    windows that cover that 15-minute slot.

    Used by the calendar to show (anonymously) where instant matches are likely.
    Only looks at the next MAX_AHEAD_DAYS days to match what's bookable.
    """
    from collections import defaultdict

    now     = datetime.now(timezone.utc)
    horizon = now + timedelta(days=MAX_AHEAD_DAYS)

    rows = (await db.execute(
        select(Availability.start_time, Availability.end_time).where(
            Availability.user_id != current_user.id,
            Availability.status == AvailabilityStatus.pending,
            Availability.end_time > now,
            Availability.start_time < horizon,
        )
    )).all()

    counts: dict[str, int] = defaultdict(int)
    for start, end in rows:
        # Snap to next 15-min boundary within the visible window
        slot = _ceil_to_15min(max(start, now))
        while slot < end and slot < horizon:
            counts[slot.isoformat()] += 1
            slot += timedelta(minutes=MIN_RANGE_MINUTES)

    return dict(counts)

@router.get("/pending", response_model=list[AvailabilityResponse])
async def get_pending_availabilities(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Availability).where(
            Availability.user_id == current_user.id,
            Availability.status == AvailabilityStatus.pending,
        ).order_by(Availability.start_time.asc())
    )
    rows = result.scalars().all()
    return [
        AvailabilityResponse(
            id=row.id, start_time=row.start_time, end_time=row.end_time, status=row.status.value,
        )
        for row in rows
    ]


# ---------------------------------------------------------------------------
# DELETE /schedule/availability/{id}
# ---------------------------------------------------------------------------

@router.delete("/availability/{availability_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_availability(
    availability_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Availability).where(Availability.id == availability_id))
    avail = result.scalar_one_or_none()
    if avail is None:
        raise HTTPException(status_code=404, detail="Availability not found")
    if avail.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not your availability")
    if avail.status != AvailabilityStatus.pending:
        raise HTTPException(status_code=409, detail="Cannot cancel an availability that has already been matched")
    await db.delete(avail)


# ---------------------------------------------------------------------------
# DELETE /schedule/match/{match_id}  — requires a cancellation reason
# ---------------------------------------------------------------------------

@router.delete("/match/{match_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_match(
    match_id: uuid.UUID,
    body: CancelMatchRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Match).where(Match.id == match_id))
    match = result.scalar_one_or_none()

    if match is None:
        raise HTTPException(status_code=404, detail="Match not found")
    if current_user.id not in (match.user1_id, match.user2_id):
        raise HTTPException(status_code=403, detail="Not your match")
    if match.status not in (MatchStatus.matched,):
        raise HTTPException(status_code=409, detail="Only pending (matched) matches can be cancelled")

    now = datetime.now(timezone.utc)
    if match.scheduled_time - now < timedelta(minutes=CANCEL_CUTOFF_MINUTES):
        raise HTTPException(
            status_code=409,
            detail=f"Match can only be cancelled more than {CANCEL_CUTOFF_MINUTES} minutes before the scheduled time",
        )

    partner_id = match.user2_id if current_user.id == match.user1_id else match.user1_id

    # Mark match cancelled with reason
    match.status       = MatchStatus.cancelled
    match.cancel_reason = body.reason
    match.cancelled_by  = current_user.id

    # Increment canceller's counter
    canceller = (await db.execute(select(User).where(User.id == current_user.id))).scalar_one()
    canceller.cancelled_count += 1

    # Restore partner's availability if the slot is still far enough in the future.
    # Find the partner's availability that was matched for this match.
    # We do NOT restore canceller's availability (they chose to cancel).
    partner_avail = (await db.execute(
        select(Availability).where(
            Availability.user_id == partner_id,
            Availability.status == AvailabilityStatus.matched,
            cast(Availability.start_time, Date) == cast(match.scheduled_time, Date),
        )
    )).scalar_one_or_none()

    if partner_avail is not None:
        min_start = now + timedelta(hours=settings.min_advance_hours)
        # Restore partner's slot to pending if it still has enough future time
        # (end_time must still be after the minimum booking horizon)
        if partner_avail.end_time > min_start:
            partner_avail.status = AvailabilityStatus.pending
        else:
            # Slot fully expired — delete to prevent matching in the past
            await db.delete(partner_avail)

    # Delete canceller's availability for that day (they initiated the cancel)
    await db.execute(
        delete(Availability).where(
            Availability.user_id == current_user.id,
            cast(Availability.start_time, Date) == cast(match.scheduled_time, Date),
        )
    )

    asyncio.create_task(_push(
        partner_id,
        title="Match cancelled",
        body=f"{current_user.display_name} cancelled your call: {body.reason[:80]}",
    ))


# ---------------------------------------------------------------------------
# GET /schedule/match/{match_id}/ical  — download iCal event
# ---------------------------------------------------------------------------

@router.get("/match/{match_id}/ical")
async def download_ical(
    match_id: uuid.UUID,
    request: Request,
    token: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    """
    iCal download — auth via ?token= query param (browser <a href>) OR
    Authorization: Bearer header (API clients).
    """
    from app.security import decode_token
    import jwt as _jwt

    # 1. Try Authorization header first
    raw_token: str | None = None
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        raw_token = auth_header.split(" ", 1)[1].strip()
    # 2. Fall back to ?token= query param (used by direct browser links)
    if not raw_token and token:
        raw_token = token

    current_user: User | None = None
    if raw_token:
        try:
            payload = decode_token(raw_token)
            if payload.get("type") == "access":
                uid = uuid.UUID(payload.get("sub", ""))
                res = await db.execute(select(User).where(User.id == uid))
                u = res.scalar_one_or_none()
                if u and u.is_active and not u.is_banned:
                    current_user = u
        except Exception:
            pass

    if current_user is None:
        raise HTTPException(status_code=401, detail="Missing access token")

    from fastapi.responses import Response as FR
    result = await db.execute(select(Match).where(Match.id == match_id))
    match = result.scalar_one_or_none()
    if match is None:
        raise HTTPException(status_code=404, detail="Match not found")
    if current_user.id not in (match.user1_id, match.user2_id):
        raise HTTPException(status_code=403, detail="Not your match")

    from sqlalchemy.orm import aliased
    U1, U2 = aliased(User), aliased(User)
    row = (await db.execute(
        select(U1.display_name, U2.display_name)
        .select_from(U1)
        .join(U2, U2.id == match.user2_id)
        .where(U1.id == match.user1_id)
    )).one_or_none()
    partner_name = ""
    if row:
        is_user1 = match.user1_id == current_user.id
        partner_name = row[1] if is_user1 else row[0]

    st = match.scheduled_time
    et = st + timedelta(minutes=15)

    def _fmt(dt: datetime) -> str:
        return dt.strftime("%Y%m%dT%H%M%SZ")

    uid_str = f"{match_id}@videomatch"
    summary = f"VideoMatch call with {partner_name}"
    ical = "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//VideoMatch//VideoMatch//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{uid_str}",
        f"DTSTART:{_fmt(st)}",
        f"DTEND:{_fmt(et)}",
        f"SUMMARY:{summary}",
        f"DESCRIPTION:Join your VideoMatch call at scheduled time.",
        "BEGIN:VALARM",
        "TRIGGER:-PT15M",
        "ACTION:DISPLAY",
        "DESCRIPTION:VideoMatch call starting soon",
        "END:VALARM",
        "END:VEVENT",
        "END:VCALENDAR",
    ]) + "\r\n"

    return FR(
        content=ical.encode(),
        media_type="text/calendar",
        headers={"Content-Disposition": f'attachment; filename="match-{match_id}.ics"'},
    )
