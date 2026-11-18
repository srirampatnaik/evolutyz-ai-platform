"""Approval vs usage permission, document metadata, entity registry, access reclassification, provenance inheritance."""
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.config import settings
from app.database.session import SyncSessionLocal
from app.models.knowledge import Document, DocumentChunk
from tests.crawl_helpers import FakeSite, LONG, make_engine, make_source, plain, run_crawl, SMALL
from tests.governance_helpers import doc_row, make_doc, make_entity, make_gov_source
from tests.knowledge_helpers import BASE, EDITOR, EDITOR2, REVIEWER, upload_files, sample_txt

BOTH_AS_CREATOR = {"X-Dev-User-Id": "erin", "X-Dev-Roles": "knowledge_editor,knowledge_reviewer"}   # erin creates test docs
PERM = f"{BASE}/documents/{{}}/usage-permission"


async def grant(client, doc, note="Cleared by marketing lead (ref 123)", headers=REVIEWER, perm="EXTERNAL_MARKETING_OK"):
    return await client.post(PERM.format(doc), json={"usage_permission": perm, "note": note}, headers=headers)


# ====================================================================== approval is NOT permission
async def test_new_documents_are_undetermined_and_approval_does_not_grant_marketing_use(async_client: AsyncClient):
    r = await async_client.post(f"{BASE}/documents/upload", files=upload_files(sample_txt()), data={"scope": "corporate"}, headers=EDITOR)
    doc_id = r.json()["document_id"]
    doc = (await async_client.get(f"{BASE}/documents/{doc_id}", headers=EDITOR)).json()
    assert doc["approval_status"] == "PENDING" and doc["usage_permission"] == "UNDETERMINED"
    approved = await async_client.post(f"{BASE}/documents/{doc_id}/approve", json={"comment": "accurate"}, headers=REVIEWER)
    assert approved.status_code == 200
    after = (await async_client.get(f"{BASE}/documents/{doc_id}", headers=EDITOR)).json()
    assert after["approval_status"] == "APPROVED" and after["usage_permission"] == "UNDETERMINED"   # still NOT usable externally
    assert after["usage_permission_set_by"] is None


async def test_granting_permission_does_not_approve_the_document(async_client: AsyncClient):
    doc = make_doc(approval="PENDING", access="PUBLIC")
    r = await grant(async_client, doc)
    assert r.status_code == 200 and r.json()["usage_permission"] == "EXTERNAL_MARKETING_OK" and r.json()["approval_status"] == "PENDING"


async def test_the_two_decisions_are_recorded_independently_with_their_own_audit_fields(async_client: AsyncClient):
    doc = make_doc(approval="PENDING")
    await async_client.post(f"{BASE}/documents/{doc}/approve", json={"comment": "ok"}, headers=REVIEWER)
    r = (await grant(async_client, doc, note="Client confirmed in writing", headers={"X-Dev-User-Id": "rita", "X-Dev-Roles": "knowledge_reviewer"})).json()
    assert (r["reviewed_by"], r["review_comment"]) == ("rhea", "ok")                                   # approval fields untouched
    assert (r["usage_permission_set_by"], r["usage_permission_note"]) == ("rita", "Client confirmed in writing")
    assert r["usage_permission_set_at"] and r["approval_status"] == "APPROVED"


# ====================================================================== who may set which permission
@pytest.mark.parametrize("perm", ["INTERNAL_ONLY", "REQUIRES_CLIENT_APPROVAL", "UNDETERMINED"])
async def test_editors_may_set_any_more_restrictive_permission(async_client: AsyncClient, perm):
    doc = make_doc(permission="EXTERNAL_MARKETING_OK")
    r = await grant(async_client, doc, note=None, headers=EDITOR2, perm=perm)
    assert r.status_code == 200 and r.json()["usage_permission"] == perm and r.json()["usage_permission_set_by"] == "evan"


async def test_granting_external_marketing_requires_a_reviewer(async_client: AsyncClient):
    doc = make_doc()
    r = await grant(async_client, doc, headers=EDITOR2)
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN" and doc_row(doc).usage_permission == "UNDETERMINED"


async def test_creator_cannot_grant_external_marketing_for_their_own_document(async_client: AsyncClient):
    doc = make_doc(created_by="erin")
    r = await grant(async_client, doc, headers=BOTH_AS_CREATOR)
    assert r.status_code == 403 and r.json()["code"] == "SEPARATION_OF_DUTIES" and doc_row(doc).usage_permission == "UNDETERMINED"


