"""
Integration tests for /schedule endpoints.

New matching model:
- Users submit time RANGES (start_time, end_time)
- A match is created when ranges overlap by ≥ 15 minutes AND users share a language
- Max 1 active match per user per calendar day
- Past submissions are rejected (400)
- Matches can be cancelled >60 min before scheduled_time
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient

from tests.conftest import ALICE, BOB, TestSessionLocal, login_user, register_user

# All slots are safely in the future
NOW   = datetime.now(timezone.utc)
DAY1  = NOW + timedelta(days=1)   # tomorrow
DAY2  = NOW + timedelta(days=2)


def rng(start: datetime, hours: float = 2.0) -> dict:
    """Build an availability range payload."""
    return {
        "start_time": start.isoformat(),
        "end_time": (start + timedelta(hours=hours)).isoformat(),
    }


async def register_and_login(client: AsyncClient, user: dict) -> str:
    await client.post("/auth/register", json=user)
    token, _ = await login_user(client, user)
    return token


# ---------------------------------------------------------------------------
# POST /schedule/availability
# ---------------------------------------------------------------------------

class TestCreateAvailability:

    async def test_first_submission_is_pending(self, client: AsyncClient):
        token = await register_and_login(client, ALICE)
        res = await client.post(
            "/schedule/availability", json=rng(DAY1),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 201
        data = res.json()
        assert data["status"] == "pending"
        assert data["match"] is None
        assert data["start_time"] is not None
        assert data["end_time"] is not None

    async def test_overlapping_ranges_same_language_creates_match(self, client: AsyncClient):
        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)

        # Alice: 14:00-16:00, Bob: 15:00-18:00 → overlap 15:00-16:00
        start = DAY1.replace(hour=14, minute=0, second=0, microsecond=0)
        r1 = await client.post(
            "/schedule/availability", json=rng(start, hours=2),
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert r1.json()["status"] == "pending"

        start_b = start + timedelta(hours=1)  # 15:00
        r2 = await client.post(
            "/schedule/availability", json=rng(start_b, hours=3),
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert r2.status_code == 201
        data = r2.json()
        assert data["status"] == "matched"
        m = data["match"]
        assert m["partner_display_name"] == ALICE["display_name"]
        assert "room_id" in m
        assert "match_id" in m
        assert "partner_id" in m
        assert "cancel_before" in m
        # scheduled_time should be at 15:00 (overlap start), rounded to 15-min boundary
        sched = datetime.fromisoformat(m["scheduled_time"])
        assert sched.minute % 15 == 0

    async def test_no_overlap_no_match(self, client: AsyncClient):
        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)

        # Alice: 10:00-12:00, Bob: 14:00-16:00 — no overlap
        day = DAY1.replace(hour=10, minute=0, second=0, microsecond=0)
        await client.post(
            "/schedule/availability", json=rng(day, hours=2),
            headers={"Authorization": f"Bearer {token_a}"},
        )
        r2 = await client.post(
            "/schedule/availability",
            json=rng(day + timedelta(hours=4), hours=2),
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert r2.json()["status"] == "pending"

    async def test_overlap_less_than_15_min_no_match(self, client: AsyncClient):
        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)

        # Alice: 10:00-10:10, Bob: 10:05-12:00 — only 5 min overlap
        base = DAY1.replace(hour=10, minute=0, second=0, microsecond=0)
        await client.post(
            "/schedule/availability",
            json={"start_time": base.isoformat(), "end_time": (base + timedelta(minutes=10)).isoformat()},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        r2 = await client.post(
            "/schedule/availability",
            json={"start_time": (base + timedelta(minutes=5)).isoformat(),
                  "end_time": (base + timedelta(hours=2)).isoformat()},
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert r2.json()["status"] == "pending"

    async def test_no_shared_language_no_match(self, client: AsyncClient):
        alice_de_only = {**ALICE, "languages": ["de"]}
        bob_tr_only   = {**BOB,  "languages": ["tr"]}

        token_a = await register_and_login(client, alice_de_only)
        token_b = await register_and_login(client, bob_tr_only)

        base = DAY1.replace(hour=10, minute=0, second=0, microsecond=0)
        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_a}"})
        r2 = await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_b}"})
        assert r2.json()["status"] == "pending"

    async def test_shared_language_in_list_creates_match(self, client: AsyncClient):
        """Alice speaks [de, tr], Bob speaks [en, tr] — share TR."""
        alice = {**ALICE, "languages": ["de", "tr"]}
        bob   = {**BOB,   "languages": ["en", "tr"]}
        token_a = await register_and_login(client, alice)
        token_b = await register_and_login(client, bob)

        base = DAY1.replace(hour=10, minute=0, second=0, microsecond=0)
        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_a}"})
        r2 = await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_b}"})
        assert r2.json()["status"] == "matched"

    async def test_past_start_time_rejected(self, client: AsyncClient):
        token = await register_and_login(client, ALICE)
        past = NOW - timedelta(hours=1)
        res = await client.post(
            "/schedule/availability",
            json={"start_time": past.isoformat(), "end_time": (past + timedelta(hours=1)).isoformat()},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 400
        assert "past" in res.json()["detail"].lower()

    async def test_more_than_7_days_ahead_rejected(self, client: AsyncClient):
        token = await register_and_login(client, ALICE)
        far = NOW + timedelta(days=8)
        res = await client.post(
            "/schedule/availability",
            json={"start_time": far.isoformat(), "end_time": (far + timedelta(hours=1)).isoformat()},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 400

    async def test_range_less_than_15_min_rejected(self, client: AsyncClient):
        token = await register_and_login(client, ALICE)
        base = DAY1.replace(hour=10, minute=0, second=0, microsecond=0)
        res = await client.post(
            "/schedule/availability",
            json={"start_time": base.isoformat(), "end_time": (base + timedelta(minutes=10)).isoformat()},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 400

    async def test_max_one_match_per_day(self, client: AsyncClient):
        """User cannot get a second match on a day where they already have one."""
        CHARLIE = {
            "email": "charlie@example.com",
            "password": "charliepass99",
            "display_name": "Charlie",
            "languages": ["en"],
        }
        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)
        token_c = await register_and_login(client, CHARLIE)

        base = DAY1.replace(hour=10, minute=0, second=0, microsecond=0)

        # Alice and Bob match
        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_a}"})
        r_b = await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_b}"})
        assert r_b.json()["status"] == "matched"

        # Alice tries to add another slot on the same day → should be rejected (already has match)
        res = await client.post(
            "/schedule/availability",
            json=rng(base + timedelta(hours=3)),
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert res.status_code == 409

    async def test_unauthenticated_returns_401(self, client: AsyncClient):
        res = await client.post("/schedule/availability", json=rng(DAY1))
        assert res.status_code == 401


# ---------------------------------------------------------------------------
# GET /schedule/pending
# ---------------------------------------------------------------------------

class TestGetPending:

    async def test_pending_includes_start_end_time(self, client: AsyncClient):
        token = await register_and_login(client, ALICE)
        base = DAY1.replace(hour=10, minute=0, second=0, microsecond=0)
        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token}"})

        res = await client.get("/schedule/pending", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 200
        slots = res.json()
        assert len(slots) == 1
        assert slots[0]["start_time"] is not None
        assert slots[0]["end_time"] is not None
        assert slots[0]["status"] == "pending"

    async def test_matched_slot_not_in_pending(self, client: AsyncClient):
        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)
        base = DAY1.replace(hour=10, minute=0, second=0, microsecond=0)

        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_a}"})
        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_b}"})

        res = await client.get("/schedule/pending", headers={"Authorization": f"Bearer {token_a}"})
        assert res.json() == []


# ---------------------------------------------------------------------------
# DELETE /schedule/availability/{id}
# ---------------------------------------------------------------------------

class TestCancelAvailability:

    async def test_cancel_pending_slot(self, client: AsyncClient):
        token = await register_and_login(client, ALICE)
        base = DAY1.replace(hour=10, minute=0, second=0, microsecond=0)
        r = await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token}"})
        slot_id = r.json()["id"]

        res = await client.delete(f"/schedule/availability/{slot_id}", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 204

        # Verify removed
        res2 = await client.get("/schedule/pending", headers={"Authorization": f"Bearer {token}"})
        assert res2.json() == []

    async def test_cannot_cancel_other_users_slot(self, client: AsyncClient):
        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)
        base = DAY1.replace(hour=10, minute=0, second=0, microsecond=0)
        r = await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_a}"})
        slot_id = r.json()["id"]
        res = await client.delete(f"/schedule/availability/{slot_id}", headers={"Authorization": f"Bearer {token_b}"})
        assert res.status_code == 403


# ---------------------------------------------------------------------------
# DELETE /schedule/match/{match_id}
# ---------------------------------------------------------------------------

class TestCancelMatch:

    async def _create_match(self, client, base):
        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)
        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_a}"})
        r2 = await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_b}"})
        match_id = r2.json()["match"]["match_id"]
        return token_a, token_b, match_id

    async def test_cancel_match_within_cutoff_succeeds(self, client: AsyncClient):
        # Use a slot 3 hours ahead — well within the 60-min cancellation window
        base = NOW + timedelta(hours=3)
        base = base.replace(minute=0, second=0, microsecond=0)
        token_a, _, match_id = await self._create_match(client, base)
        res = await client.request("DELETE", f"/schedule/match/{match_id}", headers={"Authorization": f"Bearer {token_a}"}, json={"reason": "Test cancellation"})
        assert res.status_code == 204

    async def test_cancel_clears_availabilities_for_that_day(self, client: AsyncClient):
        """After cancel, both users' availabilities for that day should be gone."""
        base = (NOW + timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
        token_a, token_b, match_id = await self._create_match(client, base)

        await client.request("DELETE", f"/schedule/match/{match_id}", headers={"Authorization": f"Bearer {token_a}"}, json={"reason": "Test cancellation"})

        pend_a = await client.get("/schedule/pending", headers={"Authorization": f"Bearer {token_a}"})
        pend_b = await client.get("/schedule/pending", headers={"Authorization": f"Bearer {token_b}"})
        # Canceller (a) loses their availability; partner (b) gets theirs restored
        assert pend_a.json() == []
        assert len(pend_b.json()) == 1  # restored to pending

    async def test_cancel_too_close_to_scheduled_time_fails(self, client: AsyncClient):
        """Matches within 60 minutes cannot be cancelled.
        Insert a Match directly with scheduled_time = now+30min
        to bypass the schedule API future-time constraint."""
        import uuid as _uuid
        from sqlalchemy import select as _select
        from app.models import Match as MatchModel, User as UserModel

        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)

        async with TestSessionLocal() as db:
            alice_u = (await db.execute(
                _select(UserModel).where(UserModel.email == ALICE["email"])
            )).scalar_one()
            bob_u = (await db.execute(
                _select(UserModel).where(UserModel.email == BOB["email"])
            )).scalar_one()

            soon = NOW + timedelta(minutes=30)
            m = MatchModel(
                user1_id=alice_u.id, user2_id=bob_u.id,
                scheduled_time=soon, room_id=_uuid.uuid4(),
            )
            db.add(m)
            await db.commit()
            await db.refresh(m)
            match_id = str(m.id)

        res = await client.request("DELETE", f"/schedule/match/{match_id}", headers={"Authorization": f"Bearer {token_a}"}, json={"reason": "Test cancellation"})
        assert res.status_code == 409
        assert "60" in res.json()["detail"]

    async def test_cancel_non_member_returns_403(self, client: AsyncClient):
        base = (NOW + timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
        CHARLIE = {"email": "charlie@example.com", "password": "charliepass99",
                   "display_name": "Charlie", "languages": ["en"]}
        token_a, _, match_id = await self._create_match(client, base)
        token_c = await register_and_login(client, CHARLIE)
        res = await client.request("DELETE", f"/schedule/match/{match_id}", headers={"Authorization": f"Bearer {token_c}"}, json={"reason": "Test cancellation"})
        assert res.status_code == 403


# ---------------------------------------------------------------------------
# GET /schedule/matches
# ---------------------------------------------------------------------------

class TestGetMatches:

    async def test_get_matches_returns_match_info(self, client: AsyncClient):
        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)
        base = DAY1.replace(hour=10, minute=0, second=0, microsecond=0)
        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_a}"})
        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_b}"})

        res = await client.get("/schedule/matches", headers={"Authorization": f"Bearer {token_a}"})
        assert res.status_code == 200
        matches = res.json()
        assert len(matches) == 1
        m = matches[0]
        assert m["partner_display_name"] == BOB["display_name"]
        assert m["status"] == "matched"
        assert "partner_id" in m
        assert "cancel_before" in m


