"""Claim extraction, SUBJECT attribution and per-subject conflict flagging.

IMPORTANT: this FLAGS differences for human review. It never decides which value is right and never verifies a
claim. Crucially, a claim is only ever compared with claims about the SAME SUBJECT:

  * COMPANY   - the company itself ("we", registered company name, or an official company website's own voice)
  * CLIENT    - a registered client entity (explicit mention in the sentence, or the document is about that client)
  * PRODUCT   - a registered product entity, or any claim inside a product brand scope
  * INDUSTRY  - an industry-level statistic ("the sector ...") in a document tagged with that industry
  * AMBIGUOUS - the subject cannot be determined from registered entities / document metadata. It is NEVER put
                into a conflict (a client's "10 countries" must not conflict with the company's "30 countries");
                it is stored with an OPEN review item so a human can assign the subject or dismiss it.

Attribution never invents an entity: only names/aliases registered in ``knowledge_entities`` are recognised.
"""
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.brain.ingestion.chunking import split_sentences
from app.models.crawl import ClaimConflict
from app.models.knowledge import (
    ClaimReviewStatus, ClaimSubjectType, Document, DocumentChunk, DocumentClaim, DocumentStatus, EntityType,
    KnowledgeEntity, KnowledgeSource, TrustClass,
)

_NUM = r"(\d{1,3}(?:,\d{3})+|\d+)"
PATTERNS = {
    "founded_year": re.compile(r"\b(?:founded|established|incorporated|since)\s+(?:in\s+)?((?:19|20)\d{2})\b", re.I),
    "employees": re.compile(rf"\b{_NUM}\s*(\+)?\s*(?:employees|team members|professionals|experts|consultants)\b", re.I),
    "clients": re.compile(rf"\b{_NUM}\s*(\+)?\s*(?:clients|customers)\b", re.I),
    "years_of_experience": re.compile(rf"\b{_NUM}\s*(\+)?\s*years\s+(?:of\s+)?(?:experience|in business|of excellence|of expertise)\b", re.I),
    "countries": re.compile(rf"\b{_NUM}\s*(\+)?\s*countries\b", re.I),
    "projects_delivered": re.compile(rf"\b{_NUM}\s*(\+)?\s*(?:projects|engagements|implementations)\b", re.I),
}
_MAX_PER_METRIC = 5
_SELF_REF = re.compile(r"\b(?:we|our|ours|us|we've|we're|we'll)\b", re.I)
_INDUSTRY_CUE = re.compile(r"\b(?:industry|industries|sector|vertical|market)\b", re.I)
_QUOTE_SPAN = re.compile(r"[“\"](.+?)[”\"]", re.S)
# "our client", "the customer", "a partner": a third party that is NOT named, so it cannot be mapped to an entity.
_UNNAMED_THIRD_PARTY = re.compile(r"\b(?:our|the|a|one of our|this)\s+(?:client|customer|partner)s?\b", re.I)


# ====================================================================== legacy extractor (revision.claims JSON)
def extract_claims(markdown: str) -> List[Dict[str, Any]]:
    """Simple metric/value/snippet list stored on web-page revisions (no subject: attribution happens per document)."""
    text = re.sub(r"[*_`>#]+", " ", markdown or "")
    text = re.sub(r"\s+", " ", text)
    claims, seen = [], set()
    for metric, rx in PATTERNS.items():
        count = 0
        for m in rx.finditer(text):
            try:
                value = int(m.group(1).replace(",", ""))
            except ValueError:
                continue
            at_least = bool(m.lastindex and m.lastindex >= 2 and m.group(2))
            key = (metric, value)
            if key in seen:
                continue
            seen.add(key)
            snippet = text[max(0, m.start() - 60): m.end() + 60].strip()
            claims.append({"metric": metric, "value": value, "at_least": at_least, "snippet": snippet})
            count += 1
            if count >= _MAX_PER_METRIC:
                break
    return claims


# ====================================================================== entities + attribution
def norm(text: str) -> str:
    """Lower-case and drop apostrophes so "Domino's" and "Dominos" are the same registered name."""
    return re.sub(r"\s+", " ", (text or "").lower().replace("’", "").replace("'", "")).strip()


