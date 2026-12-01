"""Job creation, reading and cancelling. Owner-only for mutations; owner or reviewer can read. Idempotent by key and by request."""
import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.blog import image_slots
from app.core.auth import Principal, Role
from app.core.exceptions import AuthorizationError, ConflictError, DomainValidationError, DuplicateGenerationError, NotFoundError
from app.models.blog import BlogDraft
from app.models.blog_job import ACTIVE_STATUSES, BlogGenerationJob, JobStatus
from app.quota import service as quota
from app.models.usage import UsageKind
from app.schemas.blog_job import BlogJobCreate, BlogJobRead, JobImageStatus

DUPLICATE_WINDOW = timedelta(seconds=90)
TERMINAL = (JobStatus.SUCCEEDED.value, JobStatus.PARTIAL.value, JobStatus.FAILED.value, JobStatus.CANCELLED.value)


def fingerprint(user: str, body: BlogJobCreate) -> str:
    raw = "\x1f".join([user, body.scope, body.topic.strip(), body.audience.strip(), body.brief.strip(), body.visual_mode])
    return hashlib.sha256(raw.encode()).hexdigest()


def initial_steps(visual_mode: str) -> List[Dict[str, Any]]:
    steps = [{"key": k, "status": "pending"} for k in ("retrieve", "outline", "write", "validate", "save")]
    steps += [{"key": f"image_{i + 1}", "status": "pending"} for i in range(image_slots.mode_budget(visual_mode))]
    return steps


async def create_job(db: AsyncSession, body: BlogJobCreate, user: Principal, idempotency_key: Optional[str]) -> BlogGenerationJob:
    """Returns (job, reused). Raises DuplicateGenerationError when an identical draft was just produced."""
    if idempotency_key is not None and not (1 <= len(idempotency_key) <= 100):
        raise DomainValidationError("Idempotency-Key must be 1-100 characters.")
    fp = fingerprint(user.user_id, body)
    if idempotency_key:
        existing = (await db.execute(select(BlogGenerationJob).where(
            BlogGenerationJob.created_by == user.user_id, BlogGenerationJob.idempotency_key == idempotency_key))).scalar_one_or_none()
        if existing is not None:
            if existing.request_fingerprint != fp:
                raise ConflictError("This Idempotency-Key was already used for a different request.", {"job_id": str(existing.id)})
            existing.__dict__["_reused"] = True
            return existing
    active = (await db.execute(select(BlogGenerationJob).where(
        BlogGenerationJob.created_by == user.user_id, BlogGenerationJob.request_fingerprint == fp,
        BlogGenerationJob.status.in_(ACTIVE_STATUSES)))).scalar_one_or_none()
    if active is not None:
        active.__dict__["_reused"] = True
        return active
    recent = (await db.execute(select(BlogDraft).where(
        BlogDraft.created_by == user.user_id, BlogDraft.scope_key == body.scope, BlogDraft.topic == body.topic.strip(),
        BlogDraft.audience == body.audience.strip(), BlogDraft.brief == body.brief.strip(),
        BlogDraft.created_at > datetime.now(timezone.utc) - DUPLICATE_WINDOW).order_by(BlogDraft.created_at.desc()).limit(1))).scalar_one_or_none()
    if recent is not None:
        raise DuplicateGenerationError("You just generated a draft from exactly this request.", {"existing_draft_id": str(recent.id)})
    job_id = uuid.uuid4()
    # Atomic usage reservation (advisory locks + count + insert) in THIS transaction: it commits with the job row or not at all.
    await quota.reserve(db, user.user_id, UsageKind.JOB, image_units=image_slots.mode_budget(body.visual_mode), ref=str(job_id),
                        exempt=Role.ADMIN in user.roles, ip=user.ip)
    job = BlogGenerationJob(
        id=job_id, created_by=user.user_id, scope_key=body.scope, visual_mode=body.visual_mode,
        request={"topic": body.topic.strip(), "audience": body.audience.strip(), "brief": body.brief.strip(), "scope": body.scope,
                 "visual_mode": body.visual_mode},
        request_fingerprint=fp, idempotency_key=idempotency_key, status=JobStatus.QUEUED.value,
        steps=initial_steps(body.visual_mode), usage={}, cancel_requested=False, attempts=0)
    db.add(job)
    try:
        await db.commit()
    except IntegrityError:                                       # lost a race with an identical request: return the winner
        await db.rollback()
        winner = (await db.execute(select(BlogGenerationJob).where(
            BlogGenerationJob.created_by == user.user_id, BlogGenerationJob.request_fingerprint == fp,
            BlogGenerationJob.status.in_(ACTIVE_STATUSES)))).scalar_one_or_none()
        if winner is None and idempotency_key:
            winner = (await db.execute(select(BlogGenerationJob).where(
                BlogGenerationJob.created_by == user.user_id, BlogGenerationJob.idempotency_key == idempotency_key))).scalar_one_or_none()
        if winner is None:
            raise
        winner.__dict__["_reused"] = True
        return winner
    return job


async def get_job(db: AsyncSession, job_id: uuid.UUID, principal: Principal) -> BlogGenerationJob:
    job = (await db.execute(select(BlogGenerationJob).where(BlogGenerationJob.id == job_id))).scalar_one_or_none()
    if job is None or (principal.visitor and job.created_by != principal.user_id):
        raise NotFoundError("Job not found.", {"id": str(job_id)})
    if job.created_by != principal.user_id and Role.CONTENT_REVIEWER not in principal.roles:
        raise AuthorizationError("You can only see your own generation jobs.")
    return job


async def request_cancel(db: AsyncSession, job_id: uuid.UUID, principal: Principal) -> BlogGenerationJob:
    job = (await db.execute(select(BlogGenerationJob).where(BlogGenerationJob.id == job_id).with_for_update())).scalar_one_or_none()
    if job is None or (principal.visitor and job.created_by != principal.user_id):
        raise NotFoundError("Job not found.", {"id": str(job_id)})
    if job.created_by != principal.user_id:
        raise AuthorizationError("Only the requester can cancel a generation job.")
    if job.status in TERMINAL:
        raise ConflictError("This job already finished.", {"status": job.status})
    job.cancel_requested = True
    if job.status == JobStatus.QUEUED.value:                    # never started: nothing was spent, finish it right here
        job.status, job.finished_at = JobStatus.CANCELLED.value, datetime.now(timezone.utc)
        await quota.release(db, str(job.id), "CANCELLED_BEFORE_START")        # the ONLY refund: no provider was ever called
        for s in job.steps:
            s["status"] = "skipped"
        job.steps = list(job.steps)
    await db.commit()
    return job


async def to_read(db: AsyncSession, job: BlogGenerationJob) -> BlogJobRead:
    out = BlogJobRead.model_validate(job)
    out.max_images = image_slots.mode_budget(job.visual_mode)
    out.reused = bool(job.__dict__.get("_reused", False))
    if job.draft_id:
        d = (await db.execute(select(BlogDraft).where(BlogDraft.id == job.draft_id))).scalar_one_or_none()
        if d is not None:
            out.images = [JobImageStatus(index=i, id=s["id"], role=s.get("role", "section"), state=s.get("state", "none"),
                                         error_code=s.get("error_code"), uncertain=bool(s.get("uncertain")))
                          for i, s in enumerate(image_slots.upgrade_all(list(d.image_suggestions or [])))]
    return out
