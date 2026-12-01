"""Usage protection: per-user and global limits on PAID operations, reserved atomically BEFORE the provider is called.

Every paid operation is one row in ``usage_events``:
  JOB (a generation job's writing calls) + IMAGE_JOB (the images that job may request), REWRITE, IMAGE_RETRY, DRAFT_DIRECT.

Atomicity: a reservation takes two transaction-scoped PostgreSQL advisory locks (global, then user: always this order, so
no deadlock), counts, and inserts, all in ONE transaction. Concurrent requests therefore serialise on the lock and cannot
both pass the same check. Advisory *transaction* locks are safe behind PgBouncer transaction pooling (session locks are not).

Billing-safe: a reservation is released ONLY when nothing was spent (a job cancelled while still QUEUED). A failed, timed-out or
interrupted call is NOT refunded, because the provider may have billed it.

Limits are counts of operations (never dollar amounts: provider prices are not hard-coded). ``-1`` = unlimited, ``0`` = none.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import demo, ratelimit
from app.core.config import settings
from app.core.exceptions import QuotaExceededError
from app.models.blog_job import ACTIVE_STATUSES, BlogGenerationJob
from app.models.usage import UsageEvent, UsageKind

SessionFactory = Callable[[], AsyncSession]
_IMAGE_KINDS = (UsageKind.IMAGE_JOB.value, UsageKind.IMAGE_RETRY.value)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def day_window(now: Optional[datetime] = None) -> tuple[datetime, datetime]:
    now = now or _now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def month_window(now: Optional[datetime] = None) -> tuple[datetime, datetime]:
    now = now or _now()
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    nxt = (start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1))
    return start, nxt


@dataclass(frozen=True)
class Limits:
    user_jobs_day: int
    user_rewrites_day: int
    user_image_retries_day: int
    global_jobs_month: int
    global_rewrites_month: int
    global_image_calls_month: int
    active_jobs_user: int
    active_jobs_global: int


def current_limits() -> Limits:
    s = settings
    return Limits(s.QUOTA_USER_JOBS_PER_DAY, s.QUOTA_USER_REWRITES_PER_DAY, s.QUOTA_USER_IMAGE_RETRIES_PER_DAY,
                  s.QUOTA_GLOBAL_JOBS_PER_MONTH, s.QUOTA_GLOBAL_REWRITES_PER_MONTH, s.QUOTA_GLOBAL_IMAGE_CALLS_PER_MONTH,
                  s.QUOTA_MAX_ACTIVE_JOBS_PER_USER, s.QUOTA_MAX_ACTIVE_JOBS_GLOBAL)


def _exceeded(scope: str, kind: str, limit: int, used: int, resets_at: Optional[datetime], message: str) -> QuotaExceededError:
    retry = max(1, int((resets_at - _now()).total_seconds())) if resets_at else None
    return QuotaExceededError(message, {"scope": scope, "kind": kind, "limit": limit, "used": used,
                                        "resets_at": resets_at.isoformat() if resets_at else None, "retry_after_seconds": retry})


async def _used(db: AsyncSession, kinds: Iterable[str], since: datetime, user_id: Optional[str] = None) -> int:
    stmt = select(func.coalesce(func.sum(UsageEvent.units), 0)).where(
        UsageEvent.kind.in_(list(kinds)), UsageEvent.released_at.is_(None), UsageEvent.created_at >= since)
    if user_id is not None:
        stmt = stmt.where(UsageEvent.user_id == user_id)
    return int((await db.execute(stmt)).scalar_one())


async def _lock(db: AsyncSession, user_id: str) -> None:
    """Global lock first, then the user's: a fixed order, so concurrent reservations can never deadlock."""
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('evolutyz:quota:global', 0))"))
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"evolutyz:quota:user:{user_id}"})


def _over(limit: int, used: int, add: int) -> bool:
    return limit >= 0 and used + add > limit