@dataclass
class EntityRef:
    id: str
    type: str
    name: str
    slug: str
    pattern: "re.Pattern"


class EntityIndex:
    """Registered entities of ONE brand scope. Only these names/aliases are ever recognised."""

    def __init__(self, entities: Sequence[KnowledgeEntity]) -> None:
        self.refs: List[EntityRef] = []
        for e in entities:
            names = {norm(e.name), *(norm(a) for a in (e.aliases or []))} - {""}
            if names:
                alt = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
                self.refs.append(EntityRef(str(e.id), e.entity_type, e.name, e.slug, re.compile(rf"(?<!\w)(?:{alt})(?!\w)")))

    def mentioned_in(self, sentence: str) -> List[EntityRef]:
        s = norm(sentence)
        return [r for r in self.refs if r.pattern.search(s)]


@dataclass
class DocContext:
    scope_key: str
    scope_type: str                       # "corporate" | "product"
    product_key: Optional[str] = None
    client: Optional[EntityRef] = None    # the registered client this document is about (document metadata)
    industry: Optional[str] = None
    trust_class: Optional[str] = None     # web sources only


@dataclass
class Attribution:
    subject_type: str
    subject_key: Optional[str]
    subject_label: Optional[str]
    how: str
    ambiguity_reason: Optional[str] = None


def _in_quotes_self_reference(sentence: str) -> bool:
    return any(_SELF_REF.search(q) for q in _QUOTE_SPAN.findall(sentence))


def attribute_claim(sentence: str, ctx: DocContext, index: EntityIndex) -> Attribution:
    """Decide WHO a claim is about. Precedence: explicit registered entity > company self-reference > industry cue >
    document metadata (client / product scope / official company site) > AMBIGUOUS (flag for review)."""
    mentioned = index.mentioned_in(sentence)
    if len(mentioned) == 1:
        e = mentioned[0]
        return Attribution(e.type, "company" if e.type == EntityType.COMPANY.value else e.id, e.name, "EXPLICIT_ENTITY")
    if len(mentioned) > 1:
        return Attribution(ClaimSubjectType.AMBIGUOUS.value, None, None, "NONE", "MULTIPLE_SUBJECTS")
    cue = _UNNAMED_THIRD_PARTY.search(sentence)
    # self-references that are merely the "our" of "our client" do not make the company the subject
    self_refs = [m for m in _SELF_REF.finditer(sentence) if not (cue and cue.start() <= m.start() < cue.end())]
    if self_refs and (not cue or self_refs[0].start() < cue.start()):
        if _in_quotes_self_reference(sentence):   # "we ..." inside a quotation: the speaker is not the company
            return Attribution(ClaimSubjectType.AMBIGUOUS.value, None, None, "NONE", "QUOTED_SPEAKER_UNCLEAR")
        return Attribution(ClaimSubjectType.COMPANY.value, "company", None, "COMPANY_SELF_REFERENCE")
    if cue:   # the sentence is about an unnamed client/customer/partner: attribute only if the document names its client
        if ctx.client is not None:
            return Attribution(ClaimSubjectType.CLIENT.value, ctx.client.id, ctx.client.name, "DOCUMENT_CLIENT")
        return Attribution(ClaimSubjectType.AMBIGUOUS.value, None, None, "NONE", "UNNAMED_CLIENT")
    if ctx.industry and _INDUSTRY_CUE.search(sentence):
        return Attribution(ClaimSubjectType.INDUSTRY.value, ctx.industry, ctx.industry, "INDUSTRY_CUE")
    if ctx.client is not None:
        return Attribution(ClaimSubjectType.CLIENT.value, ctx.client.id, ctx.client.name, "DOCUMENT_CLIENT")
    if ctx.scope_type == "product" and ctx.product_key:
        return Attribution(ClaimSubjectType.PRODUCT.value, f"product:{ctx.product_key}", ctx.product_key, "DOCUMENT_SCOPE_PRODUCT")
    if ctx.trust_class == TrustClass.OFFICIAL_COMPANY.value:
        return Attribution(ClaimSubjectType.COMPANY.value, "company", None, "OFFICIAL_SOURCE_DEFAULT")
    return Attribution(ClaimSubjectType.AMBIGUOUS.value, None, None, "NONE", "NO_SUBJECT_CUE")


