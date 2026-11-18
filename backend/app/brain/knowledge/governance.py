"""Knowledge governance: entity registry, document metadata, usage permission, supersession, claim review.

Three separate concepts are kept apart on purpose:
  * approval_status   - is the document accepted as KNOWLEDGE (reviewer decision)
  * usage_permission  - may it be used as EXTERNAL marketing evidence (separate decision, fail-closed default)
  * access_classification (on the source) - who may SEE it

Granting EXTERNAL_MARKETING_OK needs a reviewer who is not the document's creator, a written justification, a
PUBLIC source, and a non-rejected document. Anything more restrictive can be set by any knowledge editor.
"""
import uuid
from datetime import datetime, timezone
from typing import List, Optional, Sequence, Tuple

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import Principal, Role
from app.core.exceptions import (
    AuthorizationError, ConflictError, DomainValidationError, NotFoundError, SeparationOfDutiesError,
)
from app.core.logging import logger
from app.brain.crawler.claims import norm, record_document_claims, update_conflicts
from app.brain.knowledge.service import KnowledgeService
from app.models.crawl import WebPageRevision
from app.models.knowledge import (
    AccessClassification, ApprovalStatus, ClaimReviewStatus, ClaimSubjectType, Document, DocumentClaim, DocumentStatus,
    EntityType, KnowledgeEntity, KnowledgeSource, UsagePermission,
)
from app.schemas.brand import BrandScope
from app.schemas.knowledge import (
    ClaimResolve, DocumentMetadataUpdate, EntityCreate, EntityUpdate, SourceAccessUpdate, SupersedeRequest,
    UsagePermissionUpdate, slugify,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _recompute(scope_key: str, document_id: Optional[uuid.UUID] = None):
    def run(sync_session):
        if document_id is not None:
            record_document_claims(sync_session, document_id)
        update_conflicts(sync_session, scope_key)
    return run


class GovernanceService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.knowledge = KnowledgeService(session)

    # ================================================================== entities
    async def _names_in_scope(self, scope_key: str, exclude_id: Optional[uuid.UUID] = None) -> dict:
        taken = {}
        for e in (await self.session.execute(select(KnowledgeEntity).where(KnowledgeEntity.scope_key == scope_key))).scalars():
            if e.id == exclude_id:
                continue
            for n in {norm(e.name), *(norm(a) for a in (e.aliases or []))}:
                if n:
                    taken[n] = e.name
        return taken

    async def create_entity(self, data: EntityCreate, p: Principal) -> KnowledgeEntity:
        taken = await self._names_in_scope(data.scope)
        clashes = sorted({taken[norm(n)] for n in [data.name, *data.aliases] if norm(n) in taken})
        if clashes:   # a name/alias that two entities share could never be attributed reliably: refuse, do not guess
            raise ConflictError("A name or alias is already registered for another entity in this scope.",
                                {"code": "ENTITY_NAME_CLASH", "clashes_with": clashes})
        parsed = BrandScope.parse(data.scope)
        entity = KnowledgeEntity(scope_key=parsed.key, entity_type=data.entity_type.value, name=data.name,
                                 slug=slugify(data.name), aliases=data.aliases, created_by=p.user_id)
        self.session.add(entity)
        try:
            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            raise ConflictError("An entity of this type with the same name already exists in this scope.",
                                {"code": "ENTITY_EXISTS", "slug": slugify(data.name)})
        await self.session.refresh(entity)
        return entity

    async def get_entity(self, entity_id: uuid.UUID) -> KnowledgeEntity:
        entity = await self.session.get(KnowledgeEntity, entity_id)
        if entity is None:
            raise NotFoundError("Entity not found.", {"id": str(entity_id)})
        return entity

    async def list_entities(self, scope: Optional[str] = None, entity_type: Optional[EntityType] = None,
                            limit: int = 100, offset: int = 0) -> List[KnowledgeEntity]:
        stmt = select(KnowledgeEntity)
        if scope:
            stmt = stmt.where(KnowledgeEntity.scope_key == KnowledgeService._scope_key(scope))
        if entity_type:
            stmt = stmt.where(KnowledgeEntity.entity_type == entity_type.value)
        return list((await self.session.execute(stmt.order_by(KnowledgeEntity.scope_key, KnowledgeEntity.entity_type,
                                                              KnowledgeEntity.name).limit(limit).offset(offset))).scalars())

    async def update_entity(self, entity_id: uuid.UUID, data: EntityUpdate, p: Principal) -> KnowledgeEntity:
        entity = await self.get_entity(entity_id)
        name = data.name if data.name is not None else entity.name
        aliases = list(dict.fromkeys(a.strip() for a in (data.aliases if data.aliases is not None else entity.aliases) if a.strip()))
        taken = await self._names_in_scope(entity.scope_key, exclude_id=entity.id)
        clashes = sorted({taken[norm(n)] for n in [name, *aliases] if norm(n) in taken})
        if clashes:
            raise ConflictError("A name or alias is already registered for another entity in this scope.",
                                {"code": "ENTITY_NAME_CLASH", "clashes_with": clashes})
        entity.name, entity.aliases = name, aliases     # slug (identity) never changes
        await self.session.commit()
        await self.session.refresh(entity)
        return entity

    async def _entity_in_scope(self, entity_id: uuid.UUID, scope_key: str, expected: Optional[EntityType] = None) -> KnowledgeEntity:
        entity = await self.session.get(KnowledgeEntity, entity_id)
        if entity is None or entity.scope_key != scope_key:
            raise DomainValidationError("The entity does not exist in this document's brand scope.",
                                        {"entity_id": str(entity_id), "scope": scope_key})
        if expected is not None and entity.entity_type != expected.value:
            raise DomainValidationError(f"The entity must be of type {expected.value}.",
                                        {"entity_id": str(entity_id), "entity_type": entity.entity_type})
        return entity

    # ================================================================== documents
    async def _doc_for_update(self, document_id: uuid.UUID, p: Principal) -> Document:
        visible = await self.knowledge.get_document(document_id, p)      # classification visibility (404 if hidden)
        return (await self.session.execute(select(Document).where(Document.id == visible.id).with_for_update())).scalar_one()

    async def update_metadata(self, document_id: uuid.UUID, data: DocumentMetadataUpdate, p: Principal) -> Document:
        doc = await self._doc_for_update(document_id, p)
        fields = data.model_fields_set
        recompute = False
        if "title" in fields and data.title:
            doc.title = data.title[:300]
        if "document_category" in fields:
            doc.document_category = data.document_category.value if data.document_category else None
        if "client_entity_id" in fields:
            if data.client_entity_id is not None:
                await self._entity_in_scope(data.client_entity_id, doc.scope_key, EntityType.CLIENT)
            recompute = recompute or doc.client_entity_id != data.client_entity_id
            doc.client_entity_id = data.client_entity_id
        if "industry" in fields:
            recompute = recompute or doc.industry != data.industry
            doc.industry = data.industry
        if "document_date" in fields:
            doc.document_date = data.document_date
        if "version_label" in fields:
            doc.version_label = data.version_label
        if "source_url" in fields:
            doc.source_url = data.source_url
        await self.session.flush()
        if recompute and doc.status == DocumentStatus.PROCESSED.value:   # attribution depends on client / industry
            await self.session.run_sync(_recompute(doc.scope_key, doc.id))
        await self.session.commit()
        await self.session.refresh(doc)
        return doc

    async def set_usage_permission(self, document_id: uuid.UUID, data: UsagePermissionUpdate, p: Principal) -> Document:
        doc = await self._doc_for_update(document_id, p)
        new = data.usage_permission
        note = (data.note or "").strip()
        if new == UsagePermission.EXTERNAL_MARKETING_OK:
            if not p.has_role(Role.KNOWLEDGE_REVIEWER):
                raise AuthorizationError("Only a knowledge reviewer may grant EXTERNAL_MARKETING_OK.",
                                         {"required_role": Role.KNOWLEDGE_REVIEWER.value})
            if doc.created_by == p.user_id:
                raise SeparationOfDutiesError("Separation of duties: the creator cannot grant external-marketing permission "
                                              "for their own document.", {"id": str(doc.id), "action": "grant_external_marketing"})
            if doc.approval_status == ApprovalStatus.REJECTED.value:
                raise ConflictError("A rejected document cannot be cleared for external marketing.",
                                    {"code": "DOCUMENT_REJECTED", "id": str(doc.id)})
            if not note:
                raise DomainValidationError("A justification or approval reference (note) is required to grant "
                                            "EXTERNAL_MARKETING_OK.")
            source = await self.session.get(KnowledgeSource, doc.source_id)
            if source.access_classification != AccessClassification.PUBLIC.value:
                raise ConflictError("External marketing use requires a PUBLIC source; reclassify the source first.",
                                    {"code": "ACCESS_NOT_PUBLIC", "access_classification": source.access_classification})
        doc.usage_permission = new.value
        doc.usage_permission_set_by, doc.usage_permission_set_at = p.user_id, _now()
        doc.usage_permission_note = note or None
        await self.session.commit()
        await self.session.refresh(doc)
        logger.info(f"[governance] usage_permission of document {doc.id} set to {new.value} by {p.user_id}")
        return doc

    # ---------------------------------------------------------------- supersession
    async def _managed_by_crawler(self, document_id: uuid.UUID) -> bool:
        return (await self.session.execute(select(WebPageRevision.id).where(WebPageRevision.document_id == document_id).limit(1))).first() is not None

    async def supersede(self, new_id: uuid.UUID, data: SupersedeRequest, p: Principal) -> Tuple[Document, List[Document]]:
        """Make the newer, APPROVED, processed document ``new_id`` replace older ones. The old documents (and chunks)
        stay available as history; default retrieval simply excludes them."""
        new = await self._doc_for_update(new_id, p)
        if new.approval_status != ApprovalStatus.APPROVED.value:
            raise ConflictError("Only an APPROVED document can supersede others.",
                                {"code": "NEW_VERSION_NOT_APPROVED", "approval_status": new.approval_status})
        if new.status != DocumentStatus.PROCESSED.value:
            raise ConflictError("The replacement document must be fully processed first.",
                                {"code": "NEW_VERSION_NOT_PROCESSED", "status": new.status})
        if new.superseded_at is not None:
            raise ConflictError("The replacement document is itself superseded.", {"code": "NEW_VERSION_SUPERSEDED"})
        ids = list(dict.fromkeys(data.document_ids))
        if new.id in ids:
            raise DomainValidationError("A document cannot supersede itself.", {"id": str(new.id)})
        olds: List[Document] = []
        for oid in ids:
            old = await self._doc_for_update(oid, p)
            if old.scope_key != new.scope_key:
                raise DomainValidationError("Superseded documents must belong to the same brand scope.",
                                            {"old_scope": old.scope_key, "new_scope": new.scope_key})
            if old.superseded_at is not None:
                raise ConflictError("A document is already superseded.", {"code": "ALREADY_SUPERSEDED", "id": str(old.id),
                                                                         "superseded_by_id": str(old.superseded_by_id) if old.superseded_by_id else None})
            if await self._managed_by_crawler(old.id):
                raise ConflictError("Crawled page versions are superseded automatically by the crawler.",
                                    {"code": "MANAGED_BY_CRAWLER", "id": str(old.id)})
            if new.document_date and old.document_date and new.document_date < old.document_date:
                raise DomainValidationError("The replacement must not be older than the document it replaces.",
                                            {"code": "NOT_NEWER", "new_date": new.document_date.isoformat(),
                                             "old_date": old.document_date.isoformat()})
            olds.append(old)
        now = _now()
        for old in olds:
            old.superseded_at, old.superseded_by_id = now, new.id
            old.supersession_reason = (data.reason or "Superseded by a newer approved version").strip()
        await self.session.flush()
        await self.session.run_sync(_recompute(new.scope_key))        # historical claims leave the conflict set
        await self.session.commit()
        await self.session.refresh(new)
        for old in olds:
            await self.session.refresh(old)
        return new, olds

    async def unsupersede(self, document_id: uuid.UUID, reason: Optional[str], p: Principal) -> Document:
        doc = await self._doc_for_update(document_id, p)
        if doc.superseded_at is None:
            raise ConflictError("The document is not superseded.", {"code": "NOT_SUPERSEDED", "id": str(doc.id)})
        if await self._managed_by_crawler(doc.id):
            raise ConflictError("Crawled page versions are managed by the crawler.", {"code": "MANAGED_BY_CRAWLER", "id": str(doc.id)})
        doc.superseded_at = doc.superseded_by_id = doc.supersession_reason = None
        await self.session.flush()
        await self.session.run_sync(_recompute(doc.scope_key))
        await self.session.commit()
        await self.session.refresh(doc)
        logger.info(f"[governance] document {doc.id} restored from superseded by {p.user_id}: {reason or ''}")
        return doc

    # ================================================================== sources: access classification
    async def set_source_access(self, source_id: uuid.UUID, data: SourceAccessUpdate, p: Principal) -> KnowledgeSource:
        src = await self.knowledge.get_source(source_id, p)
        src = (await self.session.execute(select(KnowledgeSource).where(KnowledgeSource.id == src.id).with_for_update())).scalar_one()
        previous, src.access_classification = src.access_classification, data.access_classification.value
        await self.session.commit()
        await self.session.refresh(src)
        logger.info(f"[governance] source {src.id} access {previous} -> {src.access_classification} by {p.user_id}: {data.note or ''}")
        return src

    # ================================================================== ambiguous-claim review
    async def list_claim_reviews(self, p: Principal, scope: Optional[str] = None, status: Optional[ClaimReviewStatus] = None,
                                 limit: int = 100, offset: int = 0) -> List[DocumentClaim]:
        stmt = (select(DocumentClaim)
                .join(Document, (Document.id == DocumentClaim.document_id) & (Document.scope_key == DocumentClaim.scope_key))
                .join(KnowledgeSource, KnowledgeSource.id == Document.source_id)
                .where(self.knowledge._visible_clause(p), DocumentClaim.review_status != ClaimReviewStatus.NONE.value))
        stmt = stmt.where(DocumentClaim.review_status == (status or ClaimReviewStatus.OPEN).value)
        if scope:
            stmt = stmt.where(DocumentClaim.scope_key == KnowledgeService._scope_key(scope))
        return list((await self.session.execute(stmt.order_by(DocumentClaim.created_at, DocumentClaim.id).limit(limit).offset(offset))).scalars())

    async def resolve_claim(self, claim_id: uuid.UUID, data: ClaimResolve, p: Principal) -> DocumentClaim:
        claim = (await self.session.execute(select(DocumentClaim).where(DocumentClaim.id == claim_id).with_for_update())).scalar_one_or_none()
        if claim is None:
            raise NotFoundError("Claim not found.", {"id": str(claim_id)})
        await self.knowledge.get_document(claim.document_id, p)           # visibility
        if claim.subject_type != ClaimSubjectType.AMBIGUOUS.value or claim.review_status != ClaimReviewStatus.OPEN.value:
            raise ConflictError("Only OPEN ambiguous claims can be resolved.",
                                {"code": "CLAIM_NOT_OPEN", "review_status": claim.review_status})
        if data.action == "DISMISS":
            claim.review_status = ClaimReviewStatus.DISMISSED.value
        else:
            stype = data.subject_type
            if stype == "COMPANY":
                key, label = "company", None
            elif stype in ("CLIENT", "PRODUCT"):
                ent = await self._entity_in_scope(data.entity_id, claim.scope_key, EntityType(stype))
                key, label = str(ent.id), ent.name
            else:
                key = label = slugify(data.industry or "")
            claim.review_status = ClaimReviewStatus.RESOLVED.value
            claim.resolved_subject_type, claim.resolved_subject_key, claim.resolved_subject_label = stype, key, label
        claim.resolved_by, claim.resolved_at, claim.review_note = p.user_id, _now(), data.note
        await self.session.flush()
        await self.session.run_sync(_recompute(claim.scope_key))
        await self.session.commit()
        await self.session.refresh(claim)
        return claim
