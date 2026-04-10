"""
Authentication router.

Changes vs original:
  - /auth/login: persists refresh-token jti to refresh_tokens table.
  - /auth/refresh: rotates the refresh token (revokes old jti, issues new one)
    instead of re-issuing an access token against the same long-lived cookie.
  - /auth/logout: marks the current jti as revoked (soft invalidation).
  - /auth/me/delete: GDPR right-to-erasure — anonymises PII and soft-deletes
    the account, revokes all refresh tokens for the user.
  - Rate limiter now uses get_real_ip() (reads X-Real-IP from Caddy).
"""
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from slowapi import Limiter
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.dependencies import get_current_user, get_current_user_from_refresh, get_real_ip
from app.models import Availability, AvailabilityStatus, RefreshToken, User
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserPublic
from app.security import (
    create_access_token,
    create_refresh_token,
    hash_password,
    verify_password_safe,
)

router = APIRouter(prefix="/auth", tags=["auth"])
limiter = Limiter(key_func=get_real_ip)   # reads X-Real-IP from Caddy, not proxy IP

_RATE_LIMIT = settings.auth_rate_limit
_REGISTER_RATE_LIMIT = settings.register_rate_limit

COOKIE_SECURE = settings.app_env == "production"
COOKIE_MAX_AGE = settings.jwt_refresh_token_expire_days * 24 * 60 * 60


def _set_refresh_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key="refresh_token",
        value=token,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="strict",
        max_age=COOKIE_MAX_AGE,
        path="/auth",   # covers /auth/refresh AND /auth/logout
    )


# ---------------------------------------------------------------------------
# Register
# ---------------------------------------------------------------------------

@router.post("/register", response_model=UserPublic, status_code=status.HTTP_201_CREATED)
@limiter.limit(_REGISTER_RATE_LIMIT)
async def register(request: Request, body: RegisterRequest, db: AsyncSession = Depends(get_db)):
    existing = await db.execute(select(User).where(User.email == body.email))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")

    user = User(
        email=body.email,
        hashed_password=hash_password(body.password),
        display_name=body.display_name,
        languages=body.languages,
    )
    db.add(user)
    await db.flush()
    await db.refresh(user)
    return user


# ---------------------------------------------------------------------------
# Login — issues access token + persists refresh-token jti
# ---------------------------------------------------------------------------

@router.post("/login", response_model=TokenResponse)
@limiter.limit(_RATE_LIMIT)
async def login(
    request: Request,
    body: LoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(User).where(User.email == body.email))
    user = result.scalar_one_or_none()

    password_ok = verify_password_safe(body.password, user.hashed_password if user else None)

    if not user or not password_ok:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    if not user.is_active or user.is_banned or user.anonymised:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Account inactive or banned"
        )

    user.last_login = datetime.now(timezone.utc)

    access_token = create_access_token(str(user.id))
    refresh_token_str, jti, expires_at = create_refresh_token(str(user.id))

    # Persist the jti so it can be revoked / rotated later
    db.add(RefreshToken(jti=jti, user_id=user.id, expires_at=expires_at))

    _set_refresh_cookie(response, refresh_token_str)
    return TokenResponse(access_token=access_token)


# ---------------------------------------------------------------------------
# Refresh — rotate: revoke old jti, issue new token + new jti
# ---------------------------------------------------------------------------

@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    response: Response,
    user_and_token: tuple = Depends(get_current_user_from_refresh),
    db: AsyncSession = Depends(get_db),
):
    """
    Issues a new access token AND rotates the refresh token.

    The old jti is marked revoked so a stolen cookie cannot be silently
    replayed.  The browser receives a new Set-Cookie with the replacement.
    """
    user, old_raw_token = user_and_token

    # Revoke the old jti
    import jwt as _jwt
    from app.security import decode_token as _decode
    try:
        old_payload = _decode(old_raw_token)
        old_jti = uuid.UUID(old_payload["jti"])
        old_row = (await db.execute(
            select(RefreshToken).where(RefreshToken.jti == old_jti)
        )).scalar_one_or_none()
        if old_row:
            old_row.revoked = True
    except Exception:
        pass  # if decoding fails the dependency already rejected it

    # Issue replacement
    access_token = create_access_token(str(user.id))
    new_token_str, new_jti, new_expires_at = create_refresh_token(str(user.id))
    db.add(RefreshToken(jti=new_jti, user_id=user.id, expires_at=new_expires_at))

    _set_refresh_cookie(response, new_token_str)
    return TokenResponse(access_token=access_token)


# ---------------------------------------------------------------------------
# Logout — revoke the current jti and clear the cookie
# ---------------------------------------------------------------------------

@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    response: Response,
    user_and_token: tuple = Depends(get_current_user_from_refresh),
    db: AsyncSession = Depends(get_db),
):
    _, raw_token = user_and_token
    try:
        from app.security import decode_token as _decode
        payload = _decode(raw_token)
        jti = uuid.UUID(payload["jti"])
        row = (await db.execute(
            select(RefreshToken).where(RefreshToken.jti == jti)
        )).scalar_one_or_none()
        if row:
            row.revoked = True
    except Exception:
        pass

    response.delete_cookie(key="refresh_token", path="/auth")


# ---------------------------------------------------------------------------
# Me
# ---------------------------------------------------------------------------

@router.get("/me", response_model=UserPublic)
async def get_me(user: User = Depends(get_current_user)):
    return user


# ---------------------------------------------------------------------------
# Delete account — GDPR right to erasure
# ---------------------------------------------------------------------------

@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(
    response: Response,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Anonymises PII and soft-deletes the account.

    Actions taken:
      1. Anonymise email and display_name (PII scrub).
      2. Set is_active=False, anonymised=True, deleted_at=now.
      3. Revoke all refresh tokens for this user.
      4. Delete all push subscriptions.
      5. Delete all pending availability slots (matched ones are left so
         partner history is preserved; they will show a deleted partner).
      6. Clear the refresh-token cookie.
    """
    now = datetime.now(timezone.utc)
    uid = current_user.id
    anon_email = f"deleted_{uid}@deleted.invalid"
    anon_name = "Deleted user"

    # Anonymise user row
    current_user.email = anon_email
    current_user.display_name = anon_name
    current_user.hashed_password = ""          # prevent any future logins
    current_user.is_active = False
    current_user.anonymised = True
    current_user.deleted_at = now

    # Revoke all refresh tokens
    await db.execute(
        delete(RefreshToken).where(RefreshToken.user_id == uid)
    )

    # Delete pending slots (don't remove matched ones — partner history)
    await db.execute(
        delete(Availability).where(
            Availability.user_id == uid,
            Availability.status == AvailabilityStatus.pending,
        )
    )

    # Push subscriptions — delete all
    from app.models import PushSubscription
    await db.execute(
        delete(PushSubscription).where(PushSubscription.user_id == uid)
    )

    response.delete_cookie(key="refresh_token", path="/auth")