@dataclass
class ClaimMatch:
    metric: str
    value: int
    at_least: bool
    snippet: str
    sentence: str


def extract_claim_matches(text: str) -> List[ClaimMatch]:
    """Sentence-level matches (the sentence is what attribution reads)."""
    clean = re.sub(r"[*_`>#]+", " ", text or "")
    clean = re.sub(r"[ \t]+", " ", clean)
    out: List[ClaimMatch] = []
    seen = set()
    for sentence in split_sentences(clean) or [clean]:
        flat = re.sub(r"\s+", " ", sentence).strip()
        for metric, rx in PATTERNS.items():
            for m in rx.finditer(flat):
                try:
                    value = int(m.group(1).replace(",", ""))
                except ValueError:
                    continue
                key = (metric, value, flat)
                if key in seen:
                    continue
                seen.add(key)
                at_least = bool(m.lastindex and m.lastindex >= 2 and m.group(2))
                out.append(ClaimMatch(metric, value, at_least, flat[max(0, m.start() - 70): m.end() + 70].strip(), flat))
    return out


# ====================================================================== persistence
def build_context(session: Session, doc: Document, source: Optional[KnowledgeSource]) -> Tuple[DocContext, EntityIndex]:
    entities = list(session.execute(select(KnowledgeEntity).where(KnowledgeEntity.scope_key == doc.scope_key)).scalars())
    index = EntityIndex(entities)
    client = next((r for r in index.refs if doc.client_entity_id and r.id == str(doc.client_entity_id)), None)
    scope_type, _, product = doc.scope_key.partition(":")
    ctx = DocContext(scope_key=doc.scope_key, scope_type=scope_type, product_key=product or None, client=client,
                     industry=doc.industry, trust_class=source.trust_class if source else None)
    return ctx, index


def record_document_claims(session: Session, document_id: uuid.UUID) -> List[DocumentClaim]:
    """(Re)extract the claims of one PROCESSED document from its chunks and attribute each to a subject.

    Human review decisions (RESOLVED / DISMISSED) survive re-processing: they are carried over to an identical claim."""
    doc = session.get(Document, document_id)
    if doc is None:
        return []
    source = session.get(KnowledgeSource, doc.source_id)
    ctx, index = build_context(session, doc, source)
    previous = {(c.metric, c.value, (c.snippet or "")[:120]): c for c in session.execute(
        select(DocumentClaim).where(DocumentClaim.document_id == document_id)).scalars()
        if c.review_status in (ClaimReviewStatus.RESOLVED.value, ClaimReviewStatus.DISMISSED.value)}
    carry = {k: (c.review_status, c.resolved_subject_type, c.resolved_subject_key, c.resolved_subject_label, c.resolved_by,
                 c.resolved_at, c.review_note) for k, c in previous.items()}
    session.execute(delete(DocumentClaim).where(DocumentClaim.document_id == document_id))
    rows: List[DocumentClaim] = []
    seen = set()
    chunks = session.execute(select(DocumentChunk.chunk_index, DocumentChunk.content, DocumentChunk.page_start)
                             .where(DocumentChunk.document_id == document_id).order_by(DocumentChunk.chunk_index)).all()
    for chunk_index, content, page in chunks:
        per_metric: Dict[str, int] = {}
        for m in extract_claim_matches(content):
            attr = attribute_claim(m.sentence, ctx, index)
            key = (m.metric, m.value, attr.subject_type, attr.subject_key)
            if key in seen or per_metric.get(m.metric, 0) >= _MAX_PER_METRIC:
                continue
            seen.add(key)
            per_metric[m.metric] = per_metric.get(m.metric, 0) + 1
            ambiguous = attr.subject_type == ClaimSubjectType.AMBIGUOUS.value
            row = DocumentClaim(
                document_id=document_id, scope_key=doc.scope_key, chunk_index=chunk_index, page=page, metric=m.metric,
                value=m.value, at_least=m.at_least, snippet=m.snippet, subject_type=attr.subject_type,
                subject_key=attr.subject_key, subject_label=attr.subject_label, attribution=attr.how,
                ambiguity_reason=attr.ambiguity_reason,
                review_status=ClaimReviewStatus.OPEN.value if ambiguous else ClaimReviewStatus.NONE.value)
            prior = carry.get((m.metric, m.value, m.snippet[:120]))
            if prior is not None and ambiguous:
                (row.review_status, row.resolved_subject_type, row.resolved_subject_key, row.resolved_subject_label,
                 row.resolved_by, row.resolved_at, row.review_note) = prior
            rows.append(row)
    session.add_all(rows)
    session.flush()
    return rows


