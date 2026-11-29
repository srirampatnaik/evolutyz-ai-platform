"""Governed evidence retrieval (metadata filtering; embeddings / vector search arrive in Milestone 4).

Every query is scoped to ONE brand scope and always reads the CURRENT governance state of the document at query time
(approval, usage permission, supersession, access classification), never a copy stored on the chunk.

Audiences
* EXTERNAL_MARKETING (default, fail-closed) - the only audience future marketing agents may use. Evidence must satisfy
  ALL of: document APPROVED, source APPROVED, usage_permission == EXTERNAL_MARKETING_OK, source access PUBLIC, not
  superseded, document PROCESSED, same brand scope. These rules cannot be relaxed by any parameter; an attempt to do so
  raises EvidencePolicyError. INTERNAL_ONLY, REQUIRES_CLIENT_APPROVAL and UNDETERMINED are therefore never returned.
* EVALUATION - Early Access only, and only inside an evaluation scope (``product:eval-*``; any other scope raises
  EvidencePolicyError). Returns public sample documents that an administrator explicitly authorized for evaluation
  (``evaluation_authorizations``): PUBLIC_CRAWLED provenance, PUBLIC source, PROCESSED, not superseded, not rejected. It never
  reads approval_status as "approved" and EXTERNAL_MARKETING never sees these documents unless they are genuinely approved.
* INTERNAL - for evaluation, review and drafting by staff: may include other approval statuses / permissions, may
  explicitly retrieve historical (superseded) versions, and honours the caller's access-classification visibility.
"""
import enum
import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, FrozenSet, List, Optional, Set

from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import Principal, Role
from app.brain.evaluation import is_evaluation_scope
from app.core.exceptions import EvidencePolicyError
from app.models.evaluation import EvaluationAuthorization, EvaluationSubject
from app.models.knowledge import (
    AccessClassification, ApprovalStatus, Document, DocumentCategory, DocumentChunk, DocumentStatus, KnowledgeSource,
    ProvenanceClass, UsagePermission,
)
from app.schemas.brand import BrandScope


class Audience(str, enum.Enum):
    EXTERNAL_MARKETING = "EXTERNAL_MARKETING"
    INTERNAL = "INTERNAL"
    EVALUATION = "EVALUATION"


class SupersededMode(str, enum.Enum):
    EXCLUDE = "EXCLUDE"   # default: only current versions
    INCLUDE = "INCLUDE"   # current + historical (INTERNAL audience only)
    ONLY = "ONLY"         # historical versions only (INTERNAL audience only; e.g. evaluation of conflict pairs)


@dataclass
class EvidenceQuery:
    scope: str
    audience: Audience = Audience.EXTERNAL_MARKETING
    provenance: Optional[Set[ProvenanceClass]] = None
    categories: Optional[Set[DocumentCategory]] = None
    client_entity_id: Optional[uuid.UUID] = None
    industry: Optional[str] = None
    document_ids: Optional[Set[uuid.UUID]] = None
    # ---- relaxations: ONLY honoured for the INTERNAL audience
    approval_statuses: Set[ApprovalStatus] = field(default_factory=lambda: {ApprovalStatus.APPROVED})
    usage_permissions: Optional[Set[UsagePermission]] = None
    access: Optional[Set[AccessClassification]] = None
    superseded: SupersededMode = SupersededMode.EXCLUDE
    limit: int = 50
    offset: int = 0
    # Optional PostgreSQL full-text ranking. ADDITIVE: it only narrows/orders what the governance predicates already
    # allow, so it can never widen what an audience may see. Terms are OR-ed (any keyword matches; ts_rank orders).
    search_terms: Optional[List[str]] = None

    @classmethod
    def external_marketing(cls, scope: str, **filters: Any) -> "EvidenceQuery":
        """The only query future external-marketing agents should build."""
        return cls(scope=scope, audience=Audience.EXTERNAL_MARKETING, **filters)

    def validate(self) -> BrandScope:
        try:
            scope = BrandScope.parse(self.scope)
        except ValueError as exc:
            raise EvidencePolicyError(str(exc), {"scope": self.scope})
        if self.audience == Audience.EXTERNAL_MARKETING:
            relaxed = []
            if self.superseded != SupersededMode.EXCLUDE:
                relaxed.append("superseded")
            if self.approval_statuses != {ApprovalStatus.APPROVED}:
                relaxed.append("approval_statuses")
            if self.usage_permissions is not None and self.usage_permissions != {UsagePermission.EXTERNAL_MARKETING_OK}:
                relaxed.append("usage_permissions")
            if self.access is not None and self.access != {AccessClassification.PUBLIC}:
                relaxed.append("access")
            if relaxed:
                raise EvidencePolicyError(
                    "External-marketing retrieval cannot be relaxed: only approved, PUBLIC, non-superseded evidence "
                    "with usage_permission EXTERNAL_MARKETING_OK may be returned.", {"relaxed_filters": relaxed})
        if self.audience == Audience.EVALUATION:
            if not is_evaluation_scope(scope.key):
                raise EvidencePolicyError("EVALUATION retrieval is only possible inside an evaluation scope (product:eval-...).",
                                          {"scope": scope.key})
            if self.superseded != SupersededMode.EXCLUDE or self.approval_statuses != {ApprovalStatus.APPROVED} or self.usage_permissions \
                    or self.access:
                raise EvidencePolicyError("EVALUATION retrieval cannot be relaxed or re-filtered by approval, permission or access.")
        self.limit = max(1, min(int(self.limit), 500))
        self.offset = max(0, int(self.offset))
        return scope


