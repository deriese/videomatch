"""
APScheduler with PostgreSQL persistence.

Jobs are stored in `apscheduler_jobs` via SQLAlchemyJobStore.
On FastAPI restart, pending jobs are automatically re-queued.

AsyncSessionLocal is imported at module level so it can be patched in tests.
"""
import asyncio
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone

from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.config import settings
from app.database import AsyncSessionLocal  # module-level — patchable in tests

log = logging.getLogger(__name__)

scheduler = AsyncIOScheduler(
    jobstores={
        "default": SQLAlchemyJobStore(url=settings.database_url_sync)
    },
    job_defaults={
        "coalesce": True,
        "max_instances": 1,
        "misfire_grace_time": 300,
    },
)


# ---------------------------------------------------------------------------
# Internal push helper
# ---------------------------------------------------------------------------

def _send_push_sync(endpoint: str, p256dh: str, auth: str, title: str, body: str) -> None:
    """Synchronous pywebpush call — run via asyncio.to_thread."""
    from pywebpush import webpush, WebPushException
    try:
        webpush(
            subscription_info={"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}},
            data=json.dumps({"title": title, "body": body}),
            vapid_private_key=settings.vapid_private_key,
            vapid_claims={"sub": settings.vapid_mailto},
        )
        log.info("Push sent to endpoint=%s…", endpoint[:40])
    except WebPushException as e:
        log.warning("Push failed (endpoint=%s…): %s", endpoint[:40], e)
        raise


async def _send_push_to_user(user_id: uuid.UUID, title: str, body: str) -> None:
    """Send a push notification to all subscriptions of a user."""
    if not settings.push_enabled:
        log.debug("VAPID not configured — skipping push for user_id=%s", user_id)
        return

    from sqlalchemy import select
    from app.models import PushSubscription

    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(PushSubscription).where(PushSubscription.user_id == user_id)
        )
        subscriptions = result.scalars().all()

    stale_ids = []
    for sub in subscriptions:
        try:
            await asyncio.to_thread(
                _send_push_sync, sub.endpoint, sub.p256dh, sub.auth, title, body
            )
        except Exception as e:
            if "410" in str(e):
                stale_ids.append(sub.id)

    if stale_ids:
        from sqlalchemy import select
        from app.models import PushSubscription
        async with AsyncSessionLocal() as db:
            for sid in stale_ids:
                result = await db.execute(
                    select(PushSubscription).where(PushSubscription.id == sid)
                )
                stale = result.scalar_one_or_none()
                if stale:
                    await db.delete(stale)
            await db.commit()


# ---------------------------------------------------------------------------
# Job: Reminder 15 min before call
# ---------------------------------------------------------------------------

async def remind_users(match_id: str) -> None:
    from sqlalchemy import select
    from app.models import Match, User

    async with AsyncSessionLocal() as db:
        result = await db.execute(select(Match).where(Match.id == uuid.UUID(match_id)))
        match = result.scalar_one_or_none()
        if match is None:
            log.warning("remind_users: match_id=%s not found", match_id)
            return
        u1 = (await db.execute(select(User).where(User.id == match.user1_id))).scalar_one()
        u2 = (await db.execute(select(User).where(User.id == match.user2_id))).scalar_one()

    scheduled_str = match.scheduled_time.strftime("%H:%M")
    for user in (u1, u2):
        await _send_push_to_user(
            user.id,
            title="Your call starts in 15 minutes",
            body=f"Your 1:1 call is scheduled at {scheduled_str}. Get ready!",
        )
    log.info("remind_users completed for match_id=%s", match_id)


# ---------------------------------------------------------------------------
# Job: No-show check 20 min after scheduled start (15 min call + 5 min grace)
#
# If match.status is still 'matched' after 20 minutes nobody joined at all.
# If match.status is 'joined' at least one user connected — we mark it
# completed rather than no_show (partial attendance is still a call).
# Either way we send a push to users who ended up with no_show status.
# ---------------------------------------------------------------------------

