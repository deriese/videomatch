"""
Tests for /ws/signaling/{room_id}.

Approach:
  Guard tests (auth, time-window, membership) use a single sync WS connection
  per test — these are safe with TestClient because the server closes
  immediately.

  Behavioural tests (relay, joined-status, room-full) mock the collaboration
  points (signaling_manager, _set_match_joined) rather than opening concurrent
  WS connections. Starlette's TestClient is not safe for concurrent WS
  connections from multiple threads (internal ASGI transport deadlocks).
  Mocking is also the correct test scope: we verify the router calls the right
  functions with the right arguments; ConnectionManager's broadcast logic has
  its own unit tests (test_chat.py uses the same manager).
"""
import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from starlette.testclient import TestClient

from app.database import get_db
from app.main import app
from app.models import MatchStatus
from tests.conftest import ALICE, BOB, TestSessionLocal

ALICE_DE = {**ALICE, "languages": ["en", "de"]}
BOB_DE   = {**BOB,   "languages": ["en", "de"]}


# ---------------------------------------------------------------------------
# Fixture
# ---------------------------------------------------------------------------

@pytest.fixture
def sync_client():
    """
    Sync TestClient with:
    - get_db overridden to use NullPool TestSessionLocal (REST endpoints)
    - db_factory patched to TestSessionLocal (WebSocket handlers)
    """
    async def override_get_db():
        async with TestSessionLocal() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = override_get_db

    with patch("app.routers.signaling.db_factory", TestSessionLocal):
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c

    app.dependency_overrides.clear()


def _register_login(c: TestClient, user: dict) -> str:
    c.post("/auth/register", json=user)
    return c.post("/auth/login", json={
        "email": user["email"], "password": user["password"]
    }).json()["access_token"]


def _create_match(c: TestClient, scheduled_time: datetime) -> tuple[str, str, str]:
    """Register Alice & Bob, insert a Match row directly (bypasses schedule API
    time guards so tests can use past/near-future scheduled_times freely)."""
    token_a = _register_login(c, ALICE_DE)
    token_b = _register_login(c, BOB_DE)

    from sqlalchemy import select as _sel
    from app.models import User as _User, Match as _Match
    import asyncio as _asyncio

    room_id = uuid.uuid4()

    async def _insert():
        async with TestSessionLocal() as db:
            alice = (await db.execute(_sel(_User).where(_User.email == ALICE_DE["email"]))).scalar_one()
            bob   = (await db.execute(_sel(_User).where(_User.email == BOB_DE["email"]))).scalar_one()
            m = _Match(
                user1_id=alice.id, user2_id=bob.id,
                scheduled_time=scheduled_time,
                room_id=room_id,
            )
            db.add(m)
            await db.commit()

    _asyncio.run(_insert())
    return token_a, token_b, str(room_id)


# ===========================================================================
# Guard tests — safe to run with single sync TestClient connection per test
# ===========================================================================

class TestSignalingGuards:

    def test_invalid_token_rejected(self, sync_client: TestClient):
        with pytest.raises(Exception):
            with sync_client.websocket_connect(
                f"/ws/signaling/{uuid.uuid4()}?token=bad.token.here"
            ):
                pass

    def test_non_member_rejected(self, sync_client: TestClient):
        """Valid token but user is not a member of this room → disconnect."""
        token_a = _register_login(sync_client, ALICE_DE)
        with pytest.raises(Exception):
            with sync_client.websocket_connect(
                f"/ws/signaling/{uuid.uuid4()}?token={token_a}"
            ):
                pass

    def test_too_early_rejected(self, sync_client: TestClient):
        """Connection far outside the early-join window is rejected (4002)."""
        far_future = datetime.now(timezone.utc) + timedelta(hours=2)
        token_a, _, room_id = _create_match(sync_client, far_future)
        with pytest.raises(Exception):
            with sync_client.websocket_connect(
                f"/ws/signaling/{room_id}?token={token_a}"
            ):
                pass

    def test_within_window_accepted(self, sync_client: TestClient):
        """A slot scheduled 3 minutes from now is within the early-join window → accepted."""
        near_future = datetime.now(timezone.utc) + timedelta(minutes=3)
        token_a, _, room_id = _create_match(sync_client, near_future)
        # Must not raise
        with sync_client.websocket_connect(
            f"/ws/signaling/{room_id}?token={token_a}"
        ) as ws:
            pass

    def test_past_scheduled_time_accepted(self, sync_client: TestClient):
        """Scheduled time in the recent past (within 60-min window) is accepted."""
        past = datetime.now(timezone.utc) - timedelta(minutes=30)
        token_a, _, room_id = _create_match(sync_client, past)
        with sync_client.websocket_connect(
            f"/ws/signaling/{room_id}?token={token_a}"
        ) as ws:
            pass


# ===========================================================================
# Behavioural tests — mock collaboration points to avoid concurrent WS
# ===========================================================================