def effective_subject(c: DocumentClaim) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    if c.review_status == ClaimReviewStatus.RESOLVED.value and c.resolved_subject_type:
        return c.resolved_subject_type, c.resolved_subject_key, c.resolved_subject_label
    return c.subject_type, c.subject_key, c.subject_label


def update_conflicts(session: Session, scope_key: str) -> int:
    """Recompute conflicts for one brand scope from the CURRENT documents' claims, grouped by SUBJECT and metric.

    Counted: processed, non-superseded, non-rejected documents. Superseded (historical) documents never conflict
    with their replacement. AMBIGUOUS (open review) and DISMISSED claims are excluded. Returns open conflicts."""
    rows = session.execute(
        select(DocumentClaim, Document, KnowledgeSource.trust_class)
        .join(Document, (Document.id == DocumentClaim.document_id) & (Document.scope_key == DocumentClaim.scope_key))
        .join(KnowledgeSource, KnowledgeSource.id == Document.source_id)
        .where(DocumentClaim.scope_key == scope_key, Document.superseded_at.is_(None),
               Document.status == DocumentStatus.PROCESSED.value, Document.approval_status != "REJECTED")
    ).all()
    groups: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
    labels: Dict[Tuple[str, str], Optional[str]] = {}
    for claim, doc, trust in rows:
        stype, skey, slabel = effective_subject(claim)
        if claim.review_status in (ClaimReviewStatus.OPEN.value, ClaimReviewStatus.DISMISSED.value):
            continue
        if stype in (None, ClaimSubjectType.AMBIGUOUS.value) or skey is None:
            continue
        labels[(stype, skey)] = slabel
        groups.setdefault((stype, skey, claim.metric), []).append({
            "value": claim.value, "at_least": claim.at_least, "snippet": claim.snippet,
            "url": doc.source_url or doc.original_filename, "title": doc.title, "document_id": str(doc.id),
            "page_id": (doc.doc_metadata or {}).get("web_page_id"), "source_id": str(doc.source_id), "trust_class": trust,
            "provenance_class": doc.provenance_class, "page": claim.page, "attribution": claim.attribution,
            "published_at": doc.document_date.isoformat() if doc.document_date else None,
            "retrieved_at": doc.processed_at.isoformat() if doc.processed_at else None,
            "subject_type": stype, "subject_key": skey,
        })
    now = datetime.now(timezone.utc)
    existing = {(c.subject_type, c.subject_key, c.metric): c for c in session.execute(
        select(ClaimConflict).where(ClaimConflict.scope_key == scope_key)).scalars()}
    open_count = 0
    for (stype, skey, metric), occ in groups.items():
        row = existing.get((stype, skey, metric))
        if len({o["value"] for o in occ}) > 1:
            open_count += 1
            if row is None:
                session.add(ClaimConflict(scope_key=scope_key, subject_type=stype, subject_key=skey,
                                          subject_label=labels.get((stype, skey)), metric=metric, status="OPEN", occurrences=occ))
            else:
                if row.status != "OPEN":
                    row.detected_at, row.cleared_at = now, None
                row.status, row.occurrences, row.subject_label = "OPEN", occ, labels.get((stype, skey))
        elif row is not None and row.status == "OPEN":
            row.status, row.cleared_at, row.occurrences = "CLEARED", now, occ
    for key, row in existing.items():   # the claim disappeared (superseded / dismissed / re-attributed)
        if key not in groups and row.status == "OPEN":
            row.status, row.cleared_at = "CLEARED", now
    return open_count