@pytest.mark.parametrize("note", [None, "", "   "])
async def test_granting_requires_a_written_justification(async_client: AsyncClient, note):
    doc = make_doc()
    r = await grant(async_client, doc, note=note)
    assert r.status_code == 422 and doc_row(doc).usage_permission == "UNDETERMINED"


async def test_rejected_documents_cannot_be_cleared(async_client: AsyncClient):
    doc = make_doc(approval="REJECTED")
    r = await grant(async_client, doc)
    assert r.status_code == 409 and r.json()["details"]["code"] == "DOCUMENT_REJECTED"


@pytest.mark.parametrize("access", ["INTERNAL", "CONFIDENTIAL", "RESTRICTED"])
async def test_external_use_requires_a_public_source(async_client: AsyncClient, access):
    doc = make_doc(access=access)
    r = await grant(async_client, doc)
    assert r.status_code == 409 and r.json()["details"]["code"] == "ACCESS_NOT_PUBLIC"


async def test_reclassifying_the_source_unblocks_the_grant_and_is_reviewer_only(async_client: AsyncClient):
    src = make_gov_source(access="CONFIDENTIAL")
    doc = make_doc(source_id=src)
    assert (await grant(async_client, doc)).status_code == 409
    url = f"{BASE}/sources/{src}/access-classification"
    assert (await async_client.post(url, json={"access_classification": "PUBLIC"}, headers=EDITOR2)).status_code == 403
    r = await async_client.post(url, json={"access_classification": "PUBLIC", "note": "client approved publication"}, headers=REVIEWER)
    assert r.status_code == 200 and r.json()["access_classification"] == "PUBLIC"
    assert (await grant(async_client, doc)).status_code == 200


async def test_permission_can_be_revoked_and_the_audit_trail_updates(async_client: AsyncClient):
    doc = make_doc()
    assert (await grant(async_client, doc)).status_code == 200
    r = await grant(async_client, doc, note="Client withdrew consent", headers=EDITOR2, perm="REQUIRES_CLIENT_APPROVAL")
    assert r.json()["usage_permission"] == "REQUIRES_CLIENT_APPROVAL" and r.json()["usage_permission_set_by"] == "evan"


async def test_permission_endpoint_authentication_and_visibility(async_client: AsyncClient):
    doc = make_doc(access="RESTRICTED", created_by="erin")
    assert (await async_client.post(PERM.format(doc), json={"usage_permission": "INTERNAL_ONLY"})).status_code == 401
    assert (await grant(async_client, doc, headers=EDITOR2, perm="INTERNAL_ONLY", note=None)).status_code == 404   # hidden RESTRICTED doc
    assert (await grant(async_client, uuid.uuid4(), perm="INTERNAL_ONLY", note=None)).status_code == 404
    assert (await async_client.post(PERM.format(doc), json={"usage_permission": "NOT_A_VALUE"}, headers=REVIEWER)).status_code == 422
    brand = {"X-Dev-User-Id": "bob", "X-Dev-Roles": "brand_reviewer"}
    assert (await grant(async_client, doc, headers=brand)).status_code == 403


async def test_production_rejects_dev_headers_for_permissions(async_client: AsyncClient, monkeypatch):
    doc = make_doc()
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert (await grant(async_client, doc)).status_code == 401


# ====================================================================== upload metadata
async def test_upload_accepts_governance_metadata_and_marks_provenance(async_client: AsyncClient):
    client = make_entity("Acme Foods")
    r = await async_client.post(f"{BASE}/documents/upload", files=upload_files(sample_txt(" meta")), headers=EDITOR, data={
        "scope": "corporate", "document_category": "CLIENT_CASE_STUDY", "client_entity_id": str(client),
        "industry": "Food & Beverage", "document_date": "2026-02-15", "version_label": "Final v2",
        "source_url": "https://www.testco.example/case-studies/acme", "usage_permission": "REQUIRES_CLIENT_APPROVAL"})
    assert r.status_code == 202, r.text
    d = (await async_client.get(f"{BASE}/documents/{r.json()['document_id']}", headers=EDITOR)).json()
    assert d["provenance_class"] == "INTERNAL_CURATED" and d["document_category"] == "CLIENT_CASE_STUDY"
    assert d["client_entity_id"] == str(client) and d["industry"] == "food-beverage"            # normalised slug
    assert d["document_date"] == "2026-02-15" and d["version_label"] == "Final v2" and d["usage_permission"] == "REQUIRES_CLIENT_APPROVAL"
    assert d["source_url"] == "https://www.testco.example/case-studies/acme" and d["original_filename"] == "doc.txt"
    assert d["approval_status"] == "PENDING" and d["superseded_by_id"] is None


