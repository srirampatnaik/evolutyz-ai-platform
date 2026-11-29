"""In-process job runner for the local MVP. Implements the small ``JobDispatcher`` interface the API depends on, so a Celery
dispatcher (``submit`` = ``task.delay``) can replace it without touching the API or the executor.

Lifecycle (see main.py lifespan): ``start()`` recovers interrupted work, then runs a periodic sweep; ``stop()`` cancels
running tasks (their leases simply expire and the next start recovers them). Every task opens its OWN database sessions
from the session factory: request-scoped sessions are never captured by background work.

Recovery rules (billing-safe, never a blind retry). Recovery is LEASE-BASED ONLY: a RUNNING job is dead when its heartbeat is
older than BLOG_JOB_LEASE_SECONDS, whoever owns it. A job whose owner is another, healthy instance (e.g. the old instance of a
zero-downtime deploy, which keeps heartbeating) is therefore NEVER touched, and a start-up has no special power to declare other
processes' jobs dead.
  * QUEUED job never started            -> nothing was spent: dispatched again.
  * RUNNING, lease expired, no article  -> FAILED (INTERRUPTED_BEFORE_ARTICLE): text calls may have been billed; the user re-submits.
  * RUNNING, lease expired, article saved -> PARTIAL (INTERRUPTED); images mid-call become ``uncertain``; none are retried.

The sweeper is LAZY: it only runs while something is queued, running or generating an image, and stops by itself when nothing is
left, so an idle service makes no database queries (a scale-to-zero database can sleep). It is woken by start-up, by submit(), and
by reads of an active job / draft. On graceful shutdown (SIGTERM) this instance hands its leases back (``expire_own_leases``) so its
successor recovers the interrupted work at once instead of waiting for the lease to run out.
"""
import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, List, Optional, Protocol, Set

from sqlalchemy import Text, cast, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.blog.image_service import PROCESS_ID, sweep_interrupted
from app.blog.jobs.executor import JobExecutor
from app.core.config import settings
from app.core.logging import logger
from app.models.blog import BlogDraft
from app.models.blog_job import BlogGenerationJob, JobStatus


class JobDispatcher(Protocol):
    def submit(self, job_id: uuid.UUID) -> None: ...


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def recover_jobs(session_factory: Callable[[], AsyncSession], pid: str, *, startup: bool = False) -> List[uuid.UUID]:
    """Lease-based recovery. Returns the QUEUED job ids that should be dispatched again.

    ``startup`` is accepted for compatibility and deliberately has NO effect on which RUNNING jobs are declared dead."""
    cutoff = _now() - timedelta(seconds=float(settings.BLOG_JOB_LEASE_SECONDS))
    dead_owners: set = set()
    async with session_factory() as s:
        rows = (await s.execute(select(BlogGenerationJob).where(BlogGenerationJob.status == JobStatus.RUNNING.value).with_for_update())).scalars().all()
        for job in rows:
            dead = job.heartbeat_at is None or job.heartbeat_at < cutoff
            if not dead:
                continue
            if job.lease_owner and job.lease_owner != pid:
                dead_owners.add(job.lease_owner)                  # that process stopped heartbeating: its in-flight image calls are gone too
            draft_id = job.draft_id
            if draft_id is None:                                  # the article may have been committed just before the crash
                found = (await s.execute(select(BlogDraft.id).where(BlogDraft.generation_meta["job_id"].astext == str(job.id)))).scalar_one_or_none()
                draft_id = found
            job.finished_at = _now()
            job.steps = [{**st, "status": "failed", "error_code": "INTERRUPTED"} if st["status"] == "running" else
                         ({**st, "status": "skipped"} if st["status"] == "pending" and draft_id is None else st) for st in job.steps]
            if draft_id is None:
                job.status, job.error_code = JobStatus.FAILED.value, "INTERRUPTED_BEFORE_ARTICLE"
                job.error_message = "The server restarted while the article was being written. Nothing was saved; some writing calls may have been billed. Start it again if you want."
            else:
                job.draft_id = draft_id
                job.status, job.error_code = JobStatus.PARTIAL.value, "INTERRUPTED"
                job.error_message = "The server restarted after the article was saved. The article is kept; images that were not finished can be retried one by one."
        await s.commit()
    await sweep_interrupted(session_factory, startup=startup, dead_owners=dead_owners)
    async with session_factory() as s:
        return list((await s.execute(select(BlogGenerationJob.id).where(BlogGenerationJob.status == JobStatus.QUEUED.value,
                                                                         BlogGenerationJob.cancel_requested.is_(False)))).scalars().all())


async def has_pending_work(session_factory: Callable[[], AsyncSession]) -> bool:
    """Is anything queued, running, or mid image-call? Decides whether the lazy sweeper has a reason to keep running."""
    async with session_factory() as s:
        if (await s.execute(select(BlogGenerationJob.id).where(
                BlogGenerationJob.status.in_([JobStatus.QUEUED.value, JobStatus.RUNNING.value])).limit(1))).first():
            return True
        return bool((await s.execute(select(BlogDraft.id).where(cast(BlogDraft.image_suggestions, Text).like('%"generating"%')).limit(1))).first())


