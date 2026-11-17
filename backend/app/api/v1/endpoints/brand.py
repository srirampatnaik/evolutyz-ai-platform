import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.brain.constitution.service import ConstitutionService, to_normalized, to_read, to_summary
from app.core.auth import Principal, Role, require_roles
from app.database.session import get_async_db
from app.models.brand_constitution import ConstitutionStatus
from app.schemas.brand import (
    ConstitutionCreate, ConstitutionRead, ConstitutionSummary, ConstitutionUpdate,
    NormalizedConstitution, RestoreRequest, ReviewDecision,
)

router = APIRouter()

Editor = Depends(require_roles(Role.BRAND_EDITOR))
Reviewer = Depends(require_roles(Role.BRAND_REVIEWER))
AnyBrandUser = Depends(require_roles(Role.BRAND_EDITOR, Role.BRAND_REVIEWER))


def _svc(db: AsyncSession = Depends(get_async_db)) -> ConstitutionService:
    return ConstitutionService(db)


@router.post("/constitutions", response_model=ConstitutionRead, status_code=status.HTTP_201_CREATED)
async def create_constitution(
    body: ConstitutionCreate, svc: ConstitutionService = Depends(_svc), user: Principal = Editor
) -> ConstitutionRead:
    """Create a new DRAFT version (optionally based on an existing version)."""
    c = await svc.create_draft(body, user.user_id)
    return await svc.get_detail(c.id)


@router.get("/constitutions", response_model=List[ConstitutionSummary])
async def list_constitutions(
    scope: Optional[str] = Query(None, description="'corporate' or 'product:<slug>'"),
    status_: Optional[ConstitutionStatus] = Query(None, alias="status"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    svc: ConstitutionService = Depends(_svc),
    _: Principal = AnyBrandUser,
) -> List[ConstitutionSummary]:
    return [to_summary(c) for c in await svc.list(scope, status_, limit, offset)]


@router.get("/constitutions/{constitution_id}", response_model=ConstitutionRead)
async def get_constitution(
    constitution_id: uuid.UUID, svc: ConstitutionService = Depends(_svc), _: Principal = AnyBrandUser
) -> ConstitutionRead:
    return await svc.get_detail(constitution_id)


@router.put("/constitutions/{constitution_id}", response_model=ConstitutionRead)
async def update_constitution(
    constitution_id: uuid.UUID, body: ConstitutionUpdate,
    svc: ConstitutionService = Depends(_svc), user: Principal = Editor,
) -> ConstitutionRead:
    """Update a DRAFT (provided fields replace existing ones). Approved versions are immutable."""
    await svc.update_draft(constitution_id, body, user.user_id)
    return await svc.get_detail(constitution_id)


@router.post("/constitutions/{constitution_id}/submit", response_model=ConstitutionRead)
async def submit_constitution(
    constitution_id: uuid.UUID, svc: ConstitutionService = Depends(_svc), user: Principal = Editor
) -> ConstitutionRead:
    await svc.submit(constitution_id, user.user_id)
    return await svc.get_detail(constitution_id)


@router.post("/constitutions/{constitution_id}/approve", response_model=ConstitutionRead)
async def approve_constitution(
    constitution_id: uuid.UUID, body: ReviewDecision = ReviewDecision(),
    svc: ConstitutionService = Depends(_svc), user: Principal = Reviewer,
) -> ConstitutionRead:
    """Approve and activate (reviewer role required; authors cannot approve their own work)."""
    await svc.approve(constitution_id, user.user_id, body.comment)
    return await svc.get_detail(constitution_id)


@router.post("/constitutions/{constitution_id}/reject", response_model=ConstitutionRead)
async def reject_constitution(
    constitution_id: uuid.UUID, body: ReviewDecision,
    svc: ConstitutionService = Depends(_svc), user: Principal = Reviewer,
) -> ConstitutionRead:
    await svc.reject(constitution_id, user.user_id, body.comment)
    return await svc.get_detail(constitution_id)


@router.post("/constitutions/{constitution_id}/restore", response_model=ConstitutionRead,
             status_code=status.HTTP_201_CREATED)
async def restore_constitution(
    constitution_id: uuid.UUID, body: RestoreRequest = RestoreRequest(),
    svc: ConstitutionService = Depends(_svc), user: Principal = Editor,
) -> ConstitutionRead:
    """Create a new DRAFT version copied from an earlier approved version (must go through review)."""
    c = await svc.restore(constitution_id, user.user_id, body.change_summary)
    return await svc.get_detail(c.id)


@router.get("/constitutions/{constitution_id}/versions", response_model=List[ConstitutionSummary])
async def constitution_versions(
    constitution_id: uuid.UUID, svc: ConstitutionService = Depends(_svc), _: Principal = AnyBrandUser
) -> List[ConstitutionSummary]:
    """All versions in the same brand scope, newest first."""
    return [to_summary(c) for c in await svc.history(constitution_id)]


@router.get("/rules/{scope}", response_model=NormalizedConstitution)
async def get_rules(
    scope: str, svc: ConstitutionService = Depends(_svc), _: Principal = AnyBrandUser
) -> NormalizedConstitution:
    """Active approved rules for a scope ('corporate' or 'product:<slug>'). 404 if none approved."""
    return await svc.get_rules(scope)
