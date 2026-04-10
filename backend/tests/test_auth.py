"""
Integration tests for /auth endpoints.

Each test runs against the full FastAPI app with a real PostgreSQL test database.
The DB is wiped between tests (see conftest.py).
"""
import pytest
from httpx import AsyncClient

from tests.conftest import ALICE, BOB, TestSessionLocal, login_user, register_user


class TestRegister:
    async def test_register_success(self, client: AsyncClient):
        res = await client.post("/auth/register", json=ALICE)
        assert res.status_code == 201
        data = res.json()
        assert data["email"] == ALICE["email"]
        assert data["display_name"] == ALICE["display_name"]
        assert data["languages"] == ALICE["languages"]
        assert data["is_verified"] is False
        assert data["reputation_score"] == 0
        assert "id" in data
        assert "created_at" in data
        # Password must never be returned
        assert "password" not in data
        assert "hashed_password" not in data

    async def test_register_duplicate_email_returns_409(self, client: AsyncClient):
        await register_user(client, ALICE)
        res = await client.post("/auth/register", json=ALICE)
        assert res.status_code == 409
        assert "already registered" in res.json()["detail"].lower()

    async def test_register_different_users_succeed(self, client: AsyncClient):
        r1 = await client.post("/auth/register", json=ALICE)
        r2 = await client.post("/auth/register", json=BOB)
        assert r1.status_code == 201
        assert r2.status_code == 201
        assert r1.json()["id"] != r2.json()["id"]

    async def test_register_short_password_returns_422(self, client: AsyncClient):
        payload = {**ALICE, "password": "short"}
        res = await client.post("/auth/register", json=payload)
        assert res.status_code == 422

    async def test_register_invalid_email_returns_422(self, client: AsyncClient):
        payload = {**ALICE, "email": "not-an-email"}
        res = await client.post("/auth/register", json=payload)
        assert res.status_code == 422

    async def test_register_short_display_name_returns_422(self, client: AsyncClient):
        payload = {**ALICE, "display_name": "A"}
        res = await client.post("/auth/register", json=payload)
        assert res.status_code == 422

    async def test_register_missing_fields_returns_422(self, client: AsyncClient):
        res = await client.post("/auth/register", json={"email": "a@b.com"})
        assert res.status_code == 422


class TestLogin:
    async def test_login_success_returns_access_token(self, client: AsyncClient):
        await register_user(client, ALICE)
        res = await client.post("/auth/login", json={
            "email": ALICE["email"], "password": ALICE["password"]
        })
        assert res.status_code == 200
        data = res.json()
        assert "access_token" in data
        assert data["token_type"] == "bearer"

    async def test_login_sets_httponly_cookie(self, client: AsyncClient):
        await register_user(client, ALICE)
        res = await client.post("/auth/login", json={
            "email": ALICE["email"], "password": ALICE["password"]
        })
        assert res.status_code == 200
        cookie = res.cookies.get("refresh_token")
        assert cookie is not None, "refresh_token cookie not set"

    async def test_login_wrong_password_returns_401(self, client: AsyncClient):
        await register_user(client, ALICE)
        res = await client.post("/auth/login", json={
            "email": ALICE["email"], "password": "wrongpassword"
        })
        assert res.status_code == 401

    async def test_login_unknown_email_returns_401(self, client: AsyncClient):
        res = await client.post("/auth/login", json={
            "email": "ghost@example.com", "password": "irrelevant"
        })
        assert res.status_code == 401

    async def test_login_unknown_and_wrong_return_same_status(self, client: AsyncClient):
        """Both wrong-password and unknown-email must return identical status codes
        to prevent user enumeration."""
        await register_user(client, ALICE)
        r_wrong_pw = await client.post("/auth/login", json={
            "email": ALICE["email"], "password": "wrongpassword"
        })
        r_no_user = await client.post("/auth/login", json={
            "email": "nobody@example.com", "password": "wrongpassword"
        })
        assert r_wrong_pw.status_code == r_no_user.status_code == 401

    async def test_login_updates_last_login(self, client: AsyncClient):
        from sqlalchemy import select
        from app.models import User

        await register_user(client, ALICE)

        # Confirm last_login is null before first login
        async with TestSessionLocal() as session:
            result = await session.execute(
                select(User.last_login).where(User.email == ALICE["email"])
            )
            assert result.scalar_one_or_none() is None

        await client.post("/auth/login", json={
            "email": ALICE["email"], "password": ALICE["password"]
        })

        # Fresh session to see the committed update from the login request
        async with TestSessionLocal() as session:
            result = await session.execute(
                select(User.last_login).where(User.email == ALICE["email"])
            )
            last_login = result.scalar_one_or_none()
        assert last_login is not None


