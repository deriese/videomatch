"""
Unit tests for app/security.py — pure functions, no I/O.
"""
import time

import jwt
import pytest

from app.security import (
    _create_token,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
    verify_password_safe,
)
from datetime import timedelta


class TestPasswordHashing:
    def test_hash_is_not_plaintext(self):
        assert hash_password("mysecret") != "mysecret"

    def test_hash_uses_argon2(self):
        hashed = hash_password("mysecret")
        assert hashed.startswith("$argon2"), f"Expected argon2 hash, got: {hashed[:20]}"

    def test_verify_correct_password(self):
        assert verify_password("correcthorse", hash_password("correcthorse")) is True

    def test_verify_wrong_password(self):
        assert verify_password("wrongpassword", hash_password("correcthorse")) is False

    def test_same_password_produces_different_hashes(self):
        """Argon2 uses a random salt — two hashes of the same password must differ."""
        assert hash_password("same") != hash_password("same")

    def test_verify_password_safe_with_valid_hash(self):
        assert verify_password_safe("password123", hash_password("password123")) is True

    def test_verify_password_safe_wrong_password(self):
        assert verify_password_safe("wrongpassword", hash_password("password123")) is False

    def test_verify_password_safe_with_none_returns_false(self):
        assert verify_password_safe("anypassword", None) is False

    def test_verify_password_safe_none_still_takes_time(self):
        """verify_password_safe(None) must run a dummy Argon2 hash to prevent
        timing-based user enumeration. Instant response would indicate no hash ran."""
        start = time.perf_counter()
        verify_password_safe("anypassword", None)
        elapsed = time.perf_counter() - start
        assert elapsed > 0.0005, f"verify_password_safe(None) was suspiciously fast: {elapsed:.4f}s"


class TestJWT:
    def test_access_token_decodes_correctly(self):
        payload = decode_token(create_access_token("user-123"))
        assert payload["sub"] == "user-123"
        assert payload["type"] == "access"

    def test_refresh_token_decodes_correctly(self):
        payload = decode_token(create_refresh_token("user-456")[0])
        assert payload["sub"] == "user-456"
        assert payload["type"] == "refresh"

    def test_access_and_refresh_tokens_differ(self):
        assert create_access_token("user-123") != create_refresh_token("user-123")[0]

    def test_tampered_token_raises(self):
        token = create_access_token("user-123")
        tampered = token[:-5] + "XXXXX"
        with pytest.raises(jwt.PyJWTError):
            decode_token(tampered)

    def test_token_with_wrong_secret_raises(self):
        rogue_token = jwt.encode(
            {"sub": "hacker", "type": "access"},
            "wrong_secret",
        )
        with pytest.raises(jwt.PyJWTError):
            decode_token(rogue_token)

    def test_expired_token_raises(self):
        token = _create_token({"sub": "user-123", "type": "access"}, timedelta(seconds=-1))
        with pytest.raises(jwt.PyJWTError):
            decode_token(token)

    def test_access_token_has_exp_claim(self):
        assert "exp" in decode_token(create_access_token("user-123"))

    def test_refresh_token_expires_later_than_access_token(self):
        access_exp = decode_token(create_access_token("user-123"))["exp"]
        refresh_exp = decode_token(create_refresh_token("user-123")[0])["exp"]
        assert refresh_exp > access_exp