async def check_no_show(match_id: str) -> None:
    from sqlalchemy import select
    from app.models import Match, MatchStatus, User

    async with AsyncSessionLocal() as db:
        result = await db.execute(select(Match).where(Match.id == uuid.UUID(match_id)))
        match = result.scalar_one_or_none()
        if match is None:
            log.info("check_no_show: match_id=%s not found (deleted?)", match_id)
            return

        if match.status == MatchStatus.matched:
            # Nobody joined at all
            match.status = MatchStatus.no_show
            await db.commit()
            log.info("check_no_show: match_id=%s → no_show (nobody joined)", match_id)

            for user_id in (match.user1_id, match.user2_id):
                await _send_push_to_user(
                    user_id,
                    title="Call missed",
                    body="Neither you nor your partner joined the call.",
                )

        elif match.status == MatchStatus.joined:
            # At least one user joined — mark as completed and increment attended_count
            match.status = MatchStatus.completed
            for uid in (match.user1_id, match.user2_id):
                u = (await db.execute(select(User).where(User.id == uid))).scalar_one_or_none()
                if u:
                    u.attended_count += 1
            await db.commit()
            log.info("check_no_show: match_id=%s → completed (attended_count incremented)", match_id)

        else:
            log.debug(
                "check_no_show: match_id=%s already in terminal status=%s",
                match_id, match.status,
            )


# ---------------------------------------------------------------------------
# Scheduling helper — called from schedule router on match creation
# ---------------------------------------------------------------------------

def schedule_match_jobs(match_id: uuid.UUID, scheduled_time: datetime) -> None:
    match_id_str = str(match_id)
    now = datetime.now(timezone.utc)
    reminder_time = scheduled_time - timedelta(minutes=15)
    noshow_time = scheduled_time + timedelta(minutes=20)  # 15 min call + 5 min grace

    if reminder_time > now:
        scheduler.add_job(
            remind_users, trigger="date", run_date=reminder_time,
            args=[match_id_str], id=f"remind_{match_id_str}", replace_existing=True,
        )

    scheduler.add_job(
        check_no_show, trigger="date", run_date=noshow_time,
        args=[match_id_str], id=f"noshow_{match_id_str}", replace_existing=True,
    )
    log.info(
        "Scheduled jobs for match_id=%s: reminder@%s no-show@%s",
        match_id_str, reminder_time, noshow_time,
    )


# ---------------------------------------------------------------------------
# Job: Nightly cleanup — expire stale pending slots and purge old refresh tokens
# ---------------------------------------------------------------------------

async def expire_stale_slots() -> None:
    """
    Delete pending availability slots whose end_time is in the past.
    Also purge expired / revoked refresh tokens older than 7 days.
    Runs daily via an interval trigger registered at scheduler startup.
    """
    from sqlalchemy import delete
    from app.models import Availability, AvailabilityStatus, RefreshToken

    now = datetime.now(timezone.utc)
    cutoff_rt = now - timedelta(days=7)

    async with AsyncSessionLocal() as db:
        # Expired pending slots
        result = await db.execute(
            delete(Availability).where(
                Availability.status == AvailabilityStatus.pending,
                Availability.end_time < now,
            ).returning(Availability.id)
        )
        deleted_slots = len(result.fetchall())

        # Old / revoked refresh tokens
        result2 = await db.execute(
            delete(RefreshToken).where(
                (RefreshToken.expires_at < now) | (
                    (RefreshToken.revoked == True) & (RefreshToken.created_at < cutoff_rt)
                )
            ).returning(RefreshToken.jti)
        )
        deleted_tokens = len(result2.fetchall())

        await db.commit()

    log.info(
        "expire_stale_slots: removed %d expired availability slots, %d stale refresh tokens",
        deleted_slots, deleted_tokens,
    )


def schedule_nightly_cleanup() -> None:
    """Register the daily cleanup job (idempotent — replace_existing=True)."""
    scheduler.add_job(
        expire_stale_slots,
        trigger="interval",
        hours=24,
        id="nightly_cleanup",
        replace_existing=True,
        misfire_grace_time=3600,
    )
    log.info("Registered nightly_cleanup job")
