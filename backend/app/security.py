"""
Cryptographic helpers for VideoMatch.

Changes vs original:
  - Argon2id parameters are now explicit (time_cost, memory_cost, parallelism,
    hash_len, salt_len) so a library upgrade cannot silently change them.
  - create_refresh_token now returns (token, jti, expires_at) so the caller
    can persist jti in the refresh_tokens table (revocable refresh tokens).
"""
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.config import settings

# ---------------------------------------------------------------------------
# Argon2id — parameters pinned explicitly.
# OWASP Argon2id minimum: t>=1, m>=19456 (19 MiB), p=1.
# We use t=2, m=65536 (64 MiB), p=2 — well above the minimum.
# ---------------------------------------------------------------------------
_ph = PasswordHasher(
    time_cost=2,
    memory_cost=65536,   # 64 MiB
    parallelism=2,
    hash_len=32,
    salt_len=16,
)

# Pre-computed dummy hash — always run a full Argon2 verification even when
# the user does not exist, preventing timing-based user-enumeration attacks.
_DUMMY_HASH = _ph.hash("dummy_password_for_timing_protection")


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return _ph.verify(hashed, plain)   # argon2-cffi: verify(hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def verify_password_safe(plain: str, hashed: str | None) -> bool:
    """Always performs a full Argon2 verification, even when hashed is None.
    Prevents user enumeration via response-time differences."""
    if hashed is None:
        try:
            _ph.verify(_DUMMY_HASH, plain)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            pass
        return False
    return verify_password(plain, hashed)


# ---------------------------------------------------------------------------
# JWT helpers
# ---------------------------------------------------------------------------

def _create_token(data: dict, expires_delta: timedelta) -> str:
    payload = data.copy()
    payload["exp"] = datetime.now(timezone.utc) + expires_delta
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def create_access_token(user_id: str) -> str:
    return _create_token(
        {"sub": user_id, "type": "access"},
        timedelta(minutes=settings.jwt_access_token_expire_minutes),
    )


def create_refresh_token(user_id: str) -> tuple[str, uuid.UUID, datetime]:
    """
    Returns (encoded_token, jti, expires_at).

    The caller must persist jti → refresh_tokens table so it can be checked
    for revocation and rotated on each /auth/refresh call.
    """
    jti = uuid.uuid4()
    expires_at = datetime.now(timezone.utc) + timedelta(
        days=settings.jwt_refresh_token_expire_days
    )
    token = _create_token(
        {"sub": user_id, "type": "refresh", "jti": str(jti)},
        timedelta(days=settings.jwt_refresh_token_expire_days),
    )
    return token, jti, expires_at


def decode_token(token: str) -> dict:
    """Raises jwt.PyJWTError on invalid or expired tokens."""
    return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
