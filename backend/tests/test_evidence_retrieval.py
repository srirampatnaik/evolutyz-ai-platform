"""Governed retrieval: external-marketing fail-closed rules, filters, restricted documents, historical versions, citations."""
import uuid
from datetime import date

import pytest
from httpx import AsyncClient

from app.brain.retrieval import (
    Audience, EvidenceQuery, SupersededMode, build_evidence_statement, retrieve_evidence,
)
from app.core.auth import Principal, Role
from app.core.exceptions import EvidencePolicyError
from app.models.knowledge import (
    AccessClassification, ApprovalStatus, DocumentCategory, ProvenanceClass, UsagePermission,
)
from tests.governance_helpers import make_doc, make_entity, make_gov_source
from tests.knowledge_helpers import BASE, EDITOR, EDITOR2, REVIEWER

OK = "EXTERNAL_MARKETING_OK"
EDITOR_P = Principal("erin", frozenset({Role.KNOWLEDGE_EDITOR}))
EDITOR2_P = Principal("evan", frozenset({Role.KNOWLEDGE_EDITOR}))
REVIEWER_P = Principal("rhea", frozenset({Role.KNOWLEDGE_REVIEWER}))


def qualifying(**kw):
    """A document that satisfies EVERY external-marketing requirement."""
    return make_doc(permission=OK, approval="APPROVED", source_approval="APPROVED", access="PUBLIC", **kw)


async def contents(session, query, principal=None):
    return [c.content for c in await retrieve_evidence(session, query, principal)]


# ====================================================================== external marketing: every rule individually
async def test_a_fully_qualified_document_is_returned_for_external_marketing(db_session):
    doc = qualifying(texts=["Qualified evidence."])
    items = await retrieve_evidence(db_session, EvidenceQuery.external_marketing("corporate"))
    assert [i.content for i in items] == ["Qualified evidence."] and items[0].document["id"] == str(doc)


@pytest.mark.parametrize("label,kw", [
    ("approval PENDING", {"approval": "PENDING"}),
    ("approval REJECTED", {"approval": "REJECTED"}),
    ("source not approved", {"source_approval": "PENDING"}),
    ("source rejected", {"source_approval": "REJECTED"}),
    ("INTERNAL_ONLY", {"permission": "INTERNAL_ONLY"}),
    ("REQUIRES_CLIENT_APPROVAL", {"permission": "REQUIRES_CLIENT_APPROVAL"}),
    ("UNDETERMINED", {"permission": "UNDETERMINED"}),
    ("access INTERNAL", {"access": "INTERNAL"}),
    ("access CONFIDENTIAL", {"access": "CONFIDENTIAL"}),
    ("access RESTRICTED", {"access": "RESTRICTED"}),
    ("not processed", {"status": "PENDING"}),
    ("processing failed", {"status": "FAILED"}),
])
async def test_each_requirement_is_individually_mandatory_for_external_marketing(db_session, label, kw):
    base = dict(permission=OK, approval="APPROVED", source_approval="APPROVED", access="PUBLIC")
    make_doc(texts=["good"], **base)
    make_doc(texts=[f"excluded: {label}"], **{**base, **kw})
    assert await contents(db_session, EvidenceQuery.external_marketing("corporate")) == ["good"]


async def test_superseded_documents_are_never_external_marketing_evidence(db_session):
    new = qualifying(texts=["current"])
    make_doc(texts=["historical"], permission=OK, approval="APPROVED", superseded_by=new)
    assert await contents(db_session, EvidenceQuery.external_marketing("corporate")) == ["current"]


async def test_approved_does_not_mean_permitted(db_session):
    make_doc(texts=["approved but undetermined"], approval="APPROVED", permission="UNDETERMINED", access="PUBLIC")
    make_doc(texts=["approved internal only"], approval="APPROVED", permission="INTERNAL_ONLY", access="PUBLIC")
    make_doc(texts=["approved needs client"], approval="APPROVED", permission="REQUIRES_CLIENT_APPROVAL", access="PUBLIC")
    assert await contents(db_session, EvidenceQuery.external_marketing("corporate")) == []