async def test_external_marketing_cannot_be_set_at_upload(async_client: AsyncClient):
    r = await async_client.post(f"{BASE}/documents/upload", files=upload_files(sample_txt()), headers=EDITOR,
                                data={"scope": "corporate", "usage_permission": "EXTERNAL_MARKETING_OK"})
    assert r.status_code == 422 and r.json()["details"]["code"] == "PERMISSION_REQUIRES_REVIEW"
    with SyncSessionLocal() as s:
        assert s.execute(select(Document)).scalars().all() == []                                # nothing stored


@pytest.mark.parametrize("data", [
    {"client_entity_id": "00000000-0000-0000-0000-000000000000"},        # unknown entity
    {"document_category": "NOT_A_CATEGORY"}, {"document_date": "not-a-date"},
    {"source_url": "http://127.0.0.1/x"}, {"source_url": "file:///etc/passwd"},
])
async def test_invalid_upload_metadata_is_rejected_without_side_effects(async_client, knowledge_storage_dir, data):
    r = await async_client.post(f"{BASE}/documents/upload", files=upload_files(sample_txt()), headers=EDITOR, data={"scope": "corporate", **data})
    assert r.status_code == 422, r.text
    assert not [p for p in knowledge_storage_dir.rglob("*") if p.is_file()]


async def test_client_entity_must_be_a_client_in_the_same_scope(async_client: AsyncClient):
    product = make_entity("Widget Pro", "PRODUCT")
    other = make_entity("Elsewhere", "CLIENT", scope="product:widget")
    for bad in (product, other):
        r = await async_client.post(f"{BASE}/documents/upload", files=upload_files(sample_txt(str(bad))), headers=EDITOR,
                                    data={"scope": "corporate", "client_entity_id": str(bad)})
        assert r.status_code == 422


# ====================================================================== metadata update + filters
async def test_metadata_patch_updates_clears_and_validates(async_client: AsyncClient):
    client = make_entity("Acme Foods")
    doc = make_doc(category="OTHER", industry="retail", version="v1")
    url = f"{BASE}/documents/{doc}/metadata"
    r = await async_client.patch(url, json={"title": "New title", "document_category": "CLIENT_CASE_STUDY", "client_entity_id": str(client),
                                            "industry": "Quick Service Restaurants", "document_date": "2026-03-01",
                                            "version_label": "Final", "source_url": "https://www.testco.example/x"}, headers=EDITOR)
    assert r.status_code == 200
    d = r.json()
    assert (d["title"], d["document_category"], d["industry"], d["version_label"]) == ("New title", "CLIENT_CASE_STUDY", "quick-service-restaurants", "Final")
    assert d["client_entity_id"] == str(client) and d["document_date"] == "2026-03-01"
    cleared = (await async_client.patch(url, json={"client_entity_id": None, "industry": None, "version_label": None}, headers=EDITOR)).json()
    assert cleared["client_entity_id"] is None and cleared["industry"] is None and cleared["version_label"] is None
    assert cleared["document_category"] == "CLIENT_CASE_STUDY"                                          # untouched fields stay
    for bad in ({"document_category": "NOPE"}, {"client_entity_id": str(uuid.uuid4())}, {"source_url": "ftp://x"}, {"unknown": 1}):
        assert (await async_client.patch(url, json=bad, headers=EDITOR)).status_code == 422
    assert (await async_client.patch(url, json={"version_label": "x"}, headers=REVIEWER)).status_code == 403   # editors edit metadata
    assert (await async_client.patch(url, json={"version_label": "x"})).status_code == 401


async def test_document_listing_filters_by_governance_fields(async_client: AsyncClient):
    acme = make_entity("Acme Foods")
    a = make_doc(category="CLIENT_CASE_STUDY", client=acme, industry="food", permission="INTERNAL_ONLY")
    b = make_doc(category="MARKETING_COLLATERAL", provenance="PUBLIC_CRAWLED", permission="EXTERNAL_MARKETING_OK")
    old = make_doc(superseded_by=b, approval="REJECTED")

    async def ids(**params):
        return {d["id"] for d in (await async_client.get(f"{BASE}/documents", params=params, headers=EDITOR)).json()}

    assert await ids(category="CLIENT_CASE_STUDY") == {str(a)}
    assert await ids(client_entity_id=str(acme)) == {str(a)} and await ids(industry="Food") == {str(a)}
    assert await ids(provenance="PUBLIC_CRAWLED") == {str(b)} and await ids(usage_permission="EXTERNAL_MARKETING_OK") == {str(b)}
    assert await ids(superseded="true") == {str(old)} and await ids(superseded="false") == {str(a), str(b)}
    assert await ids(approval_status="REJECTED") == {str(old)}
    assert await ids() == {str(a), str(b), str(old)}                                                   # default listing unchanged


