"""
Chat router — persistent messaging across all matches including cancelled ones.
"""
import logging
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.connection_manager import chat_manager
from app.database import AsyncSessionLocal, get_db
from app.dependencies import get_current_user
from app.models import ChatMessage, Match, User
from app.schemas import ChatMessageOut
from app.security import decode_token
from app.config import settings
import jwt

log = logging.getLogger(__name__)
router = APIRouter(tags=["chat"])
db_factory = AsyncSessionLocal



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


async def _assert_match_member(match_id: uuid.UUID, user: User, db: AsyncSession) -> Match:
    result = await db.execute(select(Match).where(Match.id == match_id))
    match = result.scalar_one_or_none()
    if match is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found")
    if user.id not in (match.user1_id, match.user2_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a member of this match")
    return match


# ---------------------------------------------------------------------------
# REST — per-match history (includes cancelled matches)
# ---------------------------------------------------------------------------

@router.get("/chat/{match_id}/history", response_model=list[ChatMessageOut])
async def get_chat_history(
    match_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await _assert_match_member(match_id, current_user, db)
    rows = (await db.execute(
        select(ChatMessage, User.display_name)
        .join(User, ChatMessage.sender_id == User.id)
        .where(ChatMessage.match_id == match_id)
        .order_by(ChatMessage.timestamp.asc())
    )).all()
    return [
        ChatMessageOut(
            id=msg.id, match_id=msg.match_id, sender_id=msg.sender_id,
            display_name=display_name, text=msg.text, timestamp=msg.timestamp,
        )
        for msg, display_name in rows
    ]


# ---------------------------------------------------------------------------
# REST — all messages with a partner (last chat_history_days days)
# ---------------------------------------------------------------------------

@router.get("/chat/partner/{partner_id}/history", response_model=list[ChatMessageOut])
async def get_partner_chat_history(
    partner_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.chat_history_days)
    match_ids = (await db.execute(
        select(Match.id).where(
            (
                ((Match.user1_id == current_user.id) & (Match.user2_id == partner_id))
                | ((Match.user1_id == partner_id) & (Match.user2_id == current_user.id))
            ),
            Match.scheduled_time >= cutoff,
        )
    )).scalars().all()

    if not match_ids:
        return []

    rows = (await db.execute(
        select(ChatMessage, User.display_name)
        .join(User, ChatMessage.sender_id == User.id)
        .where(ChatMessage.match_id.in_(match_ids))
        .order_by(ChatMessage.timestamp.asc())
    )).all()
    return [
        ChatMessageOut(
            id=msg.id, match_id=msg.match_id, sender_id=msg.sender_id,
            display_name=display_name, text=msg.text, timestamp=msg.timestamp,
        )
        for msg, display_name in rows
    ]


# ---------------------------------------------------------------------------
# REST — unread count for current user (messages since last_seen parameter)
# ---------------------------------------------------------------------------

@router.get("/chat/unread")
async def get_unread_count(
    since: datetime = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Returns count of messages sent by others since `since` (ISO datetime)."""
    if since is None:
        return {"unread": 0}

    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.chat_history_days)
    my_match_ids = (await db.execute(
        select(Match.id).where(
            (Match.user1_id == current_user.id) | (Match.user2_id == current_user.id),
            Match.scheduled_time >= cutoff,
        )
    )).scalars().all()

    if not my_match_ids:
        return {"unread": 0}

    count = (await db.execute(
        select(func.count()).where(
            ChatMessage.match_id.in_(my_match_ids),
            ChatMessage.sender_id != current_user.id,
            ChatMessage.timestamp > since,
        )
    )).scalar_one()
    return {"unread": count}


# ---------------------------------------------------------------------------
# WebSocket
# ---------------------------------------------------------------------------

@router.websocket("/ws/chat/{match_id}")
async def chat_websocket(
    websocket: WebSocket,
    match_id: uuid.UUID,
    token: str = Query(...),
):
    user = await _authenticate_ws(token)
    if user is None:
        await websocket.accept()
        await websocket.close(code=4001, reason="Unauthorized")
        return

    async with db_factory() as db:
        result = await db.execute(select(Match).where(Match.id == match_id))
        match = result.scalar_one_or_none()

    if match is None or user.id not in (match.user1_id, match.user2_id):
        await websocket.accept()
        await websocket.close(code=4003, reason="Forbidden")
        return

    room_key = str(match_id)
    connected = await chat_manager.connect(room_key, websocket, user_id=str(user.id))
    if not connected:
        return

    try:
        while True:
            data = await websocket.receive_json()
            text = (data.get("text") or "").strip()
            if not text:
                continue
            # Enforce maximum length — also enforced at DB layer (migration 0006)
            if len(text) > settings.max_chat_message_length:
                await websocket.send_json({
                    "error": f"Message too long (max {settings.max_chat_message_length} characters)"
                })
                continue

            async with db_factory() as db:
                msg = ChatMessage(match_id=match_id, sender_id=user.id, text=text)
                db.add(msg)
                await db.flush()
                await db.refresh(msg)
                await db.commit()

            payload = {
                "id": str(msg.id),
                "match_id": str(match_id),
                "sender_id": str(user.id),
                "display_name": user.display_name,
                "text": text,
                "timestamp": msg.timestamp.isoformat(),
            }
            await websocket.send_json(payload)
            await chat_manager.broadcast(room_key, payload, exclude=websocket)

    except WebSocketDisconnect:
        pass
    finally:
        chat_manager.disconnect(room_key, websocket)



