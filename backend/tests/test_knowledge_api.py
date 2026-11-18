"""Knowledge API: sources, upload validation, duplicates, size limits, scope isolation, authorization."""
import asyncio
import hashlib
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import text

import app.brain.knowledge.service as knowledge_service
from app.core.config import settings
from tests.knowledge_helpers import (
    BASE, DOCX_MIME, EDITOR, EDITOR2, REVIEWER, make_docx, make_pdf, sample_txt, upload_files,
)


async def upload(client, content, name="doc.txt", ctype="text/plain", headers=EDITOR, **form):
    form.setdefault("scope", "corporate")
    return await client.post(f"{BASE}/documents/upload", files=upload_files(content, name, ctype), data=form, headers=headers)


def stored_files(root) -> list:
    return [p for p in root.rglob("*") if p.is_file()] if root.exists() else []


# ------------------------------------------------------------------ sources
async def test_create_and_read_sources(async_client: AsyncClient):
    r = await async_client.post(f"{BASE}/sources", json={
        "title": "Company site", "source_type": "COMPANY_WEBSITE", "scope": "corporate",
        "source_url": "https://example.com", "access_classification": "PUBLIC"}, headers=EDITOR)
    assert r.status_code == 201, r.text
    src = r.json()
    assert src["scope"] == "corporate" and src["approval_status"] == "PENDING" and src["created_by"] == "erin"
    assert src["access_classification"] == "PUBLIC" and src["source_url"] == "https://example.com"
    assert src["created_at"] and src["updated_at"]

    p = await async_client.post(f"{BASE}/sources", json={
        "title": "Widget handbook", "source_type": "INTERNAL_DOCUMENT", "scope": "product:widget"}, headers=EDITOR)
    assert p.status_code == 201 and p.json()["scope"] == "product:widget" and p.json()["product_key"] == "widget"
    assert p.json()["access_classification"] == "INTERNAL"          # default

    got = await async_client.get(f"{BASE}/sources/{src['id']}", headers=REVIEWER)
    assert got.status_code == 200 and got.json()["id"] == src["id"]
    assert (await async_client.get(f"{BASE}/sources/00000000-0000-0000-0000-000000000000", headers=EDITOR)).status_code == 404


@pytest.mark.parametrize("body", [
    {"title": "x", "source_type": "BLOG", "scope": "corporate"},                                         # URL required
    {"title": "x", "source_type": "BLOG", "scope": "corporate", "source_url": "javascript:alert(1)"},
    {"title": "x", "source_type": "BLOG", "scope": "corporate", "source_url": "https://user:pw@example.com"},
    {"title": "x", "source_type": "BLOG", "scope": "corporate", "source_url": "ftp://example.com"},
    {"title": "x", "source_type": "TXT_DOCUMENT", "scope": "everything"},                                # bad scope
    {"title": "x", "source_type": "TXT_DOCUMENT", "scope": "product:Bad Slug"},
    {"title": "x", "source_type": "NOT_A_TYPE", "scope": "corporate"},
    {"title": "", "source_type": "TXT_DOCUMENT", "scope": "corporate"},
    {"title": "x", "source_type": "TXT_DOCUMENT", "scope": "corporate", "unknown": 1},
])
async def test_source_validation(async_client: AsyncClient, body):
    assert (await async_client.post(f"{BASE}/sources", json=body, headers=EDITOR)).status_code == 422


async def test_all_supported_source_types(async_client: AsyncClient):
    types = ["COMPANY_WEBSITE", "PRODUCT_WEBSITE", "BLOG", "PDF_DOCUMENT", "DOCX_DOCUMENT", "TXT_DOCUMENT",
             "MARKDOWN_DOCUMENT", "INTERNAL_DOCUMENT"]
    for t in types:
        body = {"title": t, "source_type": t, "scope": "corporate"}
        if t in ("COMPANY_WEBSITE", "PRODUCT_WEBSITE", "BLOG"):
            body["source_url"] = "https://example.com/x"
        assert (await async_client.post(f"{BASE}/sources", json=body, headers=EDITOR)).status_code == 201, t
    listed = (await async_client.get(f"{BASE}/sources", headers=EDITOR)).json()
    assert {s["source_type"] for s in listed} == set(types)