@dataclass
class EvidenceChunk:
    chunk_id: uuid.UUID
    chunk_index: int
    content: str
    heading_path: List[str]
    page_start: Optional[int]
    page_end: Optional[int]
    content_hash: str
    provenance_class: str
    document: Dict[str, Any]
    citation: Dict[str, Any]


def _visible(principal: Optional[Principal]):
    """Access-classification visibility for INTERNAL queries. RESTRICTED only for reviewers and the creator; with no
    principal at all (a system caller) RESTRICTED is never returned."""
    if principal is not None and principal.has_role(Role.KNOWLEDGE_REVIEWER):
        return True
    if principal is None:
        return KnowledgeSource.access_classification != AccessClassification.RESTRICTED.value
    return or_(KnowledgeSource.access_classification != AccessClassification.RESTRICTED.value,
               KnowledgeSource.created_by == principal.user_id)


def build_evidence_statement(q: EvidenceQuery, principal: Optional[Principal] = None):
    """The SQL that selects governed chunks. Reusable by the Milestone-4 vector search (add ORDER BY similarity)."""
    scope = q.validate()
    stmt = (
        select(DocumentChunk, Document, KnowledgeSource)
        .join(Document, (Document.id == DocumentChunk.document_id) & (Document.scope_key == DocumentChunk.scope_key))
        .join(KnowledgeSource, (KnowledgeSource.id == Document.source_id) & (KnowledgeSource.scope_key == Document.scope_key))
        .where(DocumentChunk.scope_key == scope.key,                       # brand-scope isolation: never cross scopes
               Document.status == DocumentStatus.PROCESSED.value)
    )
    external = q.audience == Audience.EXTERNAL_MARKETING
    if q.audience == Audience.EVALUATION:
        authorized = exists().where(EvaluationAuthorization.subject_id == Document.id, EvaluationAuthorization.scope_key == Document.scope_key,
                                    EvaluationAuthorization.subject_type == EvaluationSubject.DOCUMENT.value,
                                    EvaluationAuthorization.revoked_at.is_(None))
        stmt = stmt.where(authorized,
                          Document.approval_status != ApprovalStatus.REJECTED.value,
                          KnowledgeSource.approval_status != ApprovalStatus.REJECTED.value,
                          KnowledgeSource.access_classification == AccessClassification.PUBLIC.value,
                          Document.provenance_class == ProvenanceClass.PUBLIC_CRAWLED.value,
                          DocumentChunk.provenance_class == ProvenanceClass.PUBLIC_CRAWLED.value,
                          Document.superseded_at.is_(None))
    elif external:
        stmt = stmt.where(
            Document.approval_status == ApprovalStatus.APPROVED.value,
            KnowledgeSource.approval_status == ApprovalStatus.APPROVED.value,
            Document.usage_permission == UsagePermission.EXTERNAL_MARKETING_OK.value,
            KnowledgeSource.access_classification == AccessClassification.PUBLIC.value,
            Document.superseded_at.is_(None))
    else:
        stmt = stmt.where(Document.approval_status.in_([a.value for a in q.approval_statuses]),
                          KnowledgeSource.approval_status != ApprovalStatus.REJECTED.value, _visible(principal))
        if q.usage_permissions:
            stmt = stmt.where(Document.usage_permission.in_([u.value for u in q.usage_permissions]))
        if q.access:
            stmt = stmt.where(KnowledgeSource.access_classification.in_([a.value for a in q.access]))
        if q.superseded == SupersededMode.EXCLUDE:
            stmt = stmt.where(Document.superseded_at.is_(None))
        elif q.superseded == SupersededMode.ONLY:
            stmt = stmt.where(Document.superseded_at.is_not(None))
    if q.provenance:
        values = [p.value for p in q.provenance]
        stmt = stmt.where(DocumentChunk.provenance_class.in_(values), Document.provenance_class.in_(values))
    if q.categories:
        stmt = stmt.where(Document.document_category.in_([c.value for c in q.categories]))
    if q.client_entity_id:
        stmt = stmt.where(Document.client_entity_id == q.client_entity_id)
    if q.industry:
        stmt = stmt.where(Document.industry == q.industry)
    if q.document_ids:
        stmt = stmt.where(Document.id.in_(list(q.document_ids)))
    if q.search_terms:
        terms = [t for t in (re.sub(r"[^\w\-]", "", t).strip("-") for t in q.search_terms) if t and t.lower() != "or"][:40]
        if terms:
            tsq = func.websearch_to_tsquery("english", " or ".join(terms))
            tsv = func.to_tsvector("english", DocumentChunk.content)        # matches the GIN index in migration 0011
            return (stmt.where(tsv.op("@@")(tsq))
                    .order_by(func.ts_rank_cd(tsv, tsq).desc(), Document.id, DocumentChunk.chunk_index)
                    .limit(q.limit).offset(q.offset))
    return stmt.order_by(Document.document_date.desc().nulls_last(), Document.created_at, Document.id,
                         DocumentChunk.chunk_index).limit(q.limit).offset(q.offset)


