"""Blog generation jobs: article + automatic visuals as ONE bounded, persisted, idempotent workflow.
The user's POST authorises exactly this workflow (2 writing calls + at most the mode's image count) and nothing else."""
import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.blog import image_slots
from app.blog.jobs import service
from app.blog.jobs.runner import InProcessJobRunner, get_job_runner, _resolve
from app.brain import evaluation as evaluation_policy
from app.brain.retrieval import retrieve_evidence
from app.core.auth import Principal, Role, require_roles
from app.core.exceptions import InsufficientEvidenceError
from app.database.session import get_async_db
from app.agents.blog_writer import extract_search_terms
from app.llm.client import get_llm_client
from app.llm.images import get_image_client
from app.models.blog_job import ACTIVE_STATUSES, BlogGenerationJob
from app.schemas.blog_job import BlogJobCreate, BlogJobRead

router = APIRouter()
Editor = Depends(require_roles(Role.CONTENT_EDITOR))
AnyContentUser = Depends(require_roles(Role.CONTENT_EDITOR, Role.CONTENT_REVIEWER))


@router.post("/jobs", response_model=BlogJobRead, status_code=status.HTTP_202_ACCEPTED)
async def create_job(body: BlogJobCreate, response: Response, user: Principal = Editor, db: AsyncSession = Depends(get_async_db),
                     runner: InProcessJobRunner = Depends(get_job_runner),
                     idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key")):
    """Queue a generation job. Fails fast (before anything is spent) when it cannot succeed: no approved Brand Constitution, no
    governed evidence, writing model or (for modes with images) image provider not configured."""
    existing_ok = await _preflight_skip(db, body, user, idempotency_key)
    if not existing_ok:
        evaluation_policy.enforce_scope_policy(body.scope)                          # Early Access: evaluation scope only
        _, info = await evaluation_policy.get_generation_rules(db, body.scope)     # NoApprovedConstitutionError / NoEvaluationConstitutionError
        terms = extract_search_terms(body.topic, body.audience, body.brief)
        if not await retrieve_evidence(db, evaluation_policy.evidence_query(body.scope, search_terms=terms, limit=1)):
            raise InsufficientEvidenceError(
                ("No knowledge authorized for evaluation matched this request, so nothing was started. An administrator must authorize "
                 "relevant public sample documents for evaluation." if info.evaluation else
                 "No approved, externally usable company evidence matched this request, so nothing was started. "
                 "A knowledge reviewer must approve relevant documents and grant EXTERNAL_MARKETING_OK."),
                {"scope": body.scope, "search_terms": terms})
        _resolve(get_llm_client)                                                    # LLMNotConfiguredError, builds no request
        if image_slots.mode_budget(body.visual_mode) > 0:
            _resolve(get_image_client)                                              # ImageGenerationUnavailableError
    job = await service.create_job(db, body, user, idempotency_key)               # also reserves the usage quota atomically
    reused = bool(job.__dict__.get("_reused"))
    if not reused:
        runner.submit(job.id)
    else:
        response.status_code = status.HTTP_200_OK
    return await service.to_read(db, job)


async def _preflight_skip(db: AsyncSession, body: BlogJobCreate, user: Principal, key: Optional[str]) -> bool:
    """An identical active job / idempotent replay must return the existing job even if conditions changed since."""
    fp = service.fingerprint(user.user_id, body)
    q = select(BlogGenerationJob.id).where(BlogGenerationJob.created_by == user.user_id)
    hit = (await db.execute(q.where(BlogGenerationJob.request_fingerprint == fp, BlogGenerationJob.status.in_(ACTIVE_STATUSES)).limit(1))).first()
    if hit is None and key:
        hit = (await db.execute(q.where(BlogGenerationJob.idempotency_key == key).limit(1))).first()
    return hit is not None


@router.get("/jobs", response_model=List[BlogJobRead])
async def list_my_jobs(active: bool = Query(False), limit: int = Query(10, ge=1, le=50), db: AsyncSession = Depends(get_async_db),
                       user: Principal = AnyContentUser):
    stmt = select(BlogGenerationJob).where(BlogGenerationJob.created_by == user.user_id).order_by(BlogGenerationJob.created_at.desc()).limit(limit)
    if active:
        stmt = stmt.where(BlogGenerationJob.status.in_(ACTIVE_STATUSES))
    return [await service.to_read(db, j) for j in (await db.execute(stmt)).scalars().all()]


@router.get("/jobs/{job_id}", response_model=BlogJobRead)
async def get_job(job_id: uuid.UUID, db: AsyncSession = Depends(get_async_db), user: Principal = AnyContentUser):
    """Persisted job state. Reading never starts or retries anything, so refreshing the page is always free."""
    job = await service.get_job(db, job_id, user)
    if job.status in ("QUEUED", "RUNNING"):
        get_job_runner().ensure_sweeper()                  # wakes the lazy sweeper: a job orphaned by a restart is noticed while someone watches
    return await service.to_read(db, job)


@router.post("/jobs/{job_id}/cancel", response_model=BlogJobRead)
async def cancel_job(job_id: uuid.UUID, db: AsyncSession = Depends(get_async_db), user: Principal = Editor):
    """Stops further steps. A provider call already in flight cannot be recalled; if it succeeds its result is kept."""
    return await service.to_read(db, await service.request_cancel(db, job_id, user))
