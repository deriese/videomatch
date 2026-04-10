"""
Tests for the check_no_show APScheduler job.

check_no_show is async def and uses module-level AsyncSessionLocal (same
pattern as remind_users). All tests mock the DB session to avoid
asyncpg event-loop conflicts.
"""
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models import MatchStatus


class TestCheckNoShow:

    async def test_nobody_joined_sets_no_show(self):
        """match.status == 'matched' (nobody joined) → set to 'no_show'."""
        from app.scheduler import check_no_show

        match_id = uuid.uuid4()
        mock_match = MagicMock()
        mock_match.id = match_id
        mock_match.status = MatchStatus.matched
        mock_match.user1_id = uuid.uuid4()
        mock_match.user2_id = uuid.uuid4()

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_match

        mock_session = AsyncMock()
        mock_session.execute.return_value = mock_result
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        with patch("app.scheduler.AsyncSessionLocal", return_value=mock_session):
            with patch("app.scheduler._send_push_to_user", new_callable=AsyncMock):
                await check_no_show(str(match_id))

        assert mock_match.status == MatchStatus.no_show
        mock_session.commit.assert_awaited_once()

    async def test_at_least_one_joined_sets_completed(self):
        """match.status == 'joined' → set to 'completed' (partial attendance)."""
        from app.scheduler import check_no_show

        match_id = uuid.uuid4()
        mock_match = MagicMock()
        mock_match.id = match_id
        mock_match.status = MatchStatus.joined

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_match

        mock_session = AsyncMock()
        mock_session.execute.return_value = mock_result
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        with patch("app.scheduler.AsyncSessionLocal", return_value=mock_session):
            await check_no_show(str(match_id))

        assert mock_match.status == MatchStatus.completed
        mock_session.commit.assert_awaited_once()

    async def test_already_terminal_status_unchanged(self):
        """match already completed/no_show → no DB write."""
        from app.scheduler import check_no_show

        for terminal_status in (MatchStatus.completed, MatchStatus.no_show):
            mock_match = MagicMock()
            mock_match.status = terminal_status

            mock_result = MagicMock()
            mock_result.scalar_one_or_none.return_value = mock_match

            mock_session = AsyncMock()
            mock_session.execute.return_value = mock_result
            mock_session.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session.__aexit__ = AsyncMock(return_value=False)

            with patch("app.scheduler.AsyncSessionLocal", return_value=mock_session):
                await check_no_show(str(uuid.uuid4()))

            mock_session.commit.assert_not_awaited()
            mock_session.reset_mock()

    async def test_nonexistent_match_handled_gracefully(self):
        """Missing match_id → log and return, no exception."""
        from app.scheduler import check_no_show

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None

        mock_session = AsyncMock()
        mock_session.execute.return_value = mock_result
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        with patch("app.scheduler.AsyncSessionLocal", return_value=mock_session):
            await check_no_show(str(uuid.uuid4()))  # must not raise

    async def test_push_sent_on_no_show(self):
        """When match → no_show, push notifications are sent to both users."""
        from app.scheduler import check_no_show

        user1_id = uuid.uuid4()
        user2_id = uuid.uuid4()
        mock_match = MagicMock()
        mock_match.status = MatchStatus.matched
        mock_match.user1_id = user1_id
        mock_match.user2_id = user2_id

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_match

        mock_session = AsyncMock()
        mock_session.execute.return_value = mock_result
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        push_calls = []

        async def fake_push(uid, title, body):
            push_calls.append(uid)

        with patch("app.scheduler.AsyncSessionLocal", return_value=mock_session):
            with patch("app.scheduler._send_push_to_user", side_effect=fake_push):
                await check_no_show(str(uuid.uuid4()))

        assert len(push_calls) == 2
        assert user1_id in push_calls
        assert user2_id in push_calls