async def test_permitted_does_not_mean_approved(db_session):
    make_doc(texts=["permitted but pending"], approval="PENDING", permission=OK, access="PUBLIC")
    assert await contents(db_session, EvidenceQuery.external_marketing("corporate")) == []


async def test_revoking_permission_takes_effect_immediately(db_session):
    from sqlalchemy import update
    from app.database.session import SyncSessionLocal
    from app.models.knowledge import Document

    doc = qualifying(texts=["revocable"])
    assert await contents(db_session, EvidenceQuery.external_marketing("corporate")) == ["revocable"]
    with SyncSessionLocal() as s:                      # chunk rows are untouched: the document's CURRENT state decides
        s.execute(update(Document).where(Document.id == doc).values(usage_permission="REQUIRES_CLIENT_APPROVAL")); s.commit()
    assert await contents(db_session, EvidenceQuery.external_marketing("corporate")) == []


async def test_reclassifying_the_source_removes_evidence_from_external_retrieval(db_session):
    from sqlalchemy import update
    from app.database.session import SyncSessionLocal
    from app.models.knowledge import KnowledgeSource

    src = make_gov_source(access="PUBLIC")
    qualifying_doc = make_doc(texts=["was public"], source_id=src, permission=OK)
    assert await contents(db_session, EvidenceQuery.external_marketing("corporate")) == ["was public"]
    with SyncSessionLocal() as s:
        s.execute(update(KnowledgeSource).where(KnowledgeSource.id == src).values(access_classification="CONFIDENTIAL")); s.commit()
    assert await contents(db_session, EvidenceQuery.external_marketing("corporate")) == []


# ====================================================================== external queries cannot be relaxed
@pytest.mark.parametrize("relax", [
    {"superseded": SupersededMode.INCLUDE}, {"superseded": SupersededMode.ONLY},
    {"approval_statuses": {ApprovalStatus.PENDING}}, {"approval_statuses": {ApprovalStatus.APPROVED, ApprovalStatus.PENDING}},
    {"usage_permissions": {UsagePermission.UNDETERMINED}}, {"usage_permissions": {UsagePermission.INTERNAL_ONLY, UsagePermission.EXTERNAL_MARKETING_OK}},
    {"usage_permissions": {UsagePermission.REQUIRES_CLIENT_APPROVAL}},
    {"access": {AccessClassification.INTERNAL}}, {"access": {AccessClassification.PUBLIC, AccessClassification.CONFIDENTIAL}},
])
async def test_external_marketing_queries_cannot_relax_the_rules(db_session, relax):
    qualifying(texts=["x"])
    with pytest.raises(EvidencePolicyError) as exc:
        await retrieve_evidence(db_session, EvidenceQuery.external_marketing("corporate", **relax))
    assert exc.value.code == "EVIDENCE_POLICY_VIOLATION" and exc.value.details["relaxed_filters"]


async def test_restating_the_mandatory_rules_is_allowed(db_session):
    qualifying(texts=["x"])
    q = EvidenceQuery.external_marketing("corporate", approval_statuses={ApprovalStatus.APPROVED},
                                         usage_permissions={UsagePermission.EXTERNAL_MARKETING_OK}, access={AccessClassification.PUBLIC})
    assert await contents(db_session, q) == ["x"]


def test_external_statement_contains_every_governance_predicate_and_internal_does_not_hardcode_them():
    where = lambda q: str(build_evidence_statement(q).whereclause)  # noqa: E731  (the FILTER predicates only)
    external = where(EvidenceQuery.external_marketing("corporate"))
    for needle in ("documents.usage_permission", "documents.superseded_at IS NULL", "documents.approval_status",
                   "knowledge_sources.approval_status", "knowledge_sources.access_classification", "document_chunks.scope_key",
                   "documents.status"):
        assert needle in external, needle
    internal = where(EvidenceQuery(scope="corporate", audience=Audience.INTERNAL))
    assert "documents.usage_permission" not in internal             # INTERNAL does not require external permission
    assert "documents.superseded_at IS NULL" in internal            # ...but still excludes historical versions by default
    assert "document_chunks.scope_key" in internal                  # and is always scope-bound


def test_the_default_audience_is_external_and_fail_closed():
    assert EvidenceQuery(scope="corporate").audience == Audience.EXTERNAL_MARKETING


