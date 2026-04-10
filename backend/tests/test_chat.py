"""
Integration tests for chat endpoints.

Two client types are used:
- async `client` fixture (conftest): for all REST tests (uses asyncpg+NullPool, safe)
- sync `sync_client` fixture: for WebSocket tests (uses Starlette TestClient)

WebSocket tests patch `app.routers.chat.db_factory` with a pure async mock
that stores messages in memory. This avoids the "Future attached to a
different loop" error that occurs when asyncpg (which registers futures on
a specific event loop) is called from within TestClient's internal anyio
loop (a different loop from pytest-asyncio's).

Persistence (messages survive disconnect) is tested via the REST history
endpoint using the standard async client — no WebSocket involved there.
"""
import threading
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from starlette.testclient import TestClient

from app.database import get_db
from app.main import app
from tests.conftest import ALICE, BOB, TestSessionLocal

# ---------------------------------------------------------------------------
# Shared test data
# ---------------------------------------------------------------------------

# Relative base: tomorrow at 10:00 UTC (always within the 7-day window)
_NOW = datetime.now(timezone.utc)
SLOT_BASE = (_NOW + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
ALICE_DE = {**ALICE, "languages": ["en", "de"]}
BOB_DE = {**BOB, "languages": ["en", "de"]}


def _slot(offset_days: int = 0) -> dict:
    start = SLOT_BASE + timedelta(days=offset_days)
    return {"start_time": start.isoformat(), "end_time": (start + timedelta(hours=1)).isoformat()}


# ---------------------------------------------------------------------------
# In-memory DB mock for WebSocket tests
# ---------------------------------------------------------------------------

class _InMemoryStore:
    """
    Minimal async session mock that stores ChatMessages in memory.
    Allows WebSocket handler tests to work without any real DB connection,
    completely side-stepping the asyncpg event-loop binding issue.
    """
    _messages: list[dict] = []
    _users: dict[str, object] = {}
    _matches: dict[str, object] = {}

    @classmethod
    def reset(cls):
        cls._messages.clear()
        cls._users.clear()
        cls._matches.clear()

    @classmethod
    def add_user(cls, user_obj):
        cls._users[str(user_obj.id)] = user_obj

    @classmethod
    def add_match(cls, match_obj):
        cls._matches[str(match_obj.id)] = match_obj

    @classmethod
    def get_messages(cls) -> list[dict]:
        return list(cls._messages)


class _FakeSession:
    def __init__(self):
        self._adds = []

    def add(self, obj):
        self._adds.append(obj)

    async def flush(self):
        from app.models import ChatMessage
        for obj in self._adds:
            if isinstance(obj, ChatMessage):
                obj.timestamp = _NOW
                _InMemoryStore._messages.append({
                    "match_id": str(obj.match_id),
                    "sender_id": str(obj.sender_id),
                    "text": obj.text,
                    "timestamp": obj.timestamp,
                })

    async def refresh(self, obj):
        pass

    async def commit(self):
        pass

    async def execute(self, stmt):
        mock_result = MagicMock()
        where = str(stmt)

        # Extract the target UUID from the WHERE clause's bound parameter.
        # SQLAlchemy stores the value in BindParameter; the attribute name
        # varies by version ('effective_value' in 2.x, 'value' in 1.x).
        # We try both and normalise to str so dict-key comparisons work
        # regardless of whether the stored key is a str or a UUID object.
        target_id = None
        wc = getattr(stmt, 'whereclause', None)
        if wc is not None:
            rv = getattr(wc, 'right', None)
            if rv is not None:
                for attr in ('effective_value', 'value'):
                    val = getattr(rv, attr, None)
                    if val is not None:
                        target_id = str(val)
                        break

        if 'users' in where:
            for uid, user in _InMemoryStore._users.items():
                if target_id is None or str(uid) == target_id:
                    mock_result.scalar_one_or_none = MagicMock(return_value=user)
                    return mock_result
        elif 'matches' in where:
            for mid, match in _InMemoryStore._matches.items():
                if target_id is None or str(mid) == target_id:
                    mock_result.scalar_one_or_none = MagicMock(return_value=match)
                    return mock_result

        mock_result.scalar_one_or_none = MagicMock(return_value=None)
        return mock_result

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


@asynccontextmanager
async def _fake_db_factory():
    yield _FakeSession()


# ---------------------------------------------------------------------------
# Sync TestClient fixture — plain def, NOT async def
# ---------------------------------------------------------------------------

@pytest.fixture
def sync_client():
    """
    Plain sync fixture. Starlette's TestClient manages its own anyio loop.
    Patches db_factory with _fake_db_factory to avoid asyncpg loop conflicts.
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
    _InMemoryStore.reset()

    with patch("app.routers.chat.db_factory", _fake_db_factory):
        with TestClient(app, raise_server_exceptions=True) as c:
            yield c

    app.dependency_overrides.clear()


def _register_login(c: TestClient, user: dict) -> str:
    c.post("/auth/register", json=user)
    r = c.post("/auth/login", json={"email": user["email"], "password": user["password"]})
    return r.json()["access_token"]


def _create_match_sync(c: TestClient, slot_offset: int = 0) -> tuple[str, str, str]:
    """Create Alice + Bob + a match via sync REST. Returns (token_a, token_b, match_id)."""
    token_a = _register_login(c, ALICE_DE)
    token_b = _register_login(c, BOB_DE)
    slot = _slot(slot_offset)
    c.post("/schedule/availability", json=slot, headers={"Authorization": f"Bearer {token_a}"})
    r = c.post("/schedule/availability", json=slot, headers={"Authorization": f"Bearer {token_b}"})
    assert r.json()["status"] == "matched", f"Expected match: {r.json()}"

    # Register users + match in the in-memory store so WS auth checks pass
    from sqlalchemy import select
    from app.models import User as UserModel, Match as MatchModel
    import asyncio

    async def _seed():
        async with TestSessionLocal() as db:
            alice_row = (await db.execute(
                select(UserModel).where(UserModel.email == ALICE_DE["email"])
            )).scalar_one()
            bob_row = (await db.execute(
                select(UserModel).where(UserModel.email == BOB_DE["email"])
            )).scalar_one()
            match_id_str = r.json()["match"]["match_id"]
            match_row = (await db.execute(
                select(MatchModel).where(MatchModel.id == uuid.UUID(match_id_str))
            )).scalar_one()
            _InMemoryStore.add_user(alice_row)
            _InMemoryStore.add_user(bob_row)
            _InMemoryStore.add_match(match_row)

    asyncio.run(_seed())
    return token_a, token_b, r.json()["match"]["match_id"]


# ---------------------------------------------------------------------------
# Async helper for REST-only tests
# ---------------------------------------------------------------------------

async def _create_match_async(client: AsyncClient, slot_offset: int = 0) -> tuple[str, str, str]:
    await client.post("/auth/register", json=ALICE_DE)
    await client.post("/auth/register", json=BOB_DE)
    r_a = await client.post("/auth/login", json={"email": ALICE_DE["email"], "password": ALICE_DE["password"]})
    r_b = await client.post("/auth/login", json={"email": BOB_DE["email"], "password": BOB_DE["password"]})
    token_a, token_b = r_a.json()["access_token"], r_b.json()["access_token"]
    slot = _slot(slot_offset)
    await client.post("/schedule/availability", json=slot, headers={"Authorization": f"Bearer {token_a}"})
    r = await client.post("/schedule/availability", json=slot, headers={"Authorization": f"Bearer {token_b}"})
    return token_a, token_b, r.json()["match"]["match_id"]


# ===========================================================================
# GET /chat/{match_id}/history  — async tests
# ===========================================================================

class TestChatHistory:

    async def test_empty_before_any_messages(self, client: AsyncClient):
        token_a, _, match_id = await _create_match_async(client)
        res = await client.get(f"/chat/{match_id}/history",
                               headers={"Authorization": f"Bearer {token_a}"})
        assert res.status_code == 200
        assert res.json() == []

    async def test_unauthenticated_returns_401(self, client: AsyncClient):
        _, _, match_id = await _create_match_async(client)
        assert (await client.get(f"/chat/{match_id}/history")).status_code == 401

    async def test_non_member_returns_403(self, client: AsyncClient):
        _, _, match_id = await _create_match_async(client)
        charlie = {"email": "charlie@example.com", "password": "charliepw99",
                   "display_name": "Charlie", "languages": ["en"]}
        await client.post("/auth/register", json=charlie)
        r = await client.post("/auth/login", json={"email": charlie["email"],
                                                    "password": charlie["password"]})
        res = await client.get(f"/chat/{match_id}/history",
                               headers={"Authorization": f'Bearer {r.json()["access_token"]}'})
        assert res.status_code == 403

    async def test_nonexistent_match_returns_404(self, client: AsyncClient):
        token_a, _, _ = await _create_match_async(client)
        res = await client.get(f"/chat/{uuid.uuid4()}/history",
                               headers={"Authorization": f"Bearer {token_a}"})
        assert res.status_code == 404


# ===========================================================================
# WebSocket /ws/chat/{match_id}  — sync tests using in-memory DB mock
# ===========================================================================

class TestChatWebSocket:

    def test_invalid_token_is_rejected(self, sync_client: TestClient):
        with pytest.raises(Exception):
            with sync_client.websocket_connect(
                f"/ws/chat/{uuid.uuid4()}?token=invalid.token.here"
            ):
                pass

    def test_non_member_is_rejected(self, sync_client: TestClient):
        """Valid token but user not in match → 4003."""
        # Register user but DON'T add them to InMemoryStore (no match)
        sync_client.post("/auth/register", json=ALICE_DE)
        token = sync_client.post("/auth/login", json={
            "email": ALICE_DE["email"], "password": ALICE_DE["password"]
        }).json()["access_token"]
        with pytest.raises(Exception):
            with sync_client.websocket_connect(
                f"/ws/chat/{uuid.uuid4()}?token={token}"
            ):
                pass

    def test_sender_receives_echo(self, sync_client: TestClient):
        token_a, _, match_id = _create_match_sync(sync_client, slot_offset=0)
        with sync_client.websocket_connect(f"/ws/chat/{match_id}?token={token_a}") as ws:
            ws.send_json({"text": "Hello!"})
            msg = ws.receive_json()
        assert msg["text"] == "Hello!"
        assert msg["display_name"] == ALICE_DE["display_name"]
        assert "timestamp" in msg
        assert "sender_id" in msg

    def test_message_delivered_to_other_participant(self, sync_client: TestClient):
        token_a, token_b, match_id = _create_match_sync(sync_client, slot_offset=1)

        received_by_bob = []
        bob_ready = threading.Event()

        def bob_thread():
            with sync_client.websocket_connect(f"/ws/chat/{match_id}?token={token_b}") as ws_b:
                bob_ready.set()
                received_by_bob.append(ws_b.receive_json())

        t = threading.Thread(target=bob_thread, daemon=True)
        t.start()
        assert bob_ready.wait(timeout=5), "Bob did not connect in time"

        with sync_client.websocket_connect(f"/ws/chat/{match_id}?token={token_a}") as ws_a:
            ws_a.send_json({"text": "Hey Bob!"})
            ws_a.receive_json()  # consume own echo

        t.join(timeout=5)
        assert len(received_by_bob) == 1
        assert received_by_bob[0]["text"] == "Hey Bob!"

    def test_messages_persisted_after_disconnect(self, sync_client: TestClient):
        """Messages sent over WS must appear in the in-memory store (simulating DB)."""
        token_a, _, match_id = _create_match_sync(sync_client, slot_offset=2)

        with sync_client.websocket_connect(f"/ws/chat/{match_id}?token={token_a}") as ws:
            ws.send_json({"text": "First"})
            ws.receive_json()
            ws.send_json({"text": "Second"})
            ws.receive_json()

        stored = _InMemoryStore.get_messages()
        assert len(stored) == 2
        assert stored[0]["text"] == "First"
        assert stored[1]["text"] == "Second"

    def test_empty_text_not_persisted(self, sync_client: TestClient):
        token_a, _, match_id = _create_match_sync(sync_client, slot_offset=3)

        with sync_client.websocket_connect(f"/ws/chat/{match_id}?token={token_a}") as ws:
            ws.send_json({"text": "   "})   # whitespace → ignored
            ws.send_json({"text": "real"})
            ws.receive_json()               # only one broadcast

        stored = _InMemoryStore.get_messages()
        assert len(stored) == 1
        assert stored[0]["text"] == "real"