async def expire_own_leases(session_factory: Callable[[], AsyncSession], pid: str) -> int:
    """Graceful shutdown: mark this process's RUNNING jobs as lease-expired NOW (heartbeat moved into the past). The next
    recovery pass (this process's successor) then handles them with the normal billing-safe rules. Nothing is retried here."""
    past = _now() - timedelta(seconds=2 * float(settings.BLOG_JOB_LEASE_SECONDS))
    async with session_factory() as s:
        res = await s.execute(update(BlogGenerationJob).where(BlogGenerationJob.lease_owner == pid, BlogGenerationJob.status == JobStatus.RUNNING.value)
                              .values(heartbeat_at=past))
        await s.commit()
        return int(res.rowcount or 0)


class InProcessJobRunner:
    def __init__(self, executor: JobExecutor, session_factory: Callable[[], AsyncSession]) -> None:
        self.executor, self.sf = executor, session_factory
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._sem: Optional[asyncio.Semaphore] = None
        self._tasks: Set[asyncio.Task] = set()
        self._tracked: Set[asyncio.Future] = set()               # other paid work of this process (manual image calls)
        self._sweeper: Optional[asyncio.Task] = None
        self._queued_seen: Set[uuid.UUID] = set()

    def _bind(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            # a new event loop (tests; never in production): drop everything bound to the old one
            self._loop, self._sem, self._tasks = loop, asyncio.Semaphore(max(1, int(settings.BLOG_JOB_CONCURRENCY))), set()
            self._tracked, self._sweeper, self._queued_seen = set(), None, set()

    def submit(self, job_id: uuid.UUID) -> None:
        self._bind()
        self._queued_seen.add(job_id)
        task = asyncio.get_running_loop().create_task(self._guarded(job_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        self.ensure_sweeper()

    def track(self, fut: "asyncio.Future") -> None:
        """Register paid work started outside a job (manual image generation) so a shutdown cancels it cleanly: its slot is
        then recorded as ``uncertain`` by the shielded cleanup in image_service, never left 'generating'."""
        self._tracked.add(fut)
        fut.add_done_callback(self._tracked.discard)

    async def _guarded(self, job_id: uuid.UUID) -> None:
        assert self._sem is not None
        async with self._sem:                                    # bounded concurrency: the rest wait QUEUED (persisted)
            await self.executor.run(job_id)

    async def start(self) -> None:
        self._bind()
        for jid in await recover_jobs(self.sf, self.executor.pid, startup=True):
            self.submit(jid)
        self.ensure_sweeper()

    def ensure_sweeper(self) -> None:
        """Idempotent and cheap: (re)start the lazy sweeper. Call it whenever something that needs watching appears."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._sweeper is None or self._sweeper.done() or self._loop is not loop:
            self._bind()
            self._sweeper = loop.create_task(self._sweep_loop())

    async def _pause(self) -> None:
        await asyncio.sleep(max(5.0, float(settings.BLOG_JOB_SWEEP_SECONDS)))

    async def _sweep_loop(self) -> None:
        """Runs only while there is pending work; exits (and costs nothing) when the system is idle."""
        while True:
            await self._pause()
            try:
                orphans = await recover_jobs(self.sf, self.executor.pid, startup=False)
                for jid in orphans:                              # QUEUED jobs nobody here is waiting on (a dead / replaced instance)
                    if jid not in self._queued_seen:
                        self.submit(jid)
                if not await has_pending_work(self.sf):
                    return
            except asyncio.CancelledError:
                raise
            except Exception as exc:                             # a failed sweep must never kill the loop
                logger.warning(f"[blog-job] sweep failed: {exc.__class__.__name__}")

    async def stop(self) -> None:
        """Graceful shutdown. Order matters: stop the sweeper, cancel work (provider calls in flight cannot be recalled; the
        shielded cleanup records them as uncertain), then hand this process's job leases back for immediate recovery."""
        self._bind()
        if self._sweeper:
            self._sweeper.cancel()
        work = list(self._tasks) + list(self._tracked)
        for t in work:
            t.cancel()
        await asyncio.gather(*work, *([self._sweeper] if self._sweeper else []), return_exceptions=True)
        try:
            n = await asyncio.wait_for(expire_own_leases(self.sf, self.executor.pid), timeout=8.0)
            if n:
                logger.info(f"[blog-job] shutdown: handed back {n} running job lease(s) for recovery")
        except Exception as exc:                                 # never block shutdown; the lease expires on its own anyway
            logger.warning(f"[blog-job] lease hand-back skipped: {exc.__class__.__name__}")

    async def wait_idle(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)


_runner: Optional[InProcessJobRunner] = None


def _resolve(dep: Callable[[], Any]) -> Any:
    """Honour FastAPI dependency overrides (tests) when background work builds its provider clients."""
    from app.main import app
    return app.dependency_overrides.get(dep, dep)()


def get_job_runner() -> InProcessJobRunner:
    """Process-wide runner (it binds itself to the running loop on first use). Dependency for the API."""
    global _runner
    from app.database.session import AsyncSessionLocal
    from app.llm.client import get_llm_client
    from app.llm.images import get_image_client

    if _runner is None:                          # sync dependency (runs in a worker thread): must not need a running loop
        ex = JobExecutor(AsyncSessionLocal, lambda: _resolve(get_llm_client), lambda: _resolve(get_image_client), PROCESS_ID)
        _runner = InProcessJobRunner(ex, AsyncSessionLocal)
    return _runner