@pytest.mark.parametrize("scope", ["", "everything", "product:", "Product:X", "corporate:x"])
async def test_invalid_scopes_are_rejected(db_session, scope):
    with pytest.raises(EvidencePolicyError):
        await retrieve_evidence(db_session, EvidenceQuery(scope=scope))


# ====================================================================== brand scope isolation
async def test_retrieval_never_crosses_brand_scopes(db_session):
    qualifying(texts=["corporate evidence"])
    qualifying(texts=["widget evidence"], scope="product:widget")
    qualifying(texts=["gadget evidence"], scope="product:gadget")
    assert await contents(db_session, EvidenceQuery.external_marketing("corporate")) == ["corporate evidence"]
    assert await contents(db_session, EvidenceQuery.external_marketing("product:widget")) == ["widget evidence"]
    assert await contents(db_session, EvidenceQuery(scope="product:gadget", audience=Audience.INTERNAL)) == ["gadget evidence"]
    assert await contents(db_session, EvidenceQuery.external_marketing("product:missing")) == []


# ====================================================================== provenance / category / client / industry filters
async def test_filters_by_provenance_category_client_industry_and_document(db_session):
    acme, globex = make_entity("Acme Foods"), make_entity("Globex")
    a = qualifying(texts=["acme case study"], category="CLIENT_CASE_STUDY", client=acme, industry="food", provenance="INTERNAL_CURATED")
    b = qualifying(texts=["globex case study"], category="CLIENT_CASE_STUDY", client=globex, industry="retail", provenance="INTERNAL_CURATED")
    c = qualifying(texts=["public company page"], category="COMPANY_INFORMATION", provenance="PUBLIC_CRAWLED")
    ext = lambda **kw: EvidenceQuery.external_marketing("corporate", **kw)  # noqa: E731
    assert sorted(await contents(db_session, ext(provenance={ProvenanceClass.INTERNAL_CURATED}))) == ["acme case study", "globex case study"]
    assert await contents(db_session, ext(provenance={ProvenanceClass.PUBLIC_CRAWLED})) == ["public company page"]
    assert sorted(await contents(db_session, ext(categories={DocumentCategory.CLIENT_CASE_STUDY}))) == ["acme case study", "globex case study"]
    assert await contents(db_session, ext(client_entity_id=acme)) == ["acme case study"]
    assert await contents(db_session, ext(industry="retail")) == ["globex case study"]
    assert await contents(db_session, ext(document_ids={c})) == ["public company page"]
    assert await contents(db_session, ext(categories={DocumentCategory.CLIENT_CASE_STUDY}, industry="food")) == ["acme case study"]
    assert await contents(db_session, ext(client_entity_id=acme, industry="retail")) == []                         # filters combine with AND
    assert len(await contents(db_session, ext())) == 3


async def test_client_specific_retrieval_does_not_leak_other_clients(db_session):
    acme, globex = make_entity("Acme Foods"), make_entity("Globex")
    qualifying(texts=["only acme"], client=acme)
    qualifying(texts=["only globex"], client=globex)
    qualifying(texts=["no client"])
    assert await contents(db_session, EvidenceQuery.external_marketing("corporate", client_entity_id=globex)) == ["only globex"]


# ====================================================================== restricted / access classification (INTERNAL audience)
async def test_restricted_documents_are_visible_only_to_reviewers_and_their_creator(db_session):
    make_doc(texts=["restricted by erin"], access="RESTRICTED", approval="APPROVED", created_by="erin")
    make_doc(texts=["confidential"], access="CONFIDENTIAL", approval="APPROVED")
    make_doc(texts=["internal"], access="INTERNAL", approval="APPROVED")
    q = lambda: EvidenceQuery(scope="corporate", audience=Audience.INTERNAL)  # noqa: E731
    assert sorted(await contents(db_session, q(), REVIEWER_P)) == ["confidential", "internal", "restricted by erin"]
    assert sorted(await contents(db_session, q(), EDITOR_P)) == ["confidential", "internal", "restricted by erin"]    # its creator
    assert sorted(await contents(db_session, q(), EDITOR2_P)) == ["confidential", "internal"]                         # someone else
    assert sorted(await contents(db_session, q(), None)) == ["confidential", "internal"]                              # a system caller: never RESTRICTED