async def test_source_list_filters_and_scope_isolation(async_client: AsyncClient):
    for scope in ("corporate", "product:widget", "product:gadget"):
        await async_client.post(f"{BASE}/sources", json={"title": scope, "source_type": "INTERNAL_DOCUMENT", "scope": scope}, headers=EDITOR)
    for scope in ("corporate", "product:widget", "product:gadget"):
        listed = (await async_client.get(f"{BASE}/sources", params={"scope": scope}, headers=EDITOR)).json()
        assert {s["scope"] for s in listed} == {scope}
    assert len((await async_client.get(f"{BASE}/sources", headers=EDITOR)).json()) == 3
    assert (await async_client.get(f"{BASE}/sources", params={"scope": "nonsense"}, headers=EDITOR)).status_code == 422
    assert (await async_client.get(f"{BASE}/sources", params={"approval_status": "APPROVED"}, headers=EDITOR)).json() == []


# ------------------------------------------------------------------ authentication / authorization
async def test_authentication_and_roles(async_client: AsyncClient):
    assert (await async_client.get(f"{BASE}/sources")).status_code == 401
    brand_only = {"X-Dev-User-Id": "bob", "X-Dev-Roles": "brand_editor,brand_reviewer"}
    assert (await async_client.get(f"{BASE}/sources", headers=brand_only)).status_code == 403   # brand roles != knowledge roles
    # reviewers read and review; they cannot create or upload
    assert (await async_client.post(f"{BASE}/sources", json={"title": "x", "source_type": "TXT_DOCUMENT", "scope": "corporate"}, headers=REVIEWER)).status_code == 403
    assert (await upload(async_client, sample_txt(), headers=REVIEWER)).status_code == 403
    assert (await async_client.get(f"{BASE}/sources", headers=REVIEWER)).status_code == 200
    # editors cannot review
    src = (await async_client.post(f"{BASE}/sources", json={"title": "x", "source_type": "TXT_DOCUMENT", "scope": "corporate"}, headers=EDITOR)).json()
    assert (await async_client.post(f"{BASE}/sources/{src['id']}/approve", headers=EDITOR2)).status_code == 403
    # every endpoint requires auth
    for method, path in [("get", "/documents"), ("get", "/jobs/00000000-0000-0000-0000-000000000000"),
                         ("post", "/jobs/00000000-0000-0000-0000-000000000000/retry"), ("post", "/documents/upload")]:
        assert (await getattr(async_client, method)(f"{BASE}{path}")).status_code == 401, path


