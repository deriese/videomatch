"""
WebRTC Signaling WebSocket — /ws/signaling/{room_id}

Changes in this version:
  - On disconnect, broadcast {"type": "peer-left", "from": user_id} to remaining peer.
    The remaining peer can display a "partner left" message and wait for reconnect.
  - The room is NOT destroyed when one peer leaves — they can reconnect within the
    time window and the caller re-sends an offer.
  - Room is still capped at 2 connections simultaneously.
"""
import logging
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.connection_manager import signaling_manager
from app.database import AsyncSessionLocal
from app.models import Match, MatchStatus, User
from app.security import decode_token
from sqlalchemy import select

log = logging.getLogger(__name__)
router = APIRouter(tags=["signaling"])

db_factory = AsyncSessionLocal

EARLY_JOIN_WINDOW_MINUTES = 5    # room opens 5 min before scheduled time
LATE_JOIN_CUTOFF_MINUTES  = 60


async def _authenticate_ws(token: str) -> User | None:
    try:
        payload = decode_token(token)
    except jwt.PyJWTError:
        return None
    if payload.get("type") != "access":
        return None
    try:
        uid = uuid.UUID(payload.get("sub", ""))
    except ValueError:
        return None
    async with db_factory() as db:
        result = await db.execute(select(User).where(User.id == uid))
        user = result.scalar_one_or_none()
    return user if (user and user.is_active and not user.is_banned) else None


async def _get_match_by_room(room_id: uuid.UUID) -> Match | None:
    async with db_factory() as db:
        result = await db.execute(select(Match).where(Match.room_id == room_id))
        return result.scalar_one_or_none()


async def _set_match_joined(match_id: uuid.UUID) -> None:
    async with db_factory() as db:
        result = await db.execute(select(Match).where(Match.id == match_id))
        match = result.scalar_one_or_none()
        if match and match.status == MatchStatus.matched:
            match.status = MatchStatus.joined
            await db.commit()


@router.websocket("/ws/signaling/{room_id}")
async def signaling_websocket(
    websocket: WebSocket,
    room_id: uuid.UUID,
    token: str = Query(...),
):
    user = await _authenticate_ws(token)
    if user is None:
        await websocket.accept()
        await websocket.close(code=4001, reason="Unauthorized")
        return

    match = await _get_match_by_room(room_id)
    if match is None or user.id not in (match.user1_id, match.user2_id):
        await websocket.accept()
        await websocket.close(code=4003, reason="Forbidden")
        return

    now = datetime.now(timezone.utc)
    window_open  = match.scheduled_time - timedelta(minutes=EARLY_JOIN_WINDOW_MINUTES)
    window_close = match.scheduled_time + timedelta(minutes=LATE_JOIN_CUTOFF_MINUTES)
    if now < window_open:
        minutes_left = int((window_open - now).total_seconds() / 60) + 1
        await websocket.accept()
        await websocket.close(code=4002, reason=f"Too early — room opens in ~{minutes_left} min")
        return
    if now > window_close:
        await websocket.accept()
        await websocket.close(code=4002, reason="Match has expired")
        return
    if match.status == MatchStatus.cancelled:
        await websocket.accept()
        await websocket.close(code=4003, reason="Match was cancelled")
        return

    room_key = str(room_id)
    connected = await signaling_manager.connect(room_key, websocket, user_id=str(user.id))
    if not connected:
        return

    await _set_match_joined(match.id)
    room_size = signaling_manager.room_size(room_key)
    log.info("Signaling WS joined: user=%s room=%s peers=%d", user.id, room_id, room_size)

    # Tell every OTHER peer in the room that a new peer joined.
    # They rebuild their RTCPeerConnection and wait for the offer.
    await signaling_manager.broadcast(room_key, {
        "type": "peer-joined",
        "from": str(user.id),
    }, exclude=websocket)

    # If someone was ALREADY in the room when we joined, tell us directly.
    # This is the ONLY trigger for the caller to send an offer — ensuring
    # it comes from exactly one code path, eliminating the onopen race.
    if room_size == 2:
        await websocket.send_json({"type": "peer-present"})

    try:
        while True:
            data = await websocket.receive_json()
            data["from"] = str(user.id)
            await signaling_manager.broadcast(room_key, data, exclude=websocket)
            log.debug("Signaling relay: type=%s from=%s room=%s",
                      data.get("type", "?"), user.id, room_id)
    except WebSocketDisconnect:
        log.info("Signaling WS disconnected: user=%s room=%s", user.id, room_id)
    finally:
        signaling_manager.disconnect(room_key, websocket)
        # Only broadcast peer-left if this user has NO other active connection in
        # the room.  If they reconnected (e.g. React StrictMode double-mount or a
        # normal network blip), their new WebSocket is already in the room and we
        # must NOT send peer-left — doing so would cause their own new WS to
        # receive a spurious peer-left and display "Partner disconnected".
        if not signaling_manager.has_user(room_key, str(user.id)):
            await signaling_manager.broadcast(room_key, {
                "type": "peer-left",
                "from": str(user.id),
            }, exclude=None)  # exclude=None → broadcast to all remaining