# ---------------------------------------------------------------------------
# New functionality: overlap guard, cancel reason, restore, cancelled_count
# ---------------------------------------------------------------------------

class TestOverlapGuard:

    async def test_overlapping_pending_slot_rejected(self, client: AsyncClient):
        """Second availability that overlaps the first should return 409."""
        token_a = await register_and_login(client, ALICE)
        base = DAY1.replace(hour=10, minute=0, second=0, microsecond=0)
        # First slot: 10:00–12:00
        r1 = await client.post(
            "/schedule/availability",
            json={"start_time": base.isoformat(), "end_time": (base + timedelta(hours=2)).isoformat()},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert r1.status_code == 201

        # Overlapping slot: 11:00–13:00 → must be rejected
        r2 = await client.post(
            "/schedule/availability",
            json={"start_time": (base + timedelta(hours=1)).isoformat(),
                  "end_time":   (base + timedelta(hours=3)).isoformat()},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert r2.status_code == 409
        assert "overlap" in r2.json()["detail"].lower()

    async def test_non_overlapping_slots_same_day_rejected_after_match(self, client: AsyncClient):
        """A user who already has a match on a day cannot add another slot that day."""
        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)
        base = DAY1.replace(hour=10, minute=0, second=0, microsecond=0)
        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_a}"})
        r = await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_b}"})
        assert r.json()["status"] == "matched"

        # Now try adding a non-overlapping slot later the same day
        later = base.replace(hour=18)
        r2 = await client.post(
            "/schedule/availability",
            json={"start_time": later.isoformat(), "end_time": (later + timedelta(hours=2)).isoformat()},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert r2.status_code == 409



class TestCancelReason:
    """Tests for cancel-with-reason, counter increment, and availability restore."""

    async def _create_match(self, client, base):
        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)
        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_a}"})
        r2 = await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_b}"})
        match_id = r2.json()["match"]["match_id"]
        return token_a, token_b, match_id

    async def _cancel(self, client, match_id, token, reason="Test reason"):
        return await client.request(
            "DELETE", f"/schedule/match/{match_id}",
            headers={"Authorization": f"Bearer {token}"},
            json={"reason": reason},
        )

    async def test_cancel_without_reason_rejected(self, client: AsyncClient):
        """DELETE /schedule/match without body → 422."""
        base = (NOW + timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
        token_a, _, match_id = await self._create_match(client, base)
        # httpx .delete() sends no body → FastAPI requires CancelMatchRequest → 422
        res = await client.delete(
            f"/schedule/match/{match_id}",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert res.status_code == 422

    async def test_cancel_with_empty_reason_rejected(self, client: AsyncClient):
        """Reason must not be blank."""
        base = (NOW + timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
        token_a, _, match_id = await self._create_match(client, base)
        res = await self._cancel(client, match_id, token_a, reason="   ")
        assert res.status_code == 422

    async def test_reason_too_long_rejected(self, client: AsyncClient):
        """Reason exceeding 500 chars → 422."""
        base = (NOW + timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
        token_a, _, match_id = await self._create_match(client, base)
        res = await self._cancel(client, match_id, token_a, reason="x" * 501)
        assert res.status_code == 422

    async def test_cancel_succeeds_with_reason(self, client: AsyncClient):
        """Valid cancel with reason returns 204."""
        base = (NOW + timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
        token_a, _, match_id = await self._create_match(client, base)
        res = await self._cancel(client, match_id, token_a)
        assert res.status_code == 204

    async def test_cancel_reason_visible_in_matches(self, client: AsyncClient):
        """The cancel reason appears in GET /schedule/matches for both parties."""
        base = (NOW + timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
        token_a, token_b, match_id = await self._create_match(client, base)

        reason = "Something urgent came up, sorry!"
        await self._cancel(client, match_id, token_a, reason=reason)

        r_a = await client.get("/schedule/matches", headers={"Authorization": f"Bearer {token_a}"})
        m_a = next(m for m in r_a.json() if m["match_id"] == match_id)
        assert m_a["status"] == "cancelled"
        assert m_a["cancel_reason"] == reason
        assert m_a["cancelled_by_me"] is True

        r_b = await client.get("/schedule/matches", headers={"Authorization": f"Bearer {token_b}"})
        m_b = next(m for m in r_b.json() if m["match_id"] == match_id)
        assert m_b["status"] == "cancelled"
        assert m_b["cancel_reason"] == reason
        assert m_b["cancelled_by_me"] is False

    async def test_cancel_increments_cancelled_count(self, client: AsyncClient):
        """Canceller's cancelled_count goes up by 1; partner's does not."""
        base = (NOW + timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
        token_a, token_b, match_id = await self._create_match(client, base)
        await self._cancel(client, match_id, token_a, reason="My bad")

        me_a = (await client.get("/auth/me", headers={"Authorization": f"Bearer {token_a}"})).json()
        me_b = (await client.get("/auth/me", headers={"Authorization": f"Bearer {token_b}"})).json()
        assert me_a["cancelled_count"] == 1
        assert me_b["cancelled_count"] == 0

    async def test_cancel_restores_partner_availability(self, client: AsyncClient):
        """Partner's availability is restored to pending; canceller's is gone."""
        base = (NOW + timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
        token_a, token_b, match_id = await self._create_match(client, base)
        res = await self._cancel(client, match_id, token_a, reason="Sorry, can't make it")
        assert res.status_code == 204

        pend_a = await client.get("/schedule/pending", headers={"Authorization": f"Bearer {token_a}"})
        pend_b = await client.get("/schedule/pending", headers={"Authorization": f"Bearer {token_b}"})
        assert pend_a.json() == []        # canceller loses slot
        assert len(pend_b.json()) == 1    # partner gets slot back


# ---------------------------------------------------------------------------
# iCal export
# ---------------------------------------------------------------------------

class TestICalExport:

    async def test_ical_download_returns_vcalendar(self, client: AsyncClient):
        """GET /schedule/match/{id}/ical returns a valid iCal file via Authorization header."""
        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)
        base = DAY1.replace(hour=10, minute=0, second=0, microsecond=0)
        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_a}"})
        r2 = await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_b}"})
        match_id = r2.json()["match"]["match_id"]

        # Auth via header (API clients)
        res = await client.get(f"/schedule/match/{match_id}/ical",
                               headers={"Authorization": f"Bearer {token_a}"})
        assert res.status_code == 200
        assert "text/calendar" in res.headers["content-type"]
        body = res.text
        assert "BEGIN:VCALENDAR" in body
        assert "BEGIN:VEVENT" in body
        assert "DTSTART" in body
        assert "DTEND" in body
        assert "Alice" in body or "Bob" in body

    async def test_ical_download_via_query_token(self, client: AsyncClient):
        """GET /schedule/match/{id}/ical?token=... works for direct browser links."""
        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)
        base = DAY1.replace(hour=10, minute=30, second=0, microsecond=0)
        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_a}"})
        r2 = await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_b}"})
        match_id = r2.json()["match"]["match_id"]

        # Auth via ?token= query param (browser <a href> link, no custom headers)
        res = await client.get(f"/schedule/match/{match_id}/ical?token={token_a}")
        assert res.status_code == 200
        assert "text/calendar" in res.headers["content-type"]
        assert "BEGIN:VCALENDAR" in res.text

    async def test_ical_no_token_returns_401(self, client: AsyncClient):
        """GET /schedule/match/{id}/ical without any auth returns 401."""
        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)
        base = DAY1.replace(hour=11, minute=0, second=0, microsecond=0)
        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_a}"})
        r2 = await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_b}"})
        match_id = r2.json()["match"]["match_id"]

        res = await client.get(f"/schedule/match/{match_id}/ical")
        assert res.status_code == 401

    async def test_ical_forbidden_for_non_member(self, client: AsyncClient):
        """Non-member cannot download iCal."""
        token_a = await register_and_login(client, ALICE)
        token_b = await register_and_login(client, BOB)
        CHARLIE = {"email": "charlie2@example.com", "password": "charliepass99",
                   "display_name": "Charlie", "languages": ["en"]}
        token_c = await register_and_login(client, CHARLIE)
        base = DAY1.replace(hour=14, minute=0, second=0, microsecond=0)
        await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_a}"})
        r2 = await client.post("/schedule/availability", json=rng(base), headers={"Authorization": f"Bearer {token_b}"})
        match_id = r2.json()["match"]["match_id"]

        res = await client.get(f"/schedule/match/{match_id}/ical",
                               headers={"Authorization": f"Bearer {token_c}"})
        assert res.status_code == 403


# ---------------------------------------------------------------------------
# /config endpoint
# ---------------------------------------------------------------------------

class TestConfig:

    async def test_config_returns_min_advance_hours(self, client: AsyncClient):
        """/config is public and returns min_advance_hours."""
        res = await client.get("/config")
        assert res.status_code == 200
        data = res.json()
        assert "min_advance_hours" in data
        assert "call_duration_minutes" in data
        assert data["call_duration_minutes"] == 15
        # In test env MIN_ADVANCE_HOURS=0
        assert data["min_advance_hours"] == 0.0
