"""Early Access EVALUATION policy.

Why this exists: invited marketing reviewers must be able to judge the Blog Agent before any company knowledge or Brand
Constitution has been formally approved. This module does that WITHOUT weakening production governance:

* Separate partition. Evaluation content lives in an evaluation scope (``product:eval-*``), a brand scope that is already
  isolated from the official ``corporate`` Brain by composite scope foreign keys. Nothing is copied into or out of it.
* Explicit human authorization. A document or a proposed constitution is usable for evaluation only after an ADMINISTRATOR
  records an ``evaluation_authorizations`` row (who, when, why). The row is accepted by the database only for evaluation
  scopes (CHECK), and it never changes ``approval_status``, ``usage_permission`` or the constitution status. Revocable.
* Public sample information only. Evaluation evidence must be PUBLIC_CRAWLED provenance from a PUBLIC source.
* Honest labelling. Rules and evidence stay "PENDING / PROPOSED"; every evaluation draft is stamped, exported with a
  visible warning, and can NEVER be moved to APPROVED (the review endpoint refuses APPROVE for evaluation drafts).
* The EXTERNAL_MARKETING audience is untouched: the same evidence that evaluation can read is still invisible to it.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.brand import BrandRules, NormalizedConstitution, SourceReference
from app.core.auth import Principal
from app.core.config import settings
from app.core.exceptions import ConflictError, DomainValidationError, NotFoundError
from app.models.brand_constitution import BrandConstitution, ConstitutionStatus
from app.models.evaluation import EvaluationAuthorization, EvaluationSubject
from app.models.knowledge import AccessClassification, ApprovalStatus, Document, DocumentStatus, KnowledgeSource, ProvenanceClass

EVAL_SCOPE_PREFIX = "product:eval-"
DRAFT_NOTICE = ("EVALUATION DRAFT: written from unapproved public sample knowledge and a PROPOSED (not approved) Brand Constitution. "
                "It is not approved content and must be reviewed and approved before any publication.")


def is_evaluation_scope(scope_key: Optional[str]) -> bool:
    return bool(scope_key) and str(scope_key).startswith(EVAL_SCOPE_PREFIX) and len(str(scope_key)) > len(EVAL_SCOPE_PREFIX)


class NoEvaluationConstitutionError(NotFoundError):
    code = "NO_EVALUATION_CONSTITUTION"


class EvaluationDraftNotApprovableError(ConflictError):
    code = "EVALUATION_DRAFT_NOT_APPROVABLE"


class ScopeNotAllowedError(DomainValidationError):
    code = "SCOPE_NOT_ALLOWED"


@dataclass(frozen=True)
class EvaluationInfo:
    evaluation: bool
    constitution_status: Optional[str] = None
    constitution_version: Optional[int] = None

    def meta(self) -> Dict[str, Any]:
        if not self.evaluation:
            return {}
        return {"evaluation": True, "notice": DRAFT_NOTICE, "constitution_status": self.constitution_status,
                "constitution_version": self.constitution_version}


def enforce_scope_policy(scope_key: str) -> None:
    """Environments that run in Early Access / evaluation-only mode may generate ONLY in an evaluation scope."""
    if settings.EVALUATION_ONLY and not is_evaluation_scope(scope_key):
        raise ScopeNotAllowedError("This Early Access environment can only write evaluation drafts, not drafts for the official Brain.",
                                   {"scope": scope_key, "allowed_scope": settings.EVALUATION_SCOPE})


async def get_generation_rules(db: AsyncSession, scope_key: str) -> Tuple[NormalizedConstitution, EvaluationInfo]:
    """Official scopes: the APPROVED, active constitution (unchanged behaviour). Evaluation scopes: the constitution an
    administrator authorized for evaluation, which is expected to be a PROPOSED (unapproved) version."""
    from app.brain.constitution.service import ConstitutionService

    if not is_evaluation_scope(scope_key):
        return await ConstitutionService(db).get_rules(scope_key), EvaluationInfo(False)
    row = (await db.execute(
        select(BrandConstitution).join(EvaluationAuthorization, (EvaluationAuthorization.subject_id == BrandConstitution.id))
        .where(EvaluationAuthorization.subject_type == EvaluationSubject.CONSTITUTION.value, EvaluationAuthorization.revoked_at.is_(None),
               EvaluationAuthorization.scope_key == scope_key, BrandConstitution.scope_key == scope_key,
               BrandConstitution.status.notin_([ConstitutionStatus.REJECTED.value, ConstitutionStatus.ARCHIVED.value]))
        .order_by(BrandConstitution.version_number.desc()).limit(1))).scalar_one_or_none()
    if row is None:
        raise NoEvaluationConstitutionError(
            f"No proposed Brand Constitution has been authorized for evaluation in scope '{scope_key}'.",
            {"scope": scope_key, "action": "An administrator must authorize a constitution version for evaluation."})
    return _proposed_to_normalized(row), EvaluationInfo(True, row.status, row.version_number)


def _proposed_to_normalized(c: BrandConstitution) -> NormalizedConstitution:
    """Same shape as ``to_normalized`` for a constitution that has NOT been approved (no effective date yet). Read-only: the ORM
    row is never modified, and ``approval_status`` keeps the real status so nothing is ever presented as approved."""
    return NormalizedConstitution(
        scope=c.scope_key, scope_type=c.scope_type, product_key=c.product_key, constitution_id=c.id, version=c.version_number,
        approval_status=c.status, rules=BrandRules.model_validate(c.rules),
        source_references=[SourceReference.model_validate(x) for x in c.source_references],
        effective_date=c.effective_at or c.created_at)


def evidence_query(scope_key: str, **filters: Any):
    from app.brain.retrieval import EvidenceQuery
    from app.brain.retrieval.evidence import Audience

    if is_evaluation_scope(scope_key):
        return EvidenceQuery(scope=scope_key, audience=Audience.EVALUATION, **filters)
    return EvidenceQuery.external_marketing(scope_key, **filters)


# ---------------------------------------------------------------------------------------- authorization
def _require_eval_scope(scope_key: str) -> None:
    if not is_evaluation_scope(scope_key):
        raise ScopeNotAllowedError("Evaluation authorization is only possible in an evaluation scope (product:eval-...). "
                                   "Official scopes must use the normal approval workflow.", {"scope": scope_key})


async def authorize(db: AsyncSession, actor: Principal, subject_type: EvaluationSubject, subject_id: uuid.UUID, note: str) -> EvaluationAuthorization:
    note = (note or "").strip()
    if not note:
        raise DomainValidationError("Explain why this is authorized for evaluation.", {"field": "note"})
    if subject_type == EvaluationSubject.DOCUMENT:
        row = (await db.execute(select(Document, KnowledgeSource).join(KnowledgeSource, (KnowledgeSource.id == Document.source_id) &
               (KnowledgeSource.scope_key == Document.scope_key)).where(Document.id == subject_id))).first()
        if row is None:
            raise NotFoundError("Document not found.")
        doc, src = row
        _require_eval_scope(doc.scope_key)
        if doc.status != DocumentStatus.PROCESSED.value:
            raise ConflictError("Only processed documents can be authorized for evaluation.", {"status": doc.status})
        if doc.provenance_class != ProvenanceClass.PUBLIC_CRAWLED.value or src.access_classification != AccessClassification.PUBLIC.value:
            raise ConflictError("Only public sample information (public website content from a PUBLIC source) can be authorized for evaluation.",
                                {"provenance_class": doc.provenance_class, "access": src.access_classification})
        if doc.approval_status == ApprovalStatus.REJECTED.value or src.approval_status == ApprovalStatus.REJECTED.value:
            raise ConflictError("A rejected document or source cannot be authorized for evaluation.")
        scope = doc.scope_key
    else:
        c = (await db.execute(select(BrandConstitution).where(BrandConstitution.id == subject_id))).scalar_one_or_none()
        if c is None:
            raise NotFoundError("Constitution not found.")
        _require_eval_scope(c.scope_key)
        if c.status in (ConstitutionStatus.REJECTED.value, ConstitutionStatus.ARCHIVED.value):
            raise ConflictError("A rejected or archived constitution cannot be authorized for evaluation.", {"status": c.status})
        scope = c.scope_key
        # one evaluation constitution per scope: authorizing a version replaces the previous authorization
        prev = (await db.execute(select(EvaluationAuthorization).where(
            EvaluationAuthorization.scope_key == scope, EvaluationAuthorization.subject_type == EvaluationSubject.CONSTITUTION.value,
            EvaluationAuthorization.revoked_at.is_(None)).with_for_update())).scalars().all()
        from datetime import datetime, timezone
        for p in prev:
            p.revoked_at, p.revoked_by = datetime.now(timezone.utc), actor.user_id
        await db.flush()
    auth = EvaluationAuthorization(id=uuid.uuid4(), scope_key=scope, subject_type=subject_type.value, subject_id=subject_id,
                                   authorized_by=actor.user_id, note=note)
    db.add(auth)
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise ConflictError("This item is already authorized for evaluation.")
    return auth


async def revoke(db: AsyncSession, actor: Principal, authorization_id: uuid.UUID) -> EvaluationAuthorization:
    from datetime import datetime, timezone
    a = (await db.execute(select(EvaluationAuthorization).where(EvaluationAuthorization.id == authorization_id).with_for_update())).scalar_one_or_none()
    if a is None:
        raise NotFoundError("Authorization not found.")
    if a.revoked_at is not None:
        raise ConflictError("Already revoked.")
    a.revoked_at, a.revoked_by = datetime.now(timezone.utc), actor.user_id
    await db.commit()
    return a


async def list_authorizations(db: AsyncSession, scope_key: Optional[str] = None):
    stmt = select(EvaluationAuthorization).order_by(EvaluationAuthorization.authorized_at.desc())
    if scope_key:
        stmt = stmt.where(EvaluationAuthorization.scope_key == scope_key)
    return list((await db.execute(stmt)).scalars().all())


def draft_meta(scope_key: str, constitution: NormalizedConstitution) -> Dict[str, Any]:
    """generation_meta additions for an evaluation draft (empty for official scopes: their metadata is unchanged)."""
    if not is_evaluation_scope(scope_key):
        return {}
    return {"audience_policy": "EVALUATION",
            "evaluation": {"evaluation": True, "notice": DRAFT_NOTICE, "constitution_status": constitution.approval_status,
                           "constitution_version": constitution.version}}