# ====================================================================== entity registry
async def test_entity_registry_crud_and_scope_isolation(async_client: AsyncClient):
    r = await async_client.post(f"{BASE}/entities", json={"scope": "corporate", "entity_type": "CLIENT", "name": "Acme Foods",
                                                          "aliases": ["Acme", "Acme Foods Inc.", "Acme"]}, headers=EDITOR)
    assert r.status_code == 201
    e = r.json()
    assert e["slug"] == "acme-foods" and e["aliases"] == ["Acme", "Acme Foods Inc."] and e["scope"] == "corporate" and e["created_by"] == "erin"
    same_name_other_scope = await async_client.post(f"{BASE}/entities", json={"scope": "product:widget", "entity_type": "CLIENT", "name": "Acme Foods"}, headers=EDITOR)
    assert same_name_other_scope.status_code == 201                                                    # scopes are isolated
    assert (await async_client.get(f"{BASE}/entities/{e['id']}", headers=REVIEWER)).json()["name"] == "Acme Foods"
    assert len((await async_client.get(f"{BASE}/entities", params={"scope": "corporate"}, headers=EDITOR)).json()) == 1
    assert (await async_client.get(f"{BASE}/entities", params={"entity_type": "PRODUCT"}, headers=EDITOR)).json() == []
    upd = await async_client.put(f"{BASE}/entities/{e['id']}", json={"aliases": ["Acme", "AFI"]}, headers=EDITOR)
    assert upd.json()["aliases"] == ["Acme", "AFI"] and upd.json()["slug"] == "acme-foods"            # identity (slug) is stable
    assert (await async_client.get(f"{BASE}/entities/{uuid.uuid4()}", headers=EDITOR)).status_code == 404


async def test_entity_names_and_aliases_cannot_be_ambiguous(async_client: AsyncClient):
    make_entity("Acme Foods", aliases=["Acme"])
    dup = await async_client.post(f"{BASE}/entities", json={"scope": "corporate", "entity_type": "CLIENT", "name": "Acme Foods"}, headers=EDITOR)
    assert dup.status_code == 409
    alias_clash = await async_client.post(f"{BASE}/entities", json={"scope": "corporate", "entity_type": "PRODUCT", "name": "Widget", "aliases": ["acme"]}, headers=EDITOR)
    assert alias_clash.status_code == 409 and alias_clash.json()["details"]["code"] == "ENTITY_NAME_CLASH"   # one name -> one entity
    apostrophe = await async_client.post(f"{BASE}/entities", json={"scope": "corporate", "entity_type": "CLIENT", "name": "Dominos"}, headers=EDITOR)
    assert apostrophe.status_code == 201
    clash2 = await async_client.post(f"{BASE}/entities", json={"scope": "corporate", "entity_type": "CLIENT", "name": "Domino's Pizza", "aliases": ["Domino’s"]}, headers=EDITOR)
    assert clash2.status_code == 409                                                                    # apostrophe variants are the same name


@pytest.mark.parametrize("body", [{"scope": "nope", "entity_type": "CLIENT", "name": "X"}, {"scope": "corporate", "entity_type": "ALIEN", "name": "X"},
                                  {"scope": "corporate", "entity_type": "CLIENT", "name": "  "}, {"scope": "corporate", "entity_type": "CLIENT", "name": "!!!"},
                                  {"scope": "corporate", "entity_type": "CLIENT", "name": "X", "extra": 1}])
async def test_invalid_entities_are_rejected(async_client: AsyncClient, body):
    assert (await async_client.post(f"{BASE}/entities", json=body, headers=EDITOR)).status_code == 422


async def test_entity_authorization(async_client: AsyncClient):
    body = {"scope": "corporate", "entity_type": "CLIENT", "name": "Acme Foods"}
    assert (await async_client.post(f"{BASE}/entities", json=body)).status_code == 401
    assert (await async_client.post(f"{BASE}/entities", json=body, headers=REVIEWER)).status_code == 403   # editors register entities
    assert (await async_client.get(f"{BASE}/entities")).status_code == 401


