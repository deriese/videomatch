"""
Tests for GET /admin/stats and GET /admin/health.

The admin token is set to a known value via the settings override
pattern used throughout the test suite.
"""
import pytest
from httpx import AsyncClient


ADMIN_TOKEN = "test-admin-token-abc123"


@pytest.fixture(autouse=True)
def _patch_admin_token(monkeypatch):
    """Inject a known admin token for all tests in this module."""
    from app import config as cfg
    monkeypatch.setattr(cfg.settings, "admin_token", ADMIN_TOKEN)


@pytest.mark.anyio
class TestAdminStats:

    async def test_stats_with_valid_token(self, client: AsyncClient):
        """/admin/stats returns 200 with expected keys when token is correct."""
        res = await client.get(
            "/admin/stats",
            headers={"X-Admin-Token": ADMIN_TOKEN},
        )
        assert res.status_code == 200
        data = res.json()
        assert "server"     in data
        assert "websockets" in data
        assert "users"      in data
        assert "matches"    in data
        # Verify nested keys
        assert "active_calls_both_peers" in data["websockets"]
        assert "by_status"               in data["matches"]
        assert "uptime"                  in data["server"]

    async def test_stats_missing_token_returns_403(self, client: AsyncClient):
        """/admin/stats without token returns 403."""
        res = await client.get("/admin/stats")
        assert res.status_code == 403

    async def test_stats_wrong_token_returns_403(self, client: AsyncClient):
        """/admin/stats with wrong token returns 403."""
        res = await client.get(
            "/admin/stats",
            headers={"X-Admin-Token": "wrong-token"},
        )
        assert res.status_code == 403

    async def test_stats_no_admin_token_configured_returns_503(
        self, client: AsyncClient, monkeypatch
    ):
        """If ADMIN_TOKEN is not configured, returns 503."""
        from app import config as cfg
        monkeypatch.setattr(cfg.settings, "admin_token", "")
        res = await client.get(
            "/admin/stats",
            headers={"X-Admin-Token": "any"},
        )
        assert res.status_code == 503

    async def test_stats_match_counts_increase_after_match(self, client: AsyncClient):
        """Match stats reflect actual DB state."""
        from datetime import datetime, timezone, timedelta

        async def _register_login(email, name):
            await client.post("/auth/register", json={
                "email": email, "password": "pass12345",
                "display_name": name, "languages": ["en"],
            })
            r = await client.post("/auth/login", json={"email": email, "password": "pass12345"})
            return r.json()["access_token"]

        def _rng(base):
            end = base + timedelta(hours=1)
            return {"start_time": base.isoformat(), "end_time": end.isoformat()}

        token_a = await _register_login("admin_a@example.com", "AdminA")
        token_b = await _register_login("admin_b@example.com", "AdminB")

        # Check initial state
        before = (await client.get(
            "/admin/stats", headers={"X-Admin-Token": ADMIN_TOKEN},
        )).json()
        matched_before = before["matches"]["by_status"].get("matched", 0)

        # Create a match
        base = datetime.now(timezone.utc) + timedelta(hours=2)
        base = base.replace(minute=0, second=0, microsecond=0)
        await client.post("/schedule/availability", json=_rng(base),
                          headers={"Authorization": f"Bearer {token_a}"})
        await client.post("/schedule/availability", json=_rng(base),
                          headers={"Authorization": f"Bearer {token_b}"})

        after = (await client.get(
            "/admin/stats", headers={"X-Admin-Token": ADMIN_TOKEN},
        )).json()
        matched_after = after["matches"]["by_status"].get("matched", 0)
        assert matched_after == matched_before + 1


@pytest.mark.anyio
class TestAdminHealth:

    async def test_health_with_valid_token(self, client: AsyncClient):
        res = await client.get(
            "/admin/health",
            headers={"X-Admin-Token": ADMIN_TOKEN},
        )
        assert res.status_code == 200
        assert res.json()["status"] == "ok"

    async def test_health_without_token_returns_403(self, client: AsyncClient):
        res = await client.get("/admin/health")
        assert res.status_code == 403
