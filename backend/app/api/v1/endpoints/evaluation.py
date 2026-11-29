"""Early Access evaluation knowledge: what invited reviewers may look at, and the admin-only authorization decisions.

Everything here is read from / written to an EVALUATION scope (product:eval-*) only. The official Brain is never touched."""
import uuid
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.brain import evaluation as ev
from app.core.auth import Principal, Role, require_roles
from app.core.config import settings
from app.database.session import get_async_db
from app.models.brand_constitution import BrandConstitution
from app.models.evaluation import EvaluationAuthorization, EvaluationSubject
from app.models.knowledge import Document, KnowledgeSource

router = APIRouter()
Admin = Depends(require_roles(Role.ADMIN))
AnyUser = Depends(require_roles(Role.CONTENT_EDITOR, Role.CONTENT_REVIEWER, Role.ADMIN))

POLICY_TEXT = ("Early Access evaluation set: public Evolutyz website content that an administrator authorized for evaluation only, "
               "and a PROPOSED Brand Constitution. None of it is approved company knowledge, and drafts written from it cannot be approved for publication.")


class AuthorizeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject_type: Literal["DOCUMENT", "CONSTITUTION"]
    subject_id: uuid.UUID
    note: str = Field(min_length=3, max_length=1000)


@router.get("/overview")
async def overview(db: AsyncSession = Depends(get_async_db), _: Principal = AnyUser):
    """What the evaluation set contains, with its honest status. Read-only; available to every signed-in reviewer."""
    scope = settings.EVALUATION_SCOPE
    docs = (await db.execute(
        select(Document, KnowledgeSource).join(KnowledgeSource, (KnowledgeSource.id == Document.source_id) & (KnowledgeSource.scope_key == Document.scope_key))
        .join(EvaluationAuthorization, (EvaluationAuthorization.subject_id == Document.id) & (EvaluationAuthorization.scope_key == Document.scope_key))
        .where(Document.scope_key == scope, EvaluationAuthorization.subject_type == EvaluationSubject.DOCUMENT.value,
               EvaluationAuthorization.revoked_at.is_(None)).order_by(Document.title))).all()
    constitution = None
    try:
        rules, info = await ev.get_generation_rules(db, scope)
        constitution = {"version": rules.version, "status": rules.approval_status, "rules": rules.rules.model_dump(exclude_none=True, exclude_defaults=True),
                        "label": "PROPOSED: not approved. Used for evaluation drafts only."}
    except ev.NoEvaluationConstitutionError:
        pass
    return {
        "scope": scope, "policy": POLICY_TEXT, "notice": ev.DRAFT_NOTICE,
        "constitution": constitution,
        "documents": [{"id": str(d.id), "title": d.title, "source_url": d.source_url, "category": d.document_category,
                       "approval_status": d.approval_status, "label": "Authorized for evaluation only (not approved company knowledge)",
                       "source_title": s.title} for d, s in docs],
    }


@router.get("/candidates")
async def candidates(db: AsyncSession = Depends(get_async_db), _: Principal = Admin):
    """Everything in the evaluation scope an administrator could authorize, with its current authorization state."""
    scope = settings.EVALUATION_SCOPE
    auths = {(a.subject_type, a.subject_id): a for a in (await db.execute(select(EvaluationAuthorization).where(
        EvaluationAuthorization.scope_key == scope, EvaluationAuthorization.revoked_at.is_(None)))).scalars().all()}
    docs = (await db.execute(select(Document, KnowledgeSource).join(KnowledgeSource, (KnowledgeSource.id == Document.source_id) &
            (KnowledgeSource.scope_key == Document.scope_key)).where(Document.scope_key == scope).order_by(Document.title))).all()
    cons = (await db.execute(select(BrandConstitution).where(BrandConstitution.scope_key == scope).order_by(BrandConstitution.version_number.desc()))).scalars().all()
    return {
        "scope": scope,
        "documents": [{"id": str(d.id), "title": d.title, "status": d.status, "approval_status": d.approval_status, "provenance_class": d.provenance_class,
                       "access": s.access_classification, "source_url": d.source_url,
                       "authorization_id": str(a.id) if (a := auths.get(("DOCUMENT", d.id))) else None} for d, s in docs],
        "constitutions": [{"id": str(c.id), "version": c.version_number, "status": c.status, "title": c.title,
                           "authorization_id": str(a.id) if (a := auths.get(("CONSTITUTION", c.id))) else None} for c in cons],
    }


@router.get("/authorizations")
async def list_authorizations(db: AsyncSession = Depends(get_async_db), _: Principal = Admin):
    rows = await ev.list_authorizations(db, settings.EVALUATION_SCOPE)
    return [{"id": str(a.id), "subject_type": a.subject_type, "subject_id": str(a.subject_id), "authorized_by": a.authorized_by, "note": a.note,
             "authorized_at": a.authorized_at.isoformat(), "revoked_at": a.revoked_at.isoformat() if a.revoked_at else None,
             "revoked_by": a.revoked_by} for a in rows]


@router.post("/authorizations", status_code=status.HTTP_201_CREATED)
async def authorize(body: AuthorizeBody, db: AsyncSession = Depends(get_async_db), admin: Principal = Admin):
    a = await ev.authorize(db, admin, EvaluationSubject(body.subject_type), body.subject_id, body.note)
    return {"id": str(a.id), "scope_key": a.scope_key, "subject_type": a.subject_type, "subject_id": str(a.subject_id)}


@router.delete("/authorizations/{authorization_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke(authorization_id: uuid.UUID, db: AsyncSession = Depends(get_async_db), admin: Principal = Admin):
    await ev.revoke(db, admin, authorization_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