async def test_internal_queries_can_narrow_by_access_classification(db_session):
    make_doc(texts=["public"], access="PUBLIC"); make_doc(texts=["internal"], access="INTERNAL"); make_doc(texts=["confidential"], access="CONFIDENTIAL")
    got = await contents(db_session, EvidenceQuery(scope="corporate", audience=Audience.INTERNAL, access={AccessClassification.CONFIDENTIAL}), REVIEWER_P)
    assert got == ["confidential"]


async def test_internal_queries_can_include_other_approval_statuses_and_permissions(db_session):
    make_doc(texts=["approved"], approval="APPROVED")
    make_doc(texts=["pending"], approval="PENDING")
    make_doc(texts=["rejected"], approval="REJECTED")
    make_doc(texts=["needs client"], approval="APPROVED", permission="REQUIRES_CLIENT_APPROVAL")
    q = lambda **kw: EvidenceQuery(scope="corporate", audience=Audience.INTERNAL, **kw)  # noqa: E731
    assert sorted(await contents(db_session, q(), REVIEWER_P)) == ["approved", "needs client"]                        # default: approved only
    assert await contents(db_session, q(approval_statuses={ApprovalStatus.PENDING}), REVIEWER_P) == ["pending"]
    assert await contents(db_session, q(approval_statuses={ApprovalStatus.REJECTED}), REVIEWER_P) == ["rejected"]
    assert await contents(db_session, q(usage_permissions={UsagePermission.REQUIRES_CLIENT_APPROVAL}), REVIEWER_P) == ["needs client"]


async def test_internal_only_and_client_approval_documents_never_appear_as_external_evidence(db_session):
    """The headline guarantee, end to end across every fully-approved, public document that is NOT cleared."""
    qualifying(texts=["cleared"])
    for perm in ("INTERNAL_ONLY", "REQUIRES_CLIENT_APPROVAL", "UNDETERMINED"):
        make_doc(texts=[f"approved public but {perm}"], approval="APPROVED", source_approval="APPROVED", access="PUBLIC", permission=perm)
    assert await contents(db_session, EvidenceQuery.external_marketing("corporate")) == ["cleared"]


# ====================================================================== citations / ordering / paging
async def test_every_evidence_chunk_carries_a_complete_citation(db_session):
    acme = make_entity("Acme Foods")
    doc = qualifying(texts=["First chunk.", "Second chunk."], title="Acme case study", version="Final", doc_date=date(2026, 2, 1),
                     category="CLIENT_CASE_STUDY", client=acme, provenance="INTERNAL_CURATED")
    items = await retrieve_evidence(db_session, EvidenceQuery.external_marketing("corporate"))
    assert [i.chunk_index for i in items] == [0, 1]
    c = items[1].citation
    assert c["document_id"] == str(doc) and c["title"] == "Acme case study" and c["original_filename"] == "file.pdf"
    assert c["version_label"] == "Final" and c["document_date"] == "2026-02-01" and c["provenance_class"] == "INTERNAL_CURATED"
    assert c["page_start"] == 2 and c["page_end"] == 2 and c["heading_path"] == ["H1"] and c["chunk_index"] == 1
    assert c["content_hash"] and c["document_content_hash"] and c["source_id"] and c["source_type"] == "INTERNAL_DOCUMENT"
    d = items[1].document
    assert d["category"] == "CLIENT_CASE_STUDY" and d["client_entity_id"] == str(acme) and d["usage_permission"] == OK
    assert d["approval_status"] == "APPROVED" and d["superseded"] is False and d["access_classification"] == "PUBLIC"


async def test_results_are_ordered_newest_document_first_and_paged(db_session):
    qualifying(texts=["older"], doc_date=date(2024, 1, 1))
    qualifying(texts=["newest"], doc_date=date(2026, 6, 1))
    qualifying(texts=["undated"])
    got = await contents(db_session, EvidenceQuery.external_marketing("corporate"))
    assert got == ["newest", "older", "undated"]                                   # undated last
    assert await contents(db_session, EvidenceQuery.external_marketing("corporate", limit=1, offset=1)) == ["older"]
    assert len(await contents(db_session, EvidenceQuery.external_marketing("corporate", limit=10_000))) == 3          # limit is clamped


