#!/usr/bin/env python3
"""Initialise the Early Access EVALUATION knowledge set (run once from a trusted machine, against the hosted database).

    cd backend && python ../scripts/hosted/init_evaluation_set.py --check      # verify the files only; touches nothing
    cd backend && python ../scripts/hosted/init_evaluation_set.py              # load into the evaluation scope

What it loads, into the EVALUATION scope only (``product:eval-*``, default ``product:eval-early-access``) and never into
``corporate``:
  * the derived PUBLIC website evidence set (docs/knowledge/evidence-set/, hash-verified against its manifest): one PENDING
    knowledge source and six PENDING documents with usage permission UNDETERMINED, processed in-process (no Celery);
  * the PROPOSED Brand Constitution (docs/brand/evolutyz-brand-constitution.draft.json) as a constitution version of the
    evaluation scope, submitted for review (status IN_REVIEW). It is NOT approved.

What it deliberately does NOT do: approve anything, grant EXTERNAL_MARKETING_OK, or authorize anything for evaluation. That is an
explicit, recorded decision by an administrator (admin screen -> Evaluation set), so "authorized for evaluation" is never
something a script quietly asserts. Re-running is safe: existing documents (same content hash) and constitutions are skipped.

Environment: DATABASE_URL (the runtime role), KNOWLEDGE_STORAGE_BACKEND / S3_* (where the original files go), EVALUATION_SCOPE.
"""
import argparse
import asyncio
import hashlib
import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import select  # noqa: E402

from app.brain import evaluation as ev  # noqa: E402
from app.brain.constitution.service import ConstitutionService  # noqa: E402
from app.brain.ingestion.processor import process_ingestion_job  # noqa: E402
from app.brain.ingestion.storage import get_storage, new_storage_key  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.database.session import AsyncSessionLocal, SyncSessionLocal, async_engine  # noqa: E402
from app.models.brand_constitution import BrandConstitution  # noqa: E402
from app.models.knowledge import (Document, IngestionJob, JobStatus, KnowledgeSource, ProvenanceClass)  # noqa: E402
from app.schemas.brand import ConstitutionCreate  # noqa: E402

SET = ROOT / "docs" / "knowledge" / "evidence-set"
DRAFT = ROOT / "docs" / "brand" / "evolutyz-brand-constitution.draft.json"
SOURCE_TITLE = "Evolutyz website: public sample information (Early Access evaluation only)"
ACTOR = "evaluation-loader"


def verify_manifest() -> dict:
    manifest = json.loads((SET / "manifest.json").read_text())
    for doc in manifest["documents"]:
        text = (SET / doc["file"]).read_text()
        if hashlib.sha256(text.encode()).hexdigest() != doc["file_sha256"]:
            raise SystemExit(f"{doc['file']} does not match the manifest (changed since it was built).")
        for p in doc["passages"]:
            if hashlib.sha256(p["text"].encode()).hexdigest() != p["quote_sha256"]:
                raise SystemExit(f"manifest passage hash mismatch in {doc['file']}")
    return manifest


def load_documents(manifest: dict, scope: str) -> None:
    scope_type, _, product = scope.partition(":")
    storage = get_storage()
    with SyncSessionLocal() as s:
        src = s.execute(select(KnowledgeSource).where(KnowledgeSource.scope_key == scope, KnowledgeSource.title == SOURCE_TITLE)).scalar_one_or_none()
        if src is None:
            src = KnowledgeSource(title=SOURCE_TITLE, source_type="COMPANY_WEBSITE", source_url="https://www.evolutyz.com/", scope_key=scope,
                                  scope_type=scope_type, product_key=product, access_classification="PUBLIC", approval_status="PENDING",
                                  trust_class="OFFICIAL_COMPANY", domain="www.evolutyz.com", crawl_policy="AUTO", crawl_status="NEVER_CRAWLED",
                                  created_by=ACTOR)
            s.add(src)
            s.commit()
            print(f"source created: {src.id} (PENDING, public, scope {scope})")
        job_ids = []
        for d in manifest["documents"]:
            data = (SET / d["file"]).read_bytes()
            sha = hashlib.sha256(data).hexdigest()
            if s.execute(select(Document.id).where(Document.scope_key == scope, Document.content_hash == sha)).first():
                print(f"skip (already loaded): {d['file']}")
                continue
            key = new_storage_key(scope)
            storage.put(key, data)
            doc = Document(source_id=src.id, scope_key=scope, title=d["title"][:300], original_filename=d["file"], file_kind="MARKDOWN",
                           content_type="text/markdown", size_bytes=len(data), content_hash=sha, storage_backend=storage.backend_name,
                           storage_key=key, status="PENDING", doc_metadata={}, created_by=ACTOR,
                           provenance_class=ProvenanceClass.PUBLIC_CRAWLED.value,        # verbatim derivation of public website pages
                           usage_permission="UNDETERMINED", document_category=d.get("document_category"), source_url=d.get("source_url"))
            s.add(doc)
            s.flush()
            job = IngestionJob(document_id=doc.id, status=JobStatus.QUEUED.value, attempts=0, max_attempts=settings.INGESTION_MAX_ATTEMPTS, created_by=ACTOR)
            s.add(job)
            s.commit()
            job_ids.append((d["file"], job.id))
    for name, job_id in job_ids:
        outcome = process_ingestion_job(job_id)
        print(f"processed {name}: {outcome.status} ({outcome.chunk_count} chunks)")


async def load_constitution(scope: str) -> None:
    payload = json.loads(DRAFT.read_text())
    async with AsyncSessionLocal() as db:
        existing = (await db.execute(select(BrandConstitution.id).where(BrandConstitution.scope_key == scope).limit(1))).first()
        if existing:
            print("constitution: already present for this scope, skipped")
            return
        svc = ConstitutionService(db)
        c = await svc.create_draft(ConstitutionCreate(scope=scope, title="PROPOSED Brand Constitution (Early Access evaluation, not approved)",
                                                      change_summary="Loaded for the Early Access evaluation. A proposal derived from the public website; not approved.",
                                                      rules=payload["rules"], source_references=payload["source_references"]), ACTOR)
        try:
            c = await svc.submit(c.id, ACTOR)
            print(f"constitution v{c.version_number} created and submitted: status {c.status} (PROPOSED, NOT approved)")
        except Exception as exc:                                    # an incomplete proposal stays a draft: still usable once authorized
            print(f"constitution v{c.version_number} created as DRAFT (could not be submitted: {getattr(exc, 'message', exc)})")


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="verify the source files and the target scope; change nothing")
    args = ap.parse_args()
    scope = settings.EVALUATION_SCOPE
    if not ev.is_evaluation_scope(scope):
        raise SystemExit(f"EVALUATION_SCOPE must look like product:eval-<name> (got {scope!r}); the official scope is never loaded by this script.")
    manifest = verify_manifest()
    json.loads(DRAFT.read_text())
    print(f"verified {len(manifest['documents'])} documents (hashes match) and the proposed constitution file; target scope: {scope}")
    if args.check:
        print("--check: nothing was changed.")
        return
    try:
        load_documents(manifest, scope)
        await load_constitution(scope)
    finally:
        await async_engine.dispose()
    print("\nNext: sign in as an administrator -> People & access -> Evaluation set, and authorize what the reviewers may use (with a reason).")


if __name__ == "__main__":
    asyncio.run(main())