# ====================================================================== provenance inheritance
def md_upload_doc(client_data=None):
    return upload_files(b"# Guide\n\nUploaded knowledge text for provenance checks. It has two sentences.\n\n## Part\n\nMore text here for a second chunk.",
                        "guide.md", "text/markdown")


async def test_uploaded_document_chunks_inherit_internal_curated_provenance(async_client: AsyncClient):
    from app.brain.ingestion.processor import process_ingestion_job

    r = await async_client.post(f"{BASE}/documents/upload", files=md_upload_doc(), headers=EDITOR,
                                data={"scope": "corporate", "title": "Provenance guide", "version_label": "v3", "source_url": "https://www.testco.example/guide"})
    assert process_ingestion_job(uuid.UUID(r.json()["job_id"]), chunking=SMALL).status == "COMPLETED"
    with SyncSessionLocal() as s:
        doc = s.execute(select(Document)).scalar_one()
        chunks = s.execute(select(DocumentChunk).order_by(DocumentChunk.chunk_index)).scalars().all()
        assert chunks and doc.provenance_class == "INTERNAL_CURATED"
        for c in chunks:
            assert c.provenance_class == doc.provenance_class == "INTERNAL_CURATED"                 # column inherited
            prov = c.chunk_metadata["provenance"]                                                   # and a citation-ready block
            assert prov["provenance_class"] == "INTERNAL_CURATED" and prov["document_id"] == str(doc.id)
            assert prov["original_filename"] == "guide.md" and prov["title"] == "Provenance guide" and prov["source_id"] == str(doc.source_id)
            assert prov["source_url"] == "https://www.testco.example/guide" and prov["file_kind"] == "MARKDOWN"
            assert "usage_permission" not in prov and "approval_status" not in prov               # mutable state is never copied


def test_crawled_page_chunks_inherit_public_crawled_provenance(knowledge_storage_dir):
    site = FakeSite().add("/robots.txt", "", ctype="text/plain")
    head = '<meta property="article:published_time" content="2026-01-10T09:00:00Z">'
    from tests.crawl_helpers import html_page

    site.add("/", html_page("TestCo Home", f"<p>{LONG * 3}</p>", head=head, nav=False))
    sid = make_source()
    run_crawl(make_engine(site, knowledge_storage_dir, inline=True), sid, max_depth=0)
    with SyncSessionLocal() as s:
        doc = s.execute(select(Document)).scalar_one()
        assert doc.provenance_class == "PUBLIC_CRAWLED" and doc.usage_permission == "UNDETERMINED"   # never auto-cleared
        assert doc.approval_status == "PENDING" and doc.source_url == "https://www.testco.example/"
        assert doc.document_date.isoformat() == "2026-01-10" and doc.superseded_by_id is None
        chunks = s.execute(select(DocumentChunk)).scalars().all()
        assert chunks and all(c.provenance_class == "PUBLIC_CRAWLED" for c in chunks)
        prov = chunks[0].chunk_metadata["provenance"]
        assert prov["provenance_class"] == "PUBLIC_CRAWLED" and prov["url"] == "https://www.testco.example/"
        assert prov["trust_class"] == "OFFICIAL_COMPANY" and prov["verification"] == "UNVERIFIED" and prov["document_id"] == str(doc.id)


async def test_changing_governance_state_never_rewrites_chunk_provenance(async_client: AsyncClient):
    from app.brain.ingestion.processor import process_ingestion_job

    r = await async_client.post(f"{BASE}/documents/upload", files=md_upload_doc(), headers=EDITOR, data={"scope": "corporate"})
    process_ingestion_job(uuid.UUID(r.json()["job_id"]), chunking=SMALL)
    doc_id = r.json()["document_id"]
    with SyncSessionLocal() as s:
        before = [dict(c.chunk_metadata) for c in s.execute(select(DocumentChunk).order_by(DocumentChunk.chunk_index)).scalars()]
    await async_client.post(f"{BASE}/documents/{doc_id}/approve", json={}, headers=REVIEWER)
    await async_client.post(PERM.format(doc_id), json={"usage_permission": "INTERNAL_ONLY"}, headers=EDITOR)
    with SyncSessionLocal() as s:
        after = [dict(c.chunk_metadata) for c in s.execute(select(DocumentChunk).order_by(DocumentChunk.chunk_index)).scalars()]
    assert before == after


def test_provenance_class_is_mandatory_and_constrained():
    from sqlalchemy.exc import IntegrityError

    doc = make_doc()
    with SyncSessionLocal() as s:
        d = s.get(Document, doc)
        d.provenance_class = "SOMETHING_ELSE"
        with pytest.raises(IntegrityError):
            s.commit()
