import hmac
import time
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.connection_manager import chat_manager, signaling_manager
from app.database import get_db
from app.models import Match, MatchStatus, User

log = logging.getLogger(__name__)
router = APIRouter(prefix="/admin", tags=["admin"])

# NOTE: _START_TIME is process-local. In a multi-worker deployment each worker
# reports its own start time (the age of the most recently spawned worker).
# At the target scale of a single-process deployment this is acceptable.
# See CHANGES.md for the documented limitation and mitigation path.
_START_TIME = time.monotonic()


def _require_admin(x_admin_token: str | None) -> None:
    if not settings.admin_token:
        raise HTTPException(status_code=503, detail="Admin endpoint not configured (ADMIN_TOKEN not set)")
    # Timing-safe comparison prevents byte-by-byte brute-force of the admin token
    if not hmac.compare_digest(x_admin_token or "", settings.admin_token):
        raise HTTPException(status_code=403, detail="Invalid admin token")


@router.get("/stats")
async def admin_stats(
    x_admin_token: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
):
    """Live operational stats. Secured by token check + Caddy basicauth."""
    _require_admin(x_admin_token)

    now         = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start  = today_start - timedelta(days=7)

    # ── User count ──────────────────────────────────────────────────────────
    total_users = (await db.execute(
        select(func.count()).select_from(User).where(User.is_active == True)
    )).scalar_one()

    # ── Match counts by status ───────────────────────────────────────────────
    match_counts: dict[str, int] = {}
    for status in MatchStatus:
        n = (await db.execute(
            select(func.count()).select_from(Match).where(Match.status == status)
        )).scalar_one()
        match_counts[status.value] = n

    # ── Matches today / this week ────────────────────────────────────────────
    matches_today = (await db.execute(
        select(func.count()).select_from(Match).where(Match.created_at >= today_start)
    )).scalar_one()

    matches_week = (await db.execute(
        select(func.count()).select_from(Match).where(Match.created_at >= week_start)
    )).scalar_one()

    # ── Cancellation rate (last 7 days) ─────────────────────────────────────
    terminal_week = (await db.execute(
        select(func.count()).select_from(Match).where(
            Match.created_at >= week_start,
            Match.status.in_([MatchStatus.completed, MatchStatus.no_show, MatchStatus.cancelled]),
        )
    )).scalar_one()

    cancelled_week = match_counts.get("cancelled", 0)
    cancel_rate = round(cancelled_week / terminal_week * 100, 1) if terminal_week else 0.0

    # ── Live WebSocket connections ───────────────────────────────────────────
    signaling_rooms = dict(signaling_manager._rooms)
    chat_rooms      = dict(chat_manager._rooms)

    active_calls = sum(1 for conns in signaling_rooms.values() if len(conns) == 2)
    waiting_peer = sum(1 for conns in signaling_rooms.values() if len(conns) == 1)

    uptime_secs = int(time.monotonic() - _START_TIME)
    uptime_str  = f"{uptime_secs // 86400}d {(uptime_secs % 86400) // 3600}h {(uptime_secs % 3600) // 60}m"

    return {
        "server": {
            "timestamp": now.isoformat(),
            "uptime":    uptime_str,
            "env":       settings.app_env,
        },
        "websockets": {
            "signaling_rooms_total":    len(signaling_rooms),
            "active_calls_both_peers":  active_calls,
            "waiting_for_partner":      waiting_peer,
            "chat_rooms_open":          len(chat_rooms),
            "chat_connections_total":   sum(len(v) for v in chat_rooms.values()),
        },
        "users": {
            "total_active": total_users,
        },
        "matches": {
            "by_status":             match_counts,
            "created_today":         matches_today,
            "created_last_7d":       matches_week,
            "cancel_rate_last_7d_pct": cancel_rate,
        },
    }


@router.get("/health")
async def admin_health(
    x_admin_token: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
):
    """Quick liveness probe — same auth, minimal DB query."""
    _require_admin(x_admin_token)
    await db.execute(select(1))
    return {"status": "ok", "timestamp": datetime.now(timezone.utc).isoformat()}