class TestSignalingBehaviour:

    def test_set_match_joined_called_on_connect(self, sync_client: TestClient):
        """
        _set_match_joined must be called with the correct match_id when a
        participant connects within the time window.
        Mocked to avoid race between server commit and test DB read.
        """
        past = datetime.now(timezone.utc) - timedelta(minutes=30)
        token_a, _, room_id = _create_match(sync_client, past)

        # Look up the match_id for the room
        async def _get_match_id():
            from sqlalchemy import select
            from app.models import Match
            async with TestSessionLocal() as db:
                m = (await db.execute(
                    select(Match).where(Match.room_id == uuid.UUID(room_id))
                )).scalar_one()
                return m.id

        expected_match_id = asyncio.run(_get_match_id())

        with patch("app.routers.signaling._set_match_joined", new_callable=AsyncMock) as mock_joined:
            with sync_client.websocket_connect(
                f"/ws/signaling/{room_id}?token={token_a}"
            ) as ws:
                pass

        mock_joined.assert_called_once_with(expected_match_id)

    def test_sdp_offer_relayed_to_room(self, sync_client: TestClient):
        """
        SDP offer sent by Alice is forwarded via signaling_manager.broadcast
        with 'from' field set to Alice's user_id.
        """
        past = datetime.now(timezone.utc) - timedelta(minutes=30)
        token_a, _, room_id = _create_match(sync_client, past)

        # Get Alice's user_id for assertion
        async def _get_alice_id():
            from sqlalchemy import select
            from app.models import User
            async with TestSessionLocal() as db:
                u = (await db.execute(
                    select(User).where(User.email == ALICE_DE["email"])
                )).scalar_one()
                return str(u.id)

        alice_id = asyncio.run(_get_alice_id())

        with patch("app.routers.signaling._set_match_joined", new_callable=AsyncMock):
            with patch(
                "app.routers.signaling.signaling_manager.broadcast",
                new_callable=AsyncMock,
            ) as mock_broadcast:
                with sync_client.websocket_connect(
                    f"/ws/signaling/{room_id}?token={token_a}"
                ) as ws:
                    ws.send_json({"type": "offer", "payload": {"sdp": "v=0..."}})

        # Filter out lifecycle events (peer-joined, peer-left) added in this version
        signal_calls = [c for c in mock_broadcast.call_args_list
                        if c[0][1].get("type") not in ("peer-joined", "peer-left")]
        assert len(signal_calls) == 1
        _, relayed_msg = signal_calls[0][0]
        assert relayed_msg["type"] == "offer"
        assert relayed_msg["payload"]["sdp"] == "v=0..."
        assert relayed_msg["from"] == alice_id

    def test_ice_candidate_relayed(self, sync_client: TestClient):
        """ICE candidates are forwarded via broadcast."""
        past = datetime.now(timezone.utc) - timedelta(minutes=30)
        token_a, _, room_id = _create_match(sync_client, past)

        with patch("app.routers.signaling._set_match_joined", new_callable=AsyncMock):
            with patch(
                "app.routers.signaling.signaling_manager.broadcast",
                new_callable=AsyncMock,
            ) as mock_broadcast:
                with sync_client.websocket_connect(
                    f"/ws/signaling/{room_id}?token={token_a}"
                ) as ws:
                    ws.send_json({"type": "ice-candidate", "payload": {"candidate": "..."}})

        signal_calls = [c for c in mock_broadcast.call_args_list
                        if c[0][1].get("type") not in ("peer-joined", "peer-left")]
        assert len(signal_calls) == 1
        _, relayed_msg = signal_calls[0][0]
        assert relayed_msg["type"] == "ice-candidate"
        assert "from" in relayed_msg

    def test_multiple_messages_relayed_in_order(self, sync_client: TestClient):
        """Multiple messages are each relayed via broadcast in send order."""
        past = datetime.now(timezone.utc) - timedelta(minutes=30)
        token_a, _, room_id = _create_match(sync_client, past)

        with patch("app.routers.signaling._set_match_joined", new_callable=AsyncMock):
            with patch(
                "app.routers.signaling.signaling_manager.broadcast",
                new_callable=AsyncMock,
            ) as mock_broadcast:
                with sync_client.websocket_connect(
                    f"/ws/signaling/{room_id}?token={token_a}"
                ) as ws:
                    ws.send_json({"type": "offer",         "payload": {"sdp": "v=0..."}})
                    ws.send_json({"type": "ice-candidate", "payload": {"candidate": "a"}})
                    ws.send_json({"type": "ice-candidate", "payload": {"candidate": "b"}})

        signal_calls = [c for c in mock_broadcast.call_args_list
                        if c[0][1].get("type") not in ("peer-joined", "peer-left")]
        assert len(signal_calls) == 3
        types = [c[0][1]["type"] for c in signal_calls]
        assert types == ["offer", "ice-candidate", "ice-candidate"]

    def test_room_full_triggers_close(self, sync_client: TestClient):
        """
        Third connection to a full room is rejected with close code 4004.

        We pre-fill signaling_manager._rooms with 2 fake entries so that
        ConnectionManager.connect() itself sends the close frame via
        websocket.close(4004) — the real code path, no mocking of connect().
        Mocking connect() would skip websocket.accept() too, causing the
        TestClient to hang waiting for the handshake to complete.
        """
        from app.connection_manager import signaling_manager
        from unittest.mock import MagicMock

        past = datetime.now(timezone.utc) - timedelta(minutes=30)
        token_a, _, room_id = _create_match(sync_client, past)

        with patch("app.routers.signaling._set_match_joined", new_callable=AsyncMock):
            # Pre-fill the room with 2 fake WebSocket stubs
            room_key = str(room_id)
            fake_ws_1 = MagicMock()
            fake_ws_2 = MagicMock()
            signaling_manager._rooms[room_key] = [fake_ws_1, fake_ws_2]

            try:
                with pytest.raises(Exception):
                    with sync_client.websocket_connect(
                        f"/ws/signaling/{room_id}?token={token_a}"
                    ) as ws:
                        pass
            finally:
                # Clean up so other tests start with an empty manager
                signaling_manager._rooms.pop(room_key, None)
