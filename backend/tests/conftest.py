"""
Pytest fixtures for unit and integration tests.

NullPool is mandatory: asyncpg binds pooled connections to the event loop at
creation time. Tests run in a different loop than the one that created the
pool, causing "Future attached to a different loop" errors. NullPool creates
a fresh connection per session, avoiding all loop binding.
"""
from typing import AsyncGenerator

import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy.pool import NullPool
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
# Import all models so they are registered in Base.metadata before create_all
from app.models import (  # noqa: F401
    User, Availability, Match, ChatMessage, PushSubscription, RefreshToken
)

test_engine = create_async_engine(settings.database_url, poolclass=NullPool)
TestSessionLocal = async_sessionmaker(
    bind=test_engine, class_=AsyncSession, expire_on_commit=False,
)


@pytest.fixture(scope="session", autouse=True)
async def create_tables():
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest.fixture(autouse=True)
async def clean_tables():
    yield
    async with TestSessionLocal() as session:
        for table in reversed(Base.metadata.sorted_tables):
            await session.execute(table.delete())
        await session.commit()


@pytest.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


@pytest.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    async def override_get_db():
        async with TestSessionLocal() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = override_get_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Shared test data — both users speak English so they can be matched
# ---------------------------------------------------------------------------

ALICE = {
    "email": "alice@example.com",
    "password": "securepass123",
    "display_name": "Alice",
    "languages": ["en", "de"],
}

BOB = {
    "email": "bob@example.com",
    "password": "bobspassword99",
    "display_name": "Bob",
    "languages": ["en"],
}


async def register_user(client: AsyncClient, payload: dict = ALICE) -> dict:
    res = await client.post("/auth/register", json=payload)
    assert res.status_code == 201, f"Register failed: {res.text}"
    return res.json()


async def login_user(client: AsyncClient, payload: dict = ALICE) -> tuple[str, AsyncClient]:
    res = await client.post("/auth/login", json={
        "email": payload["email"], "password": payload["password"],
    })
    assert res.status_code == 200, f"Login failed: {res.text}"
    return res.json()["access_token"], client
