"""
Integration tests for /push endpoints and scheduler jobs.
"""
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient

from app.config import settings
from tests.conftest import ALICE, login_user, register_user

FAKE_SUB = {
    "endpoint": "https://push.example.com/fake-endpoint-123",
    "p256dh": "BNcRdreALRFXTkOOUHK1EtK2wtaz5Ry4YfYCA_0QTpQtUbVlTiHTeDqk7xI5aTVU5HEHf0BESPwSMuRwqg",
    "auth": "tBHItJI5svbpez7KI4CCXg",
}
FAKE_SUB_2 = {**FAKE_SUB, "endpoint": "https://push.example.com/other-456"}


async def _register_login(client: AsyncClient) -> str:
    await register_user(client, ALICE)
    token, _ = await login_user(client, ALICE)
    return token


# ===========================================================================
# VAPID public key endpoint
# ===========================================================================

class TestVapidPublicKey:

    async def test_returns_503_when_not_configured(self, client: AsyncClient):
        res = await client.get("/push/vapid-public-key")
        assert res.status_code == 503

    async def test_returns_key_when_configured(self, client: AsyncClient):
        orig_priv = settings.vapid_private_key
        orig_pub = settings.vapid_public_key
        settings.vapid_private_key = "fake_private"
        settings.vapid_public_key = "BFakePublicKey=="
        try:
            res = await client.get("/push/vapid-public-key")
            assert res.status_code == 200
            assert res.json()["public_key"] == "BFakePublicKey=="
        finally:
            settings.vapid_private_key = orig_priv
            settings.vapid_public_key = orig_pub


# ===========================================================================
# Subscribe / unsubscribe
# ===========================================================================

class TestSubscribe:

    async def test_subscribe_success(self, client: AsyncClient):
        token = await _register_login(client)
        res = await client.post(
            "/push/subscribe", json=FAKE_SUB,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 201
        assert res.json()["status"] == "subscribed"
        assert "id" in res.json()

    async def test_subscribe_upsert_same_endpoint(self, client: AsyncClient):
        token = await _register_login(client)
        headers = {"Authorization": f"Bearer {token}"}
        r1 = await client.post("/push/subscribe", json=FAKE_SUB, headers=headers)
        r2 = await client.post("/push/subscribe", json=FAKE_SUB, headers=headers)
        assert r1.status_code == r2.status_code == 201
        assert r1.json()["id"] == r2.json()["id"]

    async def test_subscribe_multiple_endpoints(self, client: AsyncClient):
        token = await _register_login(client)
        headers = {"Authorization": f"Bearer {token}"}
        r1 = await client.post("/push/subscribe", json=FAKE_SUB, headers=headers)
        r2 = await client.post("/push/subscribe", json=FAKE_SUB_2, headers=headers)
        assert r1.status_code == r2.status_code == 201
        assert r1.json()["id"] != r2.json()["id"]

    async def test_subscribe_unauthenticated_returns_401(self, client: AsyncClient):
        assert (await client.post("/push/subscribe", json=FAKE_SUB)).status_code == 401


class TestUnsubscribe:

    async def test_unsubscribe_success(self, client: AsyncClient):
        token = await _register_login(client)
        headers = {"Authorization": f"Bearer {token}"}
        await client.post("/push/subscribe", json=FAKE_SUB, headers=headers)
        res = await client.request("DELETE", "/push/subscribe", json=FAKE_SUB, headers=headers)
        assert res.status_code == 204

    async def test_unsubscribe_nonexistent_is_idempotent(self, client: AsyncClient):
        token = await _register_login(client)
        res = await client.request(
            "DELETE", "/push/subscribe", json=FAKE_SUB,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 204

    async def test_unsubscribe_unauthenticated_returns_401(self, client: AsyncClient):
        assert (
            await client.request("DELETE", "/push/subscribe", json=FAKE_SUB)
        ).status_code == 401


# ===========================================================================
# remind_users scheduler job
#
# remind_users uses app.scheduler.AsyncSessionLocal (module-level import).
# We patch that name directly so no real DB connection is made.
# push_enabled is a @property on Settings — patch it via unittest.mock.patch.object.
# ===========================================================================

class TestRemindUsersJob:

    async def test_skips_when_vapid_not_configured(self):
        """push_enabled=False → _send_push_to_user returns early, no raise."""
        from app.scheduler import remind_users

        assert not settings.push_enabled

        mock_match = MagicMock()
        mock_match.user1_id = uuid.uuid4()
        mock_match.user2_id = uuid.uuid4()
        mock_match.scheduled_time = datetime(2030, 1, 1, 10, 0, tzinfo=timezone.utc)
        mock_user = MagicMock(id=uuid.uuid4())

        # execute() must return a plain MagicMock — not AsyncMock — so that
        # .scalar_one_or_none() and .scalar_one() return values, not coroutines.
        mock_execute_result = MagicMock()
        mock_execute_result.scalar_one_or_none.return_value = mock_match
        mock_execute_result.scalar_one.return_value = mock_user

        mock_session = AsyncMock()
        mock_session.execute.return_value = mock_execute_result
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        with patch("app.scheduler.AsyncSessionLocal", return_value=mock_session):
            await remind_users(str(uuid.uuid4()))  # must not raise

    async def test_calls_push_for_both_users_when_vapid_configured(self):
        """With VAPID configured, _send_push_to_user is called for each participant."""
        from app import scheduler as sched_module
        from app.scheduler import remind_users

        user1_id = uuid.uuid4()
        user2_id = uuid.uuid4()
        match_id = uuid.uuid4()

        mock_match = MagicMock(
            id=match_id, user1_id=user1_id, user2_id=user2_id,
            scheduled_time=datetime(2030, 1, 1, 10, 0, tzinfo=timezone.utc),
        )
        mock_user1 = MagicMock(id=user1_id)
        mock_user2 = MagicMock(id=user2_id)

        results = iter([
            MagicMock(scalar_one_or_none=MagicMock(return_value=mock_match)),
            MagicMock(scalar_one=MagicMock(return_value=mock_user1)),
            MagicMock(scalar_one=MagicMock(return_value=mock_user2)),
        ])

        mock_session = AsyncMock()
        mock_session.execute.side_effect = lambda _: next(results)
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        push_calls = []

        async def fake_send(uid, title, body):
            push_calls.append(uid)

        with (
            patch("app.scheduler.AsyncSessionLocal", return_value=mock_session),
            patch.object(sched_module, "_send_push_to_user", side_effect=fake_send),
        ):
            # Temporarily enable push_enabled via property patch
            with patch.object(type(settings), "push_enabled", new_callable=lambda: property(lambda s: True)):
                await remind_users(str(match_id))

        assert len(push_calls) == 2
        assert user1_id in push_calls
        assert user2_id in push_calls

    async def test_handles_nonexistent_match_gracefully(self):
        """Non-existent match_id must log and return without raising."""
        from app.scheduler import remind_users

        mock_execute_result = MagicMock()
        mock_execute_result.scalar_one_or_none.return_value = None  # match not found

        mock_session = AsyncMock()
        mock_session.execute.return_value = mock_execute_result
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        with patch("app.scheduler.AsyncSessionLocal", return_value=mock_session):
            await remind_users(str(uuid.uuid4()))  # must not raise