async def reserve(db: AsyncSession, user_id: str, kind: UsageKind, *, units: int = 1, image_units: int = 0, ref: Optional[str] = None,
                  exempt: bool = False, ip: Optional[str] = None) -> List[UsageEvent]:
    """Check every applicable limit and ADD the reservation rows to ``db`` (the caller commits). Raises QuotaExceededError.

    ``image_units`` (JOB / DRAFT_DIRECT only) is the number of image calls the job may make."""
    if not settings.QUOTAS_ENABLED or (exempt and settings.QUOTA_EXEMPT_ADMINS):
        return []
    lim = current_limits()
    await _lock(db, user_id)
    d0, d1 = day_window()
    m0, m1 = month_window()
    events: List[UsageEvent] = []
    if kind in (UsageKind.JOB, UsageKind.DRAFT_DIRECT):
        job_kinds = (UsageKind.JOB.value, UsageKind.DRAFT_DIRECT.value)
        u = await _used(db, job_kinds, d0, user_id)
        if _over(lim.user_jobs_day, u, 1):
            raise _exceeded("user", "JOB", lim.user_jobs_day, u, d1,
                            f"You have used your {lim.user_jobs_day} article generation(s) for today. It resets at midnight UTC.")
        g = await _used(db, job_kinds, m0)
        if _over(lim.global_jobs_month, g, 1):
            raise _exceeded("global", "JOB", lim.global_jobs_month, g, m1,
                            "The Early Access review has reached its monthly generation budget. It resets next month, or an administrator can raise it.")
        if kind == UsageKind.JOB:                                # bounded concurrency: jobs that are queued or running
            mine = int((await db.execute(select(func.count()).select_from(BlogGenerationJob).where(
                BlogGenerationJob.created_by == user_id, BlogGenerationJob.status.in_(ACTIVE_STATUSES)))).scalar_one())
            if lim.active_jobs_user >= 0 and mine + 1 > lim.active_jobs_user:
                raise _exceeded("active", "JOB", lim.active_jobs_user, mine, None,
                                "You already have an article being written. Wait for it to finish before starting another.")
            allj = int((await db.execute(select(func.count()).select_from(BlogGenerationJob).where(
                BlogGenerationJob.status.in_(ACTIVE_STATUSES)))).scalar_one())
            if lim.active_jobs_global >= 0 and allj + 1 > lim.active_jobs_global:
                raise _exceeded("active", "JOB", lim.active_jobs_global, allj, None,
                                "The writing queue is full right now. Please try again in a few minutes.")
        events.append(UsageEvent(id=uuid.uuid4(), user_id=user_id, kind=kind.value, units=1, ref=ref))
        if image_units > 0:
            gi = await _used(db, _IMAGE_KINDS, m0)
            if _over(lim.global_image_calls_month, gi, image_units):
                raise _exceeded("global", "IMAGE", lim.global_image_calls_month, gi, m1,
                                "The Early Access review has reached its monthly image budget. Articles can still be written without images.")
            events.append(UsageEvent(id=uuid.uuid4(), user_id=user_id, kind=UsageKind.IMAGE_JOB.value, units=image_units, ref=ref))
    elif kind == UsageKind.REWRITE:
        u = await _used(db, (kind.value,), d0, user_id)
        if _over(lim.user_rewrites_day, u, 1):
            raise _exceeded("user", "REWRITE", lim.user_rewrites_day, u, d1,
                            f"You have used your {lim.user_rewrites_day} rewrite(s) for today. It resets at midnight UTC.")
        g = await _used(db, (kind.value,), m0)
        if _over(lim.global_rewrites_month, g, 1):
            raise _exceeded("global", "REWRITE", lim.global_rewrites_month, g, m1, "The monthly rewrite budget for this review is used up.")
        events.append(UsageEvent(id=uuid.uuid4(), user_id=user_id, kind=kind.value, units=1, ref=ref))
    elif kind == UsageKind.IMAGE_RETRY:
        u = await _used(db, (kind.value,), d0, user_id)
        if _over(lim.user_image_retries_day, u, 1):
            raise _exceeded("user", "IMAGE_RETRY", lim.user_image_retries_day, u, d1,
                            f"You have used your {lim.user_image_retries_day} image generation(s) for today. It resets at midnight UTC.")
        gi = await _used(db, _IMAGE_KINDS, m0)
        if _over(lim.global_image_calls_month, gi, 1):
            raise _exceeded("global", "IMAGE", lim.global_image_calls_month, gi, m1, "The monthly image budget for this review is used up.")
        events.append(UsageEvent(id=uuid.uuid4(), user_id=user_id, kind=kind.value, units=1, ref=ref))
    else:                                                        # pragma: no cover - exhaustive above
        raise ValueError(f"unknown usage kind {kind}")
    if demo.is_visitor_id(user_id):                              # public demo: extra limits, still under the global lock
        await _reserve_visitor(db, kind, image_units, ip)
    db.add_all(events)
    await db.flush()
    return events


