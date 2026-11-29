"""Database-backed sliding-window throttling for sign-in, invite and reset endpoints.

State lives in ``auth_rate_events`` so every instance sees the same counts and a restart (or a Render spin-down) does not
reset an attacker's budget. Subjects are hashed so e-mail addresses are not stored in this table."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import EvolutyzBaseException
from app.models.auth import AuthRateEvent


class TooManyAttemptsError(EvolutyzBaseException):
    status_code = 429
    code = "TOO_MANY_ATTEMPTS"


def _subject(value: str) -> str:
    return hashlib.sha256(value.strip().lower().encode()).hexdigest()[:40]


async def count(db: AsyncSession, bucket: str, subject: str, window: timedelta) -> int:
    since = datetime.now(timezone.utc) - window
    return int((await db.execute(select(func.count()).select_from(AuthRateEvent).where(
        AuthRateEvent.bucket == bucket, AuthRateEvent.subject == _subject(subject), AuthRateEvent.created_at >= since))).scalar_one())


async def check(db: AsyncSession, bucket: str, subject: str, limit: int, window: timedelta) -> None:
    """Raise 429 when ``limit`` events already happened in the window (the caller records failures with ``record``)."""
    if await count(db, bucket, subject, window) >= limit:
        raise TooManyAttemptsError("Too many attempts. Please wait a few minutes and try again.",
                                   {"retry_after_seconds": int(window.total_seconds()), "bucket": bucket})


async def record(db: AsyncSession, bucket: str, subject: str) -> None:
    db.add(AuthRateEvent(bucket=bucket, subject=_subject(subject)))
    await db.flush()


async def clear(db: AsyncSession, bucket: str, subject: str) -> None:
    await db.execute(delete(AuthRateEvent).where(AuthRateEvent.bucket == bucket, AuthRateEvent.subject == _subject(subject)))


async def prune(db: AsyncSession, older_than: timedelta = timedelta(hours=24)) -> int:
    res = await db.execute(delete(AuthRateEvent).where(AuthRateEvent.created_at < datetime.now(timezone.utc) - older_than))
    return int(res.rowcount or 0)


async def hit(db: AsyncSession, bucket: str, subject: str, limit: int, window: timedelta) -> None:
    """ATOMIC check-and-record: a per-subject advisory transaction lock serialises concurrent attempts, so a parallel burst cannot
    all see "0 attempts so far". The attempt is counted BEFORE the slow password check; call ``clear`` on success. The caller commits
    right after, which releases the lock and the connection before any Argon2 work."""
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"evolutyz:rate:{bucket}:{_subject(subject)}"})
    await check(db, bucket, subject, limit, window)
    await record(db, bucket, subject)