def _to_evidence(chunk: DocumentChunk, doc: Document, src: KnowledgeSource) -> EvidenceChunk:
    document = {
        "id": str(doc.id), "title": doc.title, "original_filename": doc.original_filename, "category": doc.document_category,
        "client_entity_id": str(doc.client_entity_id) if doc.client_entity_id else None, "industry": doc.industry,
        "document_date": doc.document_date.isoformat() if doc.document_date else None, "version_label": doc.version_label,
        "source_url": doc.source_url, "approval_status": doc.approval_status, "usage_permission": doc.usage_permission,
        "provenance_class": doc.provenance_class, "superseded": doc.superseded_at is not None,
        "superseded_by_id": str(doc.superseded_by_id) if doc.superseded_by_id else None,
        "source_id": str(src.id), "source_type": src.source_type, "access_classification": src.access_classification,
        "trust_class": src.trust_class,
    }
    # A citation is everything needed to point a reader at the exact evidence. Verbatim quotes must come from `content`.
    citation = {
        "document_id": document["id"], "title": doc.title, "original_filename": doc.original_filename,
        "source_id": document["source_id"], "source_type": src.source_type, "provenance_class": doc.provenance_class,
        "version_label": doc.version_label, "document_date": document["document_date"], "source_url": doc.source_url,
        "page_start": chunk.page_start, "page_end": chunk.page_end, "heading_path": list(chunk.heading_path or []),
        "chunk_index": chunk.chunk_index, "content_hash": chunk.content_hash, "document_content_hash": doc.content_hash,
    }
    return EvidenceChunk(chunk_id=chunk.id, chunk_index=chunk.chunk_index, content=chunk.content,
                         heading_path=list(chunk.heading_path or []), page_start=chunk.page_start, page_end=chunk.page_end,
                         content_hash=chunk.content_hash, provenance_class=chunk.provenance_class, document=document,
                         citation=citation)


async def retrieve_evidence(session: AsyncSession, query: EvidenceQuery, principal: Optional[Principal] = None) -> List[EvidenceChunk]:
    rows = (await session.execute(build_evidence_statement(query, principal))).all()
    return [_to_evidence(c, d, s) for c, d, s in rows]