async def _reserve_visitor(db: AsyncSession, kind: UsageKind, image_units: int, ip: Optional[str]) -> None:
    """Limits a visitor cannot reset by clearing cookies: a daily budget shared by ALL visitors, and one per network address."""
    s = settings
    d0, d1 = day_window()

    async def shared_today(kinds: Iterable[str]) -> int:
        return int((await db.execute(select(func.coalesce(func.sum(UsageEvent.units), 0)).where(
            UsageEvent.kind.in_(list(kinds)), UsageEvent.released_at.is_(None), UsageEvent.created_at >= d0,
            UsageEvent.user_id.startswith(demo.PREFIX)))).scalar_one())

    if kind in (UsageKind.JOB, UsageKind.DRAFT_DIRECT):
        kinds, limit, bucket, per_ip = (UsageKind.JOB.value, UsageKind.DRAFT_DIRECT.value), s.DEMO_GLOBAL_JOBS_PER_DAY, "demo_job_ip", s.DEMO_IP_JOBS_PER_DAY
    elif kind == UsageKind.REWRITE:
        kinds, limit, bucket, per_ip = (kind.value,), s.DEMO_GLOBAL_REWRITES_PER_DAY, "demo_rewrite_ip", s.DEMO_IP_REWRITES_PER_DAY
    else:
        kinds, limit, bucket, per_ip = _IMAGE_KINDS, s.DEMO_GLOBAL_IMAGE_CALLS_PER_DAY, "demo_image_ip", s.DEMO_IP_IMAGE_RETRIES_PER_DAY
    used = await shared_today(kinds)
    if _over(limit, used, 1):
        raise _exceeded("demo", kind.value, limit, used, d1, "The public demo has reached its limit for today. It resets at midnight UTC.")
    if image_units > 0:
        images = await shared_today(_IMAGE_KINDS)
        if _over(s.DEMO_GLOBAL_IMAGE_CALLS_PER_DAY, images, image_units):
            raise _exceeded("demo", "IMAGE", s.DEMO_GLOBAL_IMAGE_CALLS_PER_DAY, images, d1,
                            "The public demo has reached its image limit for today. Articles can still be written without images.")
    if ip is not None and per_ip >= 0:
        seen = await ratelimit.count(db, bucket, ip, timedelta(days=1))
        if seen >= per_ip:
            raise _exceeded("network", kind.value, per_ip, seen, None,
                            "The demo limit for your network has been reached. Please try again tomorrow.")
        await ratelimit.record(db, bucket, ip)               # committed (or rolled back) together with the reservation


async def reserve_committed(session_factory: SessionFactory, user_id: str, kind: UsageKind, *, units: int = 1, ref: Optional[str] = None,
                            exempt: bool = False, ip: Optional[str] = None) -> List[uuid.UUID]:
    """Reserve in its OWN transaction and commit immediately: the reservation survives even if the paid call later fails."""
    async with session_factory() as s:
        try:
            events = await reserve(s, user_id, kind, units=units, ref=ref, exempt=exempt, ip=ip)
            ids = [e.id for e in events]
            await s.commit()
            return ids
        except BaseException:
            await s.rollback()
            raise


async def release(db: AsyncSession, ref: str, reason: str) -> int:
    """Refund the reservation(s) of ``ref`` (only for work that never reached a provider). Caller commits."""
    res = await db.execute(update(UsageEvent).where(UsageEvent.ref == ref, UsageEvent.released_at.is_(None))
                           .values(released_at=_now(), release_reason=reason))
    return int(res.rowcount or 0)


async def summary(db: AsyncSession, user_id: str) -> Dict[str, Any]:
    """What the UI shows: used / limit / remaining per kind, and when each window resets."""
    lim = current_limits()
    d0, d1 = day_window()
    m0, m1 = month_window()

    def row(limit: int, used: int, resets: datetime) -> Dict[str, Any]:
        return {"limit": None if limit < 0 else limit, "used": used, "remaining": None if limit < 0 else max(0, limit - used),
                "resets_at": resets.isoformat()}

    jk = (UsageKind.JOB.value, UsageKind.DRAFT_DIRECT.value)
    return {
        "enabled": settings.QUOTAS_ENABLED,
        "user_daily": {
            "jobs": row(lim.user_jobs_day, await _used(db, jk, d0, user_id), d1),
            "rewrites": row(lim.user_rewrites_day, await _used(db, (UsageKind.REWRITE.value,), d0, user_id), d1),
            "image_retries": row(lim.user_image_retries_day, await _used(db, (UsageKind.IMAGE_RETRY.value,), d0, user_id), d1),
        },
        "global_monthly": {
            "jobs": row(lim.global_jobs_month, await _used(db, jk, m0), m1),
            "rewrites": row(lim.global_rewrites_month, await _used(db, (UsageKind.REWRITE.value,), m0), m1),
            "image_calls": row(lim.global_image_calls_month, await _used(db, _IMAGE_KINDS, m0), m1),
        },
        "max_images_per_article": min(settings.BLOG_MAX_IMAGES_PER_JOB, 3),
    }
