"""
Integration tests for GET /turn/credentials

HMAC-SHA1 credential generation for Coturn REST API.
Tests verify the credential format and HMAC correctness without needing
a live Coturn server.
"""
import base64
import hashlib
import hmac
import time

import pytest
from httpx import AsyncClient

from app.config import settings
from tests.conftest import ALICE, login_user, register_user


async def _register_login(client: AsyncClient) -> str:
    await register_user(client, ALICE)
    token, _ = await login_user(client, ALICE)
    return token


class TestTurnCredentials:

    async def test_returns_503_when_not_configured(self, client: AsyncClient):
        """No COTURN_SECRET set in test env → 503."""
        token = await _register_login(client)
        res = await client.get(
            "/turn/credentials",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 503

    async def test_unauthenticated_returns_401(self, client: AsyncClient):
        res = await client.get("/turn/credentials")
        assert res.status_code == 401

    async def test_credentials_format_when_configured(self, client: AsyncClient):
        """With COTURN_SECRET set, response contains valid credential fields."""
        token = await _register_login(client)

        orig_secret = settings.coturn_secret
        orig_host = settings.turn_server_host
        settings.coturn_secret = "test_secret_for_hmac"
        settings.turn_server_host = "turn.example.com"

        try:
            res = await client.get(
                "/turn/credentials",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert res.status_code == 200
            data = res.json()

            assert "username" in data
            assert "password" in data
            assert "ttl" in data
            assert "uris" in data
            assert len(data["uris"]) == 3
            assert any("turn:" in u for u in data["uris"])
            assert any("turns:" in u for u in data["uris"])
        finally:
            settings.coturn_secret = orig_secret
            settings.turn_server_host = orig_host

    async def test_credentials_hmac_is_correct(self, client: AsyncClient):
        """Verify the password is exactly HMAC-SHA1(secret, username) base64-encoded."""
        token = await _register_login(client)

        orig_secret = settings.coturn_secret
        orig_host = settings.turn_server_host
        settings.coturn_secret = "my_test_secret"
        settings.turn_server_host = "turn.example.com"

        try:
            before = int(time.time())
            res = await client.get(
                "/turn/credentials",
                headers={"Authorization": f"Bearer {token}"},
            )
            after = int(time.time())
            assert res.status_code == 200
            data = res.json()

            username = data["username"]
            expiry_str, user_id = username.split(":", 1)
            expiry = int(expiry_str)

            # Expiry must be ~1 hour from now
            assert before + 3500 <= expiry <= after + 3700

            # Recompute HMAC and compare
            expected_mac = hmac.new(
                "my_test_secret".encode(),
                username.encode(),
                hashlib.sha1,
            )
            expected_password = base64.b64encode(expected_mac.digest()).decode()
            assert data["password"] == expected_password
        finally:
            settings.coturn_secret = orig_secret
            settings.turn_server_host = orig_host

    async def test_username_contains_user_id(self, client: AsyncClient):
        """Username format is '<expiry>:<user_id>'."""
        token = await _register_login(client)

        orig = settings.coturn_secret
        settings.coturn_secret = "test_secret"
        try:
            res = await client.get(
                "/turn/credentials",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert res.status_code == 200
            username = res.json()["username"]
            parts = username.split(":", 1)
            assert len(parts) == 2
            assert parts[0].isdigit()
            # Second part should be a valid UUID
            import uuid
            uuid.UUID(parts[1])  # raises if invalid
        finally:
            settings.coturn_secret = orig
