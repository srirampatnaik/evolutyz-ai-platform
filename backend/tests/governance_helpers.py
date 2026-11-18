"""Fast builders for governance tests: sources, entities and PROCESSED documents with chunks (placeholder content only)."""
import hashlib
import uuid
from datetime import date
from typing import List, Optional, Sequence

from app.brain.crawler.claims import record_document_claims, update_conflicts
from app.database.session import SyncSessionLocal
from app.models.knowledge import Document, DocumentChunk, KnowledgeEntity, KnowledgeSource

SCOPE = "corporate"


def make_entity(name: str, entity_type: str = "CLIENT", aliases: Sequence[str] = (), scope: str = SCOPE) -> uuid.UUID:
    from app.schemas.knowledge import slugify

    with SyncSessionLocal() as s:
        e = KnowledgeEntity(scope_key=scope, entity_type=entity_type, name=name, slug=slugify(name), aliases=list(aliases),
                            created_by="seed")
        s.add(e); s.commit()
        return e.id


def make_gov_source(*, scope: str = SCOPE, access: str = "PUBLIC", approval: str = "APPROVED", stype: str = "INTERNAL_DOCUMENT",
                    trust: Optional[str] = None, created_by: str = "erin") -> uuid.UUID:
    scope_type, _, product = scope.partition(":")
    with SyncSessionLocal() as s:
        src = KnowledgeSource(title=f"src-{uuid.uuid4().hex[:6]}", source_type=stype, scope_key=scope, scope_type=scope_type,
                              product_key=product or None, access_classification=access, approval_status=approval,
                              created_by=created_by, trust_class=trust)
        s.add(src); s.commit()
        return src.id


def make_doc(*, texts: Sequence[str] = ("Placeholder knowledge text for governance tests.",), scope: str = SCOPE,
             source_id: Optional[uuid.UUID] = None, access: str = "PUBLIC", source_approval: str = "APPROVED",
             approval: str = "APPROVED", permission: str = "UNDETERMINED", provenance: str = "INTERNAL_CURATED",
             category: Optional[str] = None, client: Optional[uuid.UUID] = None, industry: Optional[str] = None,
             doc_date: Optional[date] = None, version: Optional[str] = None, title: Optional[str] = None,
             superseded_by: Optional[uuid.UUID] = None, status: str = "PROCESSED", created_by: str = "erin",
             trust: Optional[str] = None, claims: bool = False, stype: str = "INTERNAL_DOCUMENT") -> uuid.UUID:
    """Create a document (default: PROCESSED) with one chunk per text. ``claims=True`` also records its claims."""
    sid = source_id or make_gov_source(scope=scope, access=access, approval=source_approval, trust=trust,
                                       stype=stype, created_by=created_by)
    from datetime import datetime, timezone

    with SyncSessionLocal() as s:
        doc = Document(
            source_id=sid, scope_key=scope, title=title or f"doc-{uuid.uuid4().hex[:6]}", original_filename="file.pdf",
            file_kind="PDF", content_type="application/pdf", size_bytes=10,
            content_hash=hashlib.sha256(uuid.uuid4().bytes).hexdigest(), storage_backend="local",
            storage_key=f"k/{uuid.uuid4().hex}", status=status, approval_status=approval, usage_permission=permission,
            provenance_class=provenance, document_category=category, client_entity_id=client, industry=industry,
            document_date=doc_date, version_label=version, doc_metadata={}, created_by=created_by, chunk_count=len(texts),
            processed_at=datetime.now(timezone.utc) if status == "PROCESSED" else None,
            source_url="https://www.testco.example/doc" if provenance == "PUBLIC_CRAWLED" else None)
        s.add(doc); s.flush()
        for i, text in enumerate(texts):
            s.add(DocumentChunk(document_id=doc.id, scope_key=scope, chunk_index=i, content=text, heading_path=[f"H{i}"],
                                page_start=i + 1, page_end=i + 1, char_count=len(text), token_estimate=max(1, len(text) // 4),
                                content_hash=hashlib.sha256(f"{doc.id}{i}".encode()).hexdigest(), chunk_metadata={},
                                provenance_class=provenance))
        s.flush()
        if superseded_by is not None:
            from sqlalchemy import update

            s.execute(update(Document).where(Document.id == doc.id).values(
                superseded_at=datetime.now(timezone.utc), superseded_by_id=superseded_by))
        if claims:
            record_document_claims(s, doc.id)
        s.commit()
        return doc.id


def refresh_conflicts(scope: str = SCOPE) -> int:
    with SyncSessionLocal() as s:
        n = update_conflicts(s, scope)
        s.commit()
        return n


def doc_row(doc_id: uuid.UUID) -> Document:
    with SyncSessionLocal() as s:
        d = s.get(Document, doc_id)
        s.expunge(d)
        return d