async def test_production_rejects_dev_headers(async_client: AsyncClient, monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert (await async_client.get(f"{BASE}/sources", headers=EDITOR)).status_code == 401
    assert (await upload(async_client, sample_txt())).status_code == 401


async def test_source_review_workflow_and_separation_of_duties(async_client: AsyncClient):
    mk = lambda: async_client.post(f"{BASE}/sources", json={"title": "s", "source_type": "TXT_DOCUMENT", "scope": "corporate"}, headers=EDITOR)  # noqa: E731
    a, b, c = (await mk()).json(), (await mk()).json(), (await mk()).json()
    ok = await async_client.post(f"{BASE}/sources/{a['id']}/approve", json={"comment": "good"}, headers=REVIEWER)
    assert ok.status_code == 200 and ok.json()["approval_status"] == "APPROVED" and ok.json()["reviewed_by"] == "rhea"
    assert (await async_client.post(f"{BASE}/sources/{b['id']}/reject", json={}, headers=REVIEWER)).status_code == 422  # comment needed
    rej = await async_client.post(f"{BASE}/sources/{b['id']}/reject", json={"comment": "stale"}, headers=REVIEWER)
    assert rej.json()["approval_status"] == "REJECTED" and rej.json()["review_comment"] == "stale"
    assert (await async_client.post(f"{BASE}/sources/{a['id']}/approve", headers=REVIEWER)).status_code == 409   # already reviewed
    both = {"X-Dev-User-Id": "erin", "X-Dev-Roles": "knowledge_editor,knowledge_reviewer"}
    r = await async_client.post(f"{BASE}/sources/{c['id']}/approve", headers=both)   # erin created c
    assert r.status_code == 403 and r.json()["code"] == "SEPARATION_OF_DUTIES"


# ------------------------------------------------------------------ upload: happy path
async def test_upload_stores_original_and_queues_job(async_client, knowledge_storage_dir, queued_jobs, db_session):
    data = sample_txt()
    r = await upload(async_client, data, "My Notes.txt", title="My notes")
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["job_status"] == "QUEUED" and body["document_status"] == "PENDING" and body["error_code"] is None
    assert queued_jobs == [uuid.UUID(body["job_id"])]          # processing is deferred to the worker

    doc = (await async_client.get(f"{BASE}/documents/{body['document_id']}", headers=EDITOR)).json()
    assert doc["content_hash"] == hashlib.sha256(data).hexdigest()
    assert doc["size_bytes"] == len(data) and doc["file_kind"] == "TXT" and doc["content_type"] == "text/plain"
    assert doc["original_filename"] == "My Notes.txt" and doc["title"] == "My notes" and doc["scope"] == "corporate"
    assert doc["latest_job"]["id"] == body["job_id"] and doc["latest_job"]["status"] == "QUEUED"

    # original stored on disk under a generated key (not the client filename), bytes identical
    files = stored_files(knowledge_storage_dir)
    assert len(files) == 1 and files[0].read_bytes() == data
    assert "Notes" not in str(files[0].relative_to(knowledge_storage_dir))
    # implicit source created with a matching type and a file reference
    src = (await async_client.get(f"{BASE}/sources/{body['source_id']}", headers=EDITOR)).json()
    assert src["source_type"] == "TXT_DOCUMENT" and src["scope"] == "corporate" and src["file_reference"]
    assert src["approval_status"] == "PENDING" and src["access_classification"] == "INTERNAL"

    # no binary content in PostgreSQL: no bytea columns, and the text is in no column of the row
    bytea = (await db_session.execute(text(
        "SELECT count(*) FROM information_schema.columns WHERE table_schema='public' "
        "AND table_name IN ('documents','knowledge_sources','document_chunks','ingestion_jobs') AND data_type='bytea'"))).scalar()
    assert bytea == 0
    row = (await db_session.execute(text("SELECT row_to_json(d)::text FROM documents d"))).scalar()
    assert "first sentence" not in row


@pytest.mark.parametrize("content,name,ctype,kind,source_type", [
    (make_pdf([["Hello PDF"]]), "a.pdf", "application/pdf", "PDF", "PDF_DOCUMENT"),
    (make_docx([("p", "Hello DOCX")]), "a.docx", DOCX_MIME, "DOCX", "DOCX_DOCUMENT"),
    (sample_txt(), "a.txt", "text/plain", "TXT", "TXT_DOCUMENT"),
    (b"# Title\n\nHello markdown body text.", "a.md", "text/markdown", "MARKDOWN", "MARKDOWN_DOCUMENT"),
])
async def test_supported_formats_upload(async_client, content, name, ctype, kind, source_type):
    r = await upload(async_client, content, name, ctype)
    assert r.status_code == 202, r.text
    doc = (await async_client.get(f"{BASE}/documents/{r.json()['document_id']}", headers=EDITOR)).json()
    assert doc["file_kind"] == kind
    src = (await async_client.get(f"{BASE}/sources/{r.json()['source_id']}", headers=EDITOR)).json()
    assert src["source_type"] == source_type


# ------------------------------------------------------------------ upload: validation
@pytest.mark.parametrize("content,name,ctype,code", [
    (b"MZ\x90\x00 binary", "virus.exe", "application/octet-stream", "UNSUPPORTED_EXTENSION"),
    (b"<html></html>", "page.html", "text/html", "UNSUPPORTED_EXTENSION"),
    (b"just text", "fake.pdf", "application/pdf", "CONTENT_MISMATCH"),
    (make_pdf([["x"]]), "renamed.txt", "text/plain", "CONTENT_MISMATCH"),
    (make_pdf([["x"]]), "a.pdf", "image/png", "CONTENT_TYPE_MISMATCH"),
    (b"\x00\x01\x02", "bin.txt", "text/plain", "CONTENT_MISMATCH"),
])
async def test_invalid_uploads_rejected_without_side_effects(
    async_client, knowledge_storage_dir, queued_jobs, db_session, content, name, ctype, code
):
    r = await upload(async_client, content, name, ctype)
    assert r.status_code == 415, r.text
    assert r.json()["code"] == "UNSUPPORTED_FILE" and r.json()["details"]["code"] == code
    assert stored_files(knowledge_storage_dir) == [] and queued_jobs == []
    assert (await db_session.execute(text("SELECT count(*) FROM documents"))).scalar() == 0
    assert (await db_session.execute(text("SELECT count(*) FROM knowledge_sources"))).scalar() == 0


async def test_empty_file_rejected(async_client: AsyncClient):
    r = await upload(async_client, b"", "empty.txt")
    assert r.status_code == 422 and r.json()["details"]["code"] == "EMPTY_FILE"


async def test_file_size_limit(async_client, monkeypatch, knowledge_storage_dir):
    monkeypatch.setattr(settings, "INGESTION_MAX_UPLOAD_BYTES", 2000)
    ok = await upload(async_client, b"a" * 2000)                       # exactly at the limit
    assert ok.status_code == 202
    too_big = await upload(async_client, b"b" * 2001)
    assert too_big.status_code == 413 and too_big.json()["code"] == "FILE_TOO_LARGE"
    assert len(stored_files(knowledge_storage_dir)) == 1               # the oversized file was never stored


async def test_oversized_content_length_rejected_early(async_client, monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_MAX_UPLOAD_BYTES", 1000)
    big = b"c" * (1000 + 70 * 1024)
    r = await upload(async_client, big)
    assert r.status_code == 413


async def test_missing_scope_and_source(async_client: AsyncClient):
    r = await async_client.post(f"{BASE}/documents/upload", files=upload_files(sample_txt()), headers=EDITOR)
    assert r.status_code == 422
    r = await upload(async_client, sample_txt(), scope="nope")
    assert r.status_code == 422
    r = await upload(async_client, sample_txt(), scope="corporate", source_id="00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404


# ------------------------------------------------------------------ duplicates
async def test_duplicate_detection_within_scope(async_client, knowledge_storage_dir, queued_jobs, db_session):
    first = await upload(async_client, sample_txt(), "one.txt")
    assert first.status_code == 202
    dup = await upload(async_client, sample_txt(), "renamed-copy.txt")          # same bytes, different name
    assert dup.status_code == 409
    d = dup.json()
    assert d["code"] == "CONFLICT" and d["details"]["code"] == "DUPLICATE_DOCUMENT"
    assert d["details"]["document_id"] == first.json()["document_id"] and d["details"]["job_id"] == first.json()["job_id"]
    assert len(stored_files(knowledge_storage_dir)) == 1 and len(queued_jobs) == 1
    assert (await db_session.execute(text("SELECT count(*) FROM documents"))).scalar() == 1
    assert (await db_session.execute(text("SELECT count(*) FROM knowledge_sources"))).scalar() == 1  # no orphan source

    changed = await upload(async_client, sample_txt(" One more sentence."))     # different content -> accepted
    assert changed.status_code == 202


async def test_same_content_allowed_in_different_scopes(async_client: AsyncClient):
    a = await upload(async_client, sample_txt(), scope="corporate")
    b = await upload(async_client, sample_txt(), scope="product:widget")
    c = await upload(async_client, sample_txt(), scope="product:gadget")
    assert a.status_code == b.status_code == c.status_code == 202
    assert (await upload(async_client, sample_txt(), scope="product:widget")).status_code == 409


async def test_concurrent_identical_uploads_create_exactly_one_document(
    async_client, knowledge_storage_dir, db_session
):
    results = await asyncio.gather(*[upload(async_client, sample_txt(" race"), f"r{i}.txt") for i in range(4)])
    codes = sorted(r.status_code for r in results)
    assert codes == [202, 409, 409, 409], codes
    assert (await db_session.execute(text("SELECT count(*) FROM documents"))).scalar() == 1
    assert (await db_session.execute(text("SELECT count(*) FROM knowledge_sources"))).scalar() == 1
    assert len(stored_files(knowledge_storage_dir)) == 1            # losers' originals were cleaned up


# ------------------------------------------------------------------ explicit sources
async def test_upload_into_existing_source(async_client: AsyncClient):
    src = (await async_client.post(f"{BASE}/sources", json={
        "title": "Blog", "source_type": "BLOG", "scope": "product:widget", "source_url": "https://example.com/blog"},
        headers=EDITOR)).json()
    r = await async_client.post(f"{BASE}/documents/upload", files=upload_files(sample_txt()),
                                data={"source_id": src["id"]}, headers=EDITOR)
    assert r.status_code == 202 and r.json()["source_id"] == src["id"]
    doc = (await async_client.get(f"{BASE}/documents/{r.json()['document_id']}", headers=EDITOR)).json()
    assert doc["scope"] == "product:widget"                         # inherited from the source
    bad = await async_client.post(f"{BASE}/documents/upload", files=upload_files(sample_txt(" x")),
                                  data={"source_id": src["id"], "scope": "corporate"}, headers=EDITOR)
    assert bad.status_code == 422                                   # scope mismatch is refused, not overridden


async def test_file_typed_source_only_accepts_its_kind(async_client: AsyncClient):
    src = (await async_client.post(f"{BASE}/sources", json={
        "title": "PDFs", "source_type": "PDF_DOCUMENT", "scope": "corporate"}, headers=EDITOR)).json()
    r = await async_client.post(f"{BASE}/documents/upload", files=upload_files(sample_txt()),
                                data={"source_id": src["id"]}, headers=EDITOR)
    assert r.status_code == 422 and "only accepts PDF" in r.json()["error"]
    ok = await async_client.post(f"{BASE}/documents/upload", files=upload_files(make_pdf([["x y z"]]), "a.pdf", "application/pdf"),
                                 data={"source_id": src["id"]}, headers=EDITOR)
    assert ok.status_code == 202


# ------------------------------------------------------------------ brand-scope isolation
async def test_documents_isolated_by_scope(async_client: AsyncClient):
    corp = (await upload(async_client, sample_txt(" corp"), scope="corporate")).json()
    prod = (await upload(async_client, sample_txt(" prod"), scope="product:widget")).json()
    for scope, expected in (("corporate", corp["document_id"]), ("product:widget", prod["document_id"])):
        listed = (await async_client.get(f"{BASE}/documents", params={"scope": scope}, headers=EDITOR)).json()
        assert [d["id"] for d in listed] == [expected] and listed[0]["scope"] == scope
    assert (await async_client.get(f"{BASE}/documents", params={"scope": "product:gadget"}, headers=EDITOR)).json() == []
    assert len((await async_client.get(f"{BASE}/documents", headers=EDITOR)).json()) == 2
    one = (await async_client.get(f"{BASE}/documents", params={"source_id": prod["source_id"]}, headers=EDITOR)).json()
    assert [d["id"] for d in one] == [prod["document_id"]]


async def test_database_enforces_scope_consistency(async_client: AsyncClient, db_session):
    from sqlalchemy.exc import IntegrityError

    r = (await upload(async_client, sample_txt(), scope="corporate")).json()
    with pytest.raises(IntegrityError):   # a document cannot live in a different scope than its source
        await db_session.execute(text(
            "INSERT INTO documents (id, source_id, scope_key, title, original_filename, file_kind, content_type, size_bytes,"
            " content_hash, storage_backend, storage_key, status, metadata, created_by) VALUES (gen_random_uuid(), :s,"
            " 'product:other', 't', 'f', 'TXT', 'text/plain', 1, 'h', 'local', 'k', 'PENDING', '{}'::jsonb, 'u')"),
            {"s": r["source_id"]})
    await db_session.rollback()
    with pytest.raises(IntegrityError):   # nor can a chunk
        await db_session.execute(text(
            "INSERT INTO document_chunks (id, document_id, scope_key, chunk_index, content, heading_path, char_count,"
            " token_estimate, content_hash, metadata) VALUES (gen_random_uuid(), :d, 'product:other', 0, 'c', '[]'::jsonb,"
            " 1, 1, 'h', '{}'::jsonb)"), {"d": r["document_id"]})
    await db_session.rollback()


# ------------------------------------------------------------------ access classification
async def test_restricted_content_visible_only_to_creator_and_reviewers(async_client: AsyncClient):
    r = await upload(async_client, sample_txt(), access_classification="RESTRICTED")   # created by erin
    assert r.status_code == 202
    ids = r.json()
    for hdr, visible in ((EDITOR, True), (REVIEWER, True), (EDITOR2, False)):
        code = lambda path: async_client.get(f"{BASE}{path}", headers=hdr)  # noqa: E731
        assert (await code(f"/sources/{ids['source_id']}")).status_code == (200 if visible else 404)
        assert (await code(f"/documents/{ids['document_id']}")).status_code == (200 if visible else 404)
        assert (await code(f"/documents/{ids['document_id']}/chunks")).status_code == (200 if visible else 404)
        assert (await code(f"/jobs/{ids['job_id']}")).status_code == (200 if visible else 404)
        assert len((await code("/documents")).json()) == (1 if visible else 0)
        assert len((await code("/sources")).json()) == (1 if visible else 0)
    assert (await async_client.post(f"{BASE}/jobs/{ids['job_id']}/retry", headers=EDITOR2)).status_code == 404


# ------------------------------------------------------------------ jobs
async def test_job_endpoints(async_client: AsyncClient, queued_jobs):
    ids = (await upload(async_client, sample_txt())).json()
    job = (await async_client.get(f"{BASE}/jobs/{ids['job_id']}", headers=EDITOR)).json()
    assert job["status"] == "QUEUED" and job["attempts"] == 0 and job["max_attempts"] == settings.INGESTION_MAX_ATTEMPTS
    assert (await async_client.get(f"{BASE}/jobs/00000000-0000-0000-0000-000000000000", headers=EDITOR)).status_code == 404
    r = await async_client.post(f"{BASE}/jobs/{ids['job_id']}/retry", headers=EDITOR)    # still queued: not retryable
    assert r.status_code == 409 and r.json()["details"]["code"] == "JOB_NOT_RETRYABLE"
    assert len(queued_jobs) == 1


async def test_enqueue_failure_marks_job_failed_and_can_be_retried(async_client, monkeypatch, queued_jobs):
    def broken(job_id):
        raise ConnectionError("broker down")

    real = knowledge_service.enqueue_ingestion_job
    monkeypatch.setattr(knowledge_service, "enqueue_ingestion_job", broken)
    r = await upload(async_client, sample_txt())
    assert r.status_code == 202 and r.json()["job_status"] == "FAILED" and r.json()["error_code"] == "QUEUE_UNAVAILABLE"
    assert (await async_client.get(f"{BASE}/documents/{r.json()['document_id']}", headers=EDITOR)).status_code == 200  # nothing lost
    assert (await upload(async_client, sample_txt())).status_code == 409                                              # stored once

    monkeypatch.setattr(knowledge_service, "enqueue_ingestion_job", real)
    retry = await async_client.post(f"{BASE}/jobs/{r.json()['job_id']}/retry", headers=EDITOR)
    assert retry.status_code == 202 and retry.json()["status"] == "QUEUED"
    assert len(queued_jobs) == 1