# ====================================================================== HTTP API
async def test_evidence_endpoint_defaults_to_external_marketing_and_is_fail_closed(async_client: AsyncClient):
    qualifying(texts=["cleared evidence"], title="Cleared")
    make_doc(texts=["not cleared"], approval="APPROVED", permission="UNDETERMINED")
    r = await async_client.get(f"{BASE}/evidence", params={"scope": "corporate"}, headers=EDITOR)
    assert r.status_code == 200
    body = r.json()
    assert [i["content"] for i in body] == ["cleared evidence"] and body[0]["citation"]["title"] == "Cleared"
    assert body[0]["provenance_class"] == "INTERNAL_CURATED" and body[0]["document"]["usage_permission"] == OK


@pytest.mark.parametrize("params", [
    {"superseded": "ONLY"}, {"superseded": "INCLUDE"}, {"approval_status": "PENDING"},
    {"usage_permission": "UNDETERMINED"}, {"access": "INTERNAL"}])
async def test_the_endpoint_refuses_to_relax_external_retrieval(async_client: AsyncClient, params):
    r = await async_client.get(f"{BASE}/evidence", params={"scope": "corporate", **params}, headers=EDITOR)
    assert r.status_code == 422 and r.json()["code"] == "EVIDENCE_POLICY_VIOLATION"


async def test_the_endpoint_supports_internal_evaluation_queries(async_client: AsyncClient):
    new = qualifying(texts=["current"])
    make_doc(texts=["historical"], approval="APPROVED", superseded_by=new)
    make_doc(texts=["pending draft"], approval="PENDING")
    base = {"scope": "corporate", "audience": "INTERNAL"}
    async def got(**kw):
        return sorted(i["content"] for i in (await async_client.get(f"{BASE}/evidence", params={**base, **kw}, headers=REVIEWER)).json())
    assert await got() == ["current"]
    assert await got(superseded="ONLY") == ["historical"] and await got(superseded="INCLUDE") == ["current", "historical"]
    assert await got(approval_status="PENDING") == ["pending draft"]


async def test_the_endpoint_applies_filters_and_isolation_and_authorization(async_client: AsyncClient):
    qualifying(texts=["case study"], category="CLIENT_CASE_STUDY", provenance="INTERNAL_CURATED")
    qualifying(texts=["web page"], category="COMPANY_INFORMATION", provenance="PUBLIC_CRAWLED")
    qualifying(texts=["other scope"], scope="product:widget")
    p = lambda **kw: {"scope": "corporate", **kw}  # noqa: E731
    one = lambda r: [i["content"] for i in r.json()]  # noqa: E731
    assert one(await async_client.get(f"{BASE}/evidence", params=p(category="CLIENT_CASE_STUDY"), headers=EDITOR)) == ["case study"]
    assert one(await async_client.get(f"{BASE}/evidence", params=p(provenance="PUBLIC_CRAWLED"), headers=EDITOR)) == ["web page"]
    assert sorted(one(await async_client.get(f"{BASE}/evidence", params=p(), headers=EDITOR))) == ["case study", "web page"]
    assert (await async_client.get(f"{BASE}/evidence", headers=EDITOR)).status_code == 422            # scope is required
    assert (await async_client.get(f"{BASE}/evidence", params=p())).status_code == 401
    brand = {"X-Dev-User-Id": "bob", "X-Dev-Roles": "brand_editor"}
    assert (await async_client.get(f"{BASE}/evidence", params=p(), headers=brand)).status_code == 403


async def test_the_endpoint_hides_restricted_documents_from_other_editors(async_client: AsyncClient):
    make_doc(texts=["secret"], access="RESTRICTED", approval="APPROVED", created_by="erin")
    base = {"scope": "corporate", "audience": "INTERNAL"}
    assert [i["content"] for i in (await async_client.get(f"{BASE}/evidence", params=base, headers=EDITOR)).json()] == ["secret"]
    assert [i["content"] for i in (await async_client.get(f"{BASE}/evidence", params=base, headers=REVIEWER)).json()] == ["secret"]
    assert (await async_client.get(f"{BASE}/evidence", params=base, headers=EDITOR2)).json() == []