class TestRefresh:
    async def test_refresh_returns_new_access_token(self, client: AsyncClient):
        await register_user(client, ALICE)
        access1, _ = await login_user(client, ALICE)

        res = await client.post("/auth/refresh")
        assert res.status_code == 200
        access2 = res.json()["access_token"]
        # New token is valid (different due to new exp, same sub)
        from app.security import decode_token
        assert decode_token(access2)["sub"] == decode_token(access1)["sub"]

    async def test_refresh_without_cookie_returns_401(self, client: AsyncClient):
        res = await client.post("/auth/refresh")
        assert res.status_code == 401

    async def test_refresh_with_tampered_cookie_returns_401(self, client: AsyncClient):
        await register_user(client, ALICE)
        await login_user(client, ALICE)
        client.cookies.set("refresh_token", "tampered.token.value")
        res = await client.post("/auth/refresh")
        assert res.status_code == 401


class TestLogout:
    async def test_logout_clears_cookie(self, client: AsyncClient):
        await register_user(client, ALICE)
        await login_user(client, ALICE)
        res = await client.post("/auth/logout")
        assert res.status_code == 204
        # After logout, refresh should fail
        res2 = await client.post("/auth/refresh")
        assert res2.status_code == 401


class TestGetMe:
    async def test_get_me_returns_profile(self, client: AsyncClient):
        await register_user(client, ALICE)
        access_token, _ = await login_user(client, ALICE)

        res = await client.get("/auth/me", headers={"Authorization": f"Bearer {access_token}"})
        assert res.status_code == 200
        data = res.json()
        assert data["email"] == ALICE["email"]
        assert data["display_name"] == ALICE["display_name"]

    async def test_get_me_without_token_returns_401(self, client: AsyncClient):
        res = await client.get("/auth/me")
        assert res.status_code == 401

    async def test_get_me_with_invalid_token_returns_401(self, client: AsyncClient):
        res = await client.get("/auth/me", headers={"Authorization": "Bearer invalid.token.here"})
        assert res.status_code == 401

    async def test_get_me_with_refresh_token_as_bearer_returns_401(self, client: AsyncClient):
        """Refresh tokens must not be accepted as access tokens."""
        await register_user(client, ALICE)
        await login_user(client, ALICE)
        refresh_token = client.cookies.get("refresh_token")
        assert refresh_token is not None

        res = await client.get("/auth/me", headers={"Authorization": f"Bearer {refresh_token}"})
        assert res.status_code == 401


class TestHealth:
    async def test_health_returns_ok(self, client: AsyncClient):
        res = await client.get("/health")
        assert res.status_code == 200
        assert res.json() == {"status": "ok"}


# ---------------------------------------------------------------------------
# Pydantic error shape tests — ensure 422 bodies are parseable by the frontend
# ---------------------------------------------------------------------------

class TestRegisterValidationErrors:
    """
    Verify that validation errors return well-structured 422 bodies.
    The frontend's parseError() expects detail to be a list of objects with a
    'msg' field — these tests guard that contract.
    """

    async def test_short_password_returns_422_with_msg(self, client: AsyncClient):
        res = await client.post("/auth/register", json={
            "email": "x@example.com", "password": "short",
            "display_name": "Alice", "languages": ["en"],
        })
        assert res.status_code == 422
        detail = res.json()["detail"]
        assert isinstance(detail, list)
        assert any("msg" in e for e in detail)
        assert any("8" in e.get("msg", "") or "password" in e.get("msg", "").lower()
                   for e in detail)

    async def test_short_display_name_returns_422_with_msg(self, client: AsyncClient):
        res = await client.post("/auth/register", json={
            "email": "x@example.com", "password": "longpassword",
            "display_name": "X", "languages": ["en"],
        })
        assert res.status_code == 422
        detail = res.json()["detail"]
        assert isinstance(detail, list)
        assert any("msg" in e for e in detail)

    async def test_invalid_email_returns_422_with_msg(self, client: AsyncClient):
        res = await client.post("/auth/register", json={
            "email": "not-an-email", "password": "longpassword",
            "display_name": "Alice", "languages": ["en"],
        })
        assert res.status_code == 422
        detail = res.json()["detail"]
        assert isinstance(detail, list)
        assert any("msg" in e for e in detail)

    async def test_missing_field_returns_422(self, client: AsyncClient):
        """Frontend must always send all required fields."""
        res = await client.post("/auth/register", json={
            "email": "x@example.com", "password": "longpassword",
            # display_name missing
        })
        assert res.status_code == 422

    async def test_valid_registration_returns_201(self, client: AsyncClient):
        """Smoke test: a correctly-formed request must succeed."""
        res = await client.post("/auth/register", json={
            "email": "newuser@example.com",
            "password": "securepassword",
            "display_name": "New User",
            "languages": ["en"],
        })
        assert res.status_code == 201
        data = res.json()
        assert data["email"] == "newuser@example.com"
        assert data["display_name"] == "New User"
