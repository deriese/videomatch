"""
FastAPI dependency helpers.

Changes vs original:
  - get_real_ip(): rate-limit key function that reads X-Real-IP (set by Caddy)
    rather than the raw TCP peer (which is always the proxy inside Docker).
  - get_current_user_from_refresh() now validates the jti claim against the
    refresh_tokens table so stolen tokens can be revoked.
"""
import uuid
from datetime import datetime, timezone

import jwt
from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import RefreshToken, User
from app.security import decode_token


# ---------------------------------------------------------------------------
# Rate-limit key function — must read X-Real-IP behind Caddy, NOT
# request.client.host (which is the Docker-internal proxy IP and would make
# all clients share one bucket, defeating rate limiting entirely).
# ---------------------------------------------------------------------------

def get_real_ip(request: Request) -> str:
    """
    Returns the real client IP for use as a slowapi rate-limit key.

    Caddy sets X-Real-IP to the direct TCP peer (safe — Caddy never
    forwards a client-supplied header under this name). Falls back to
    request.client.host for local development without Caddy.
    """
    return (
        request.headers.get("x-real-ip")
        or (request.client.host if request.client else "unknown")
    )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _extract_user_id(token: str, expected_type: str) -> str:
    try:
        payload = decode_token(token)
    except jwt.PyJWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )
    if payload.get("type") != expected_type:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Wrong token type"
        )
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token payload"
        )
    return user_id


async def _get_user_by_id(user_id: str, db: AsyncSession) -> User:
    try:
        uid = uuid.UUID(user_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token payload"
        )

    result = await db.execute(select(User).where(User.id == uid))
    user = result.scalar_one_or_none()

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found"
        )
    if not user.is_active or user.is_banned or user.anonymised:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Account inactive or banned"
        )
    return user


# ---------------------------------------------------------------------------
# Public dependency: Bearer access token
# ---------------------------------------------------------------------------

async def get_current_user(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> User:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing access token"
        )
    token = authorization.removeprefix("Bearer ").strip()
    user_id = _extract_user_id(token, "access")
    return await _get_user_by_id(user_id, db)


# ---------------------------------------------------------------------------
# Public dependency: HttpOnly refresh-token cookie (jti validated)
# ---------------------------------------------------------------------------

async def get_current_user_from_refresh(
    refresh_token: str | None = Cookie(default=None),
    db: AsyncSession = Depends(get_db),
) -> tuple[User, str]:
    """
    Returns (user, raw_refresh_token_string).

    In addition to expiry / signature verification, checks that the token's
    jti is present in refresh_tokens and has not been revoked.  This enables:
      - Logout invalidation (mark jti revoked)
      - Rotation: old jti revoked, new jti inserted on every /auth/refresh
    """
    if not refresh_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing refresh token"
        )

    try:
        payload = decode_token(refresh_token)
    except jwt.PyJWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token"
        )

    if payload.get("type") != "refresh":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Wrong token type"
        )

    jti_str = payload.get("jti")
    if not jti_str:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token missing jti — please log in again",
        )

    try:
        jti = uuid.UUID(jti_str)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token payload"
        )

    # Check jti in DB
    row = (await db.execute(
        select(RefreshToken).where(RefreshToken.jti == jti)
    )).scalar_one_or_none()

    if row is None or row.revoked or row.expires_at < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token invalid or revoked — please log in again",
        )

    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token payload"
        )

    user = await _get_user_by_id(user_id, db)
    return user, refresh_token


# ---------------------------------------------------------------------------
# Optional user (returns None instead of raising 401)
# ---------------------------------------------------------------------------

async def get_optional_user(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """Like get_current_user but returns None instead of raising 401."""
    if not authorization or not authorization.startswith("Bearer "):
        return None
    try:
        token = authorization.removeprefix("Bearer ").strip()
        user_id = _extract_user_id(token, "access")
        return await _get_user_by_id(user_id, db)
    except HTTPException:
        return None
