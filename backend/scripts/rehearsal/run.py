"""End-to-end Blog Writing Agent rehearsal against a DISPOSABLE scratch database (never the live one).

  cd backend && PYTHONPATH=. .venv/bin/python scripts/rehearsal/run.py [--keep]

Creates database evolutyz_scratch_rehearsal on the local cluster, provisions the three roles, migrates (including
0011, scratch only), loads the minimal Brand Constitution (docs/brand/evolutyz-brand-constitution.minimal.json) and approves it there, seeds test documents with permissions
simulated there, starts a scripted model server and a real API process, runs the workflow checks over HTTP, then drops
the database. With --keep it leaves the API (127.0.0.1:8100) and model (127.0.0.1:9099) running until Ctrl-C.
Credentials come from the external credentials file; nothing secret is printed or read from .env."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND))
SCRATCH = "evolutyz_scratch_rehearsal"
API_PORT, MODEL_PORT = 8100, 9099
BASE = f"http://127.0.0.1:{API_PORT}/api/v1"

os.environ["DATABASE_URL"] = f"postgresql://placeholder@127.0.0.1:5435/{SCRATCH}"   # host/db only; real creds come from the creds file
from tests import db_roles  # noqa: E402

ids = db_roles.configure(os.environ["DATABASE_URL"])
ids.test_db = SCRATCH   # the harness would derive <db>_test; this rehearsal uses the scratch name directly
from app.core.config import settings  # noqa: E402

settings.DATABASE_URL = ids.app_url(SCRATCH).render_as_string(hide_password=False)   # this process runs as evolutyz_app too
settings.ASYNC_DATABASE_URL = None


def setup_database() -> None:
    db_roles.drop_database(SCRATCH)
    db_roles.ensure_database(SCRATCH)
    db_roles.provision_database(SCRATCH)
    from alembic import command
    from alembic.config import Config
    from app.core.config import settings

    settings.MIGRATION_DATABASE_URL = ids.migrator_url(SCRATCH).render_as_string(hide_password=False)
    settings.MIGRATION_ROLE = db_roles.OWNER_ROLE
    cfg = Config(str(BACKEND / "alembic.ini")); cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    command.upgrade(cfg, "head")


EVIDENCE_DIR = BACKEND.parent / "docs" / "knowledge" / "evidence-set"
MINIMAL_JSON = BACKEND.parent / "docs" / "brand" / "evolutyz-brand-constitution.minimal.json"
GENERIC_TITLE = "Evolutyz | AI & Product Engineering Partner"


def evidence_docs():
    """(title, source_url, text, category) of the derived evidence set; these are the documents the real workflow will use."""
    manifest = json.loads((EVIDENCE_DIR / "manifest.json").read_text())
    return [(d["title"], d["source_url"], (EVIDENCE_DIR / d["file"]).read_text(), d["document_category"]) for d in manifest["documents"]]


def seed_documents() -> None:
    """SCRATCH DATABASE ONLY: approval and permission are SIMULATED here so the workflow can be exercised; nothing of this touches
    the live database."""
    from sqlalchemy import text
    from tests.governance_helpers import make_doc

    ids = []
    for title, url, body, category in evidence_docs():
        chunks = [b.strip() for b in body.split("\n## ") if b.strip()]
        did = make_doc(texts=chunks, permission="EXTERNAL_MARKETING_OK", approval="APPROVED", provenance="INTERNAL_CURATED", title=title)
        ids.append((did, url, title, len(chunks)))
    # a document that must NEVER be used: not cleared for external marketing, with client content
    uncleared = make_doc(texts=["Mastercard case study: client metrics and testimonial that are not cleared for external use."],
                         permission="UNDETERMINED", approval="PENDING", provenance="PUBLIC_CRAWLED", title=GENERIC_TITLE)
    engine = db_roles.new_owner_engine(SCRATCH)
    with engine.begin() as conn:
        for did, url, title, n in ids:
            conn.execute(text("UPDATE documents SET source_url = :u WHERE id = :d"), {"u": url, "d": did})
            for i in range(n):
                conn.execute(text("UPDATE document_chunks SET heading_path = CAST(:h AS jsonb) WHERE document_id = :d AND chunk_index = :i"),
                             {"h": json.dumps([title]), "d": did, "i": i})
        conn.execute(text("UPDATE documents SET source_url = 'https://www.evolutyz.com/case-studies/example' WHERE id = :d"), {"d": uncleared})
    engine.dispose()


def start_api(storage: str) -> subprocess.Popen:
    env = dict(os.environ)
    env.update({"DATABASE_URL": ids.app_url(SCRATCH).render_as_string(hide_password=False), "ENVIRONMENT": "development",
                "DEV_AUTH_ENABLED": "true",
                # Real Anthropic + OpenAI CLIENTS talking to the scripted local server; real keys can never be used here.
                "LLM_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "mock-anthropic-key", "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{MODEL_PORT}",
                "ANTHROPIC_MODEL": "mock-claude", "IMAGE_PROVIDER": "openai", "OPENAI_API_KEY": "mock-openai-key",
                "OPENAI_BASE_URL": f"http://127.0.0.1:{MODEL_PORT}/v1", "OPENAI_IMAGE_MODEL": "mock-gpt-image", "LLM_MAX_RETRIES": "0",
                "OPENROUTER_API_KEY": "", "IMAGE_GENERATION_MODEL": "", "KNOWLEDGE_STORAGE_DIR": storage, "ASYNC_DATABASE_URL": "",
                "BACKEND_CORS_ORIGINS": '["http://localhost:3100","http://127.0.0.1:3100","http://localhost:3000"]'})
    log = open(os.path.join(storage, "..", "api.log"), "w")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(API_PORT)],
                            cwd=BACKEND, env=env, stdout=log, stderr=subprocess.STDOUT)
    import httpx
    for _ in range(60):
        try:
            if httpx.get(f"http://127.0.0.1:{API_PORT}/api/v1/health", timeout=2).status_code in (200, 503):
                return proc
        except httpx.HTTPError:
            time.sleep(0.5)
    proc.kill(); raise RuntimeError("API did not start")


def main() -> int:
    keep = "--keep" in sys.argv
    import httpx
    from scripts.rehearsal import mock_model

    results = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append(bool(ok)); print(("PASS  " if ok else "FAIL  ") + name + (f"   [{detail}]" if detail and not ok else ""), flush=True)

    tmp = tempfile.mkdtemp(prefix="blog-rehearsal-"); storage = os.path.join(tmp, "storage"); os.makedirs(storage)
    try:
        setup_database(); seed_documents()
    except BaseException:
        db_roles.drop_database(SCRATCH); raise
    mock_model.start(MODEL_PORT)
    api = start_api(storage)

    def cleanup(*_a):
        api.terminate()
        try: api.wait(10)
        except Exception: api.kill()
        db_roles.drop_database(SCRATCH)
        print("scratch database dropped; temp dir:", tmp, flush=True)

    signal.signal(signal.SIGTERM, lambda *a: (cleanup(), sys.exit(0)))
    try:
        c = httpx.Client(base_url=BASE, timeout=120)
        H = lambda user, roles: {"X-Dev-User-Id": user, "X-Dev-Roles": roles}   # noqa: E731
        W, J = H("wanda", "content_editor"), H("jules", "content_reviewer")
        BE, BR = H("alice", "brand_editor"), H("rita", "brand_reviewer")
        req = {"topic": "How AI-powered quality engineering speeds up enterprise releases", "audience": "VP Engineering at enterprise platform teams",
               "brief": "Explain test automation, CI/CD and AI-powered QA for enterprise platform teams."}

        # 0. readiness before anything is approved
        r = c.get("/blog/readiness", headers=W)
        rd = r.json()
        check("readiness: not ready, and says why", r.status_code == 200 and not rd["can_generate"] and {b["code"] for b in rd["blockers"]} == {"NO_APPROVED_CONSTITUTION"}, r.text[:200])
        check("readiness shows provider and model names but no key", rd["text_model"] == {"provider": "anthropic", "model": "mock-claude", "configured": True}
              and "mock-anthropic-key" not in r.text and "mock-openai-key" not in r.text)
        check("readiness: approved knowledge counted (uncleared document excluded)", rd["evidence"]["approved_documents"] == 6, str(rd["evidence"]))

        # 1. fail closed without a constitution
        r = c.post("/blog/drafts", json=req, headers=W)
        check("no approved constitution -> 404 NO_APPROVED_CONSTITUTION", r.status_code == 404 and r.json()["code"] == "NO_APPROVED_CONSTITUTION", r.text)

        # 2. load the MINIMAL constitution as DRAFT, submit and approve it in the scratch database only (two different people)
        body = json.loads(MINIMAL_JSON.read_text())
        r = c.post("/brand/constitutions", json=body, headers=BE)
        check("minimal constitution loads as DRAFT", r.status_code == 201 and r.json()["status"] == "DRAFT", r.text)
        cid = r.json()["id"]
        check("constitution submit", c.post(f"/brand/constitutions/{cid}/submit", headers=BE).status_code == 200)
        check("constitution approve (scratch DB only)", c.post(f"/brand/constitutions/{cid}/approve", json={"comment": "rehearsal"}, headers=BR).status_code == 200)
        check("readiness: ready to write", c.get("/blog/readiness", headers=W).json()["can_generate"] is True)

        # 3. generate (real Anthropic client, scripted server)
        r = c.post("/blog/drafts", json=req, headers=W)
        check("draft created", r.status_code == 201, r.text)
        d = r.json()
        docs_cited = {x["title"] for x in d["citations"]}
        check("citations only from the cleared evidence set", len(docs_cited) >= 2 and not any("case-studies" in (x["source_url"] or "") for x in d["citations"]), str(docs_cited))
        check("citations have readable titles, excerpts and source links", all(x["display_title"] and x["excerpt"] and x["source_url"] for x in d["citations"]))
        check("claims tied to evidence, no warnings", len(d["claims"]) >= 2 and d["warnings"] == [], str(d["warnings"]))
        check("status DRAFT, not published", d["status"] == "DRAFT" and d["reviewer_id"] is None)
        check("complete article structure", d["body_markdown"].startswith("# ") and "## Conclusion" in d["body_markdown"] and d["image_suggestions"] and d["outline"])
        m = d["generation_meta"]
        check("provider, model and usage recorded", m["provider"] == "anthropic" and m["model"] == "mock-claude" and m["usage"]["calls"] == 2 and m["usage"]["input_tokens"] > 0, str(m))
        check("no secret in the draft response", "mock-anthropic-key" not in r.text and "mock-openai-key" not in r.text)
        # 3b. accidental duplicate
        r = c.post("/blog/drafts", json=req, headers=W)
        check("identical immediate request -> 409 DUPLICATE_REQUEST (no second generation)", r.status_code == 409 and r.json()["code"] == "DUPLICATE_REQUEST" and r.json()["details"]["existing_draft_id"] == d["id"], r.text[:200])
        # 4. edit
        r = c.put(f"/blog/drafts/{d['id']}", json={"title": "Faster releases with quality built in", "body_markdown": d["body_markdown"] + "\n\nEdited by a person."}, headers=W)
        check("edit saved and flagged", r.status_code == 200 and any(w["type"] == "EDITED_AFTER_GENERATION" for w in r.json()["warnings"]), r.text)
        r = c.put(f"/blog/drafts/{d['id']}", json={"body_markdown": "A game-changing paragraph that is long enough."}, headers=W)
        check("edit with a banned phrase is refused only if blocking (warn-level phrases are allowed with a warning)", r.status_code == 200 and any(w["type"] == "BANNED_PHRASE" for w in r.json()["warnings"]), r.text[:160])
        r = c.put(f"/blog/drafts/{d['id']}", json={"body_markdown": "Mastercard improved release speed with us, which is a long enough sentence."}, headers=W)
        check("edit naming a client is refused (prohibited claim)", r.status_code == 422 and r.json()["code"] == "DRAFT_VIOLATES_BRAND_RULES", r.text[:160])
        # 5. regenerate
        r = c.post(f"/blog/drafts/{d['id']}/regenerate", json={"feedback": "Make the introduction more concrete about release speed."}, headers=J)
        check("regenerate with feedback; history and usage accumulate", r.status_code == 200 and "Revised to address" in r.json()["body_markdown"]
              and r.json()["generation_meta"]["history"] and r.json()["generation_meta"]["usage"]["calls"] == 3, r.text[:200])
        d = r.json()
        # 6. images (real OpenAI client, scripted server)
        r = c.post(f"/blog/drafts/{d['id']}/images/0/generate", json={}, headers=W)
        check("image generated and stored", r.status_code == 200 and r.json()["image_suggestions"][0]["asset"]["content_type"] == "image/png"
              and r.json()["image_suggestions"][0]["asset"]["provider"] == "openai", r.text[:200])
        img = c.get(f"/blog/drafts/{d['id']}/images/0", headers=J)
        check("image served with auth", img.status_code == 200 and img.content[:8] == b"\x89PNG\r\n\x1a\n")
        check("image refused without auth", c.get(f"/blog/drafts/{d['id']}/images/0").status_code == 401)
        r = c.post(f"/blog/drafts/{d['id']}/images/1/generate", json={"prompt": "A delivery pipeline [[reject]]"}, headers=W)
        check("image provider safety refusal -> 422 IMAGE_REJECTED", r.status_code == 422 and r.json()["code"] == "IMAGE_REJECTED", r.text[:160])
        r = c.post(f"/blog/drafts/{d['id']}/images/1/generate", json={"prompt": "A delivery pipeline [[ratelimit]]"}, headers=W)
        check("image provider rate limit -> 429 IMAGE_RATE_LIMITED with retry hint", r.status_code == 429 and r.json()["code"] == "IMAGE_RATE_LIMITED" and r.json()["details"]["retry_after_seconds"] == 5, r.text[:160])
        # 7. export
        md = c.get(f"/blog/drafts/{d['id']}/export?format=markdown", headers=J); ht = c.get(f"/blog/drafts/{d['id']}/export?format=html", headers=J)
        check("markdown export with sources and not-approved marker", md.status_code == 200 and "## Sources" in md.text and "STATUS: DRAFT" in md.text)
        check("html export", ht.status_code == 200 and "<article>" in ht.text and "not approved for publication" in ht.text)
        # 8. review
        check("requester cannot review own draft", c.post(f"/blog/drafts/{d['id']}/review", json={"decision": "APPROVE", "comment": "self"}, headers=H("wanda", "content_editor,content_reviewer")).status_code == 403)
        check("review needs a comment", c.post(f"/blog/drafts/{d['id']}/review", json={"decision": "APPROVE", "comment": ""}, headers=J).status_code == 422)
        r = c.post(f"/blog/drafts/{d['id']}/review", json={"decision": "APPROVE", "comment": "Reads well and is grounded."}, headers=J)
        check("reviewer approves (still not published)", r.status_code == 200 and r.json()["status"] == "APPROVED")
        check("approved draft can no longer be edited/regenerated", c.put(f"/blog/drafts/{d['id']}", json={"title": "Too late now"}, headers=W).status_code == 409)
        check("approved export has no not-approved marker", "STATUS" not in c.get(f"/blog/drafts/{d['id']}/export", headers=J).text)
        # 9. failure conditions (provider errors are typed; nothing is saved)
        def fails(marker, status, code, label):
            r = c.post("/blog/drafts", json={**req, "brief": req["brief"] + " " + marker}, headers=W)
            check(label, r.status_code == status and r.json()["code"] == code, r.text[:160])
        fails("[[bad-json]]", 502, "LLM_BAD_RESPONSE", "provider answers with garbage -> 502 LLM_BAD_RESPONSE")
        fails("[[truncate]]", 502, "LLM_BAD_RESPONSE", "answer cut off at the token limit -> 502 LLM_BAD_RESPONSE")
        fails("[[auth]]", 502, "LLM_AUTH_FAILED", "provider rejects the key -> 502 LLM_AUTH_FAILED")
        fails("[[ratelimit]]", 429, "LLM_RATE_LIMITED", "provider rate limit -> 429 LLM_RATE_LIMITED")
        fails("[[overloaded]]", 502, "LLM_PROVIDER_ERROR", "provider overloaded -> 502 LLM_PROVIDER_ERROR")
        fails("[[notfound]]", 502, "LLM_PROVIDER_ERROR", "unknown model -> 502 LLM_PROVIDER_ERROR")
        fails("[[refuse]]", 422, "LLM_REFUSED", "model refuses -> 422 LLM_REFUSED")
        fails("[[client]]", 422, "DRAFT_VIOLATES_BRAND_RULES", "model names a client -> 422, nothing saved")
        r = c.post("/blog/drafts", json={"topic": "Quantum sandwich recipes", "audience": "Chefs", "brief": "Write about sourdough fermentation timelines."}, headers=W)
        check("no matching evidence -> 422 INSUFFICIENT_EVIDENCE", r.status_code == 422 and r.json()["code"] == "INSUFFICIENT_EVIDENCE")
        r = c.post("/blog/drafts", json=req, headers=J)
        check("reviewer role cannot create drafts", r.status_code == 403)
        listed = c.get("/blog/drafts", headers=J).json()
        check("only the successful draft was saved", len(listed) == 1 and listed[0]["status"] == "APPROVED", str(len(listed)))
        # 10. revoking permission takes effect immediately; readiness follows
        d2 = c.post("/blog/drafts", json={**req, "brief": req["brief"] + " Second variant."}, headers=W).json()
        from sqlalchemy import text
        eng = db_roles.new_owner_engine(SCRATCH)
        with eng.begin() as conn:
            conn.execute(text("UPDATE documents SET usage_permission = 'INTERNAL_ONLY'"))
        eng.dispose()
        r = c.post(f"/blog/drafts/{d2['id']}/regenerate", json={"feedback": "Try once more please."}, headers=W)
        check("permission revoked -> regeneration refused (INSUFFICIENT_EVIDENCE)", r.status_code == 422 and r.json()["code"] == "INSUFFICIENT_EVIDENCE", r.text[:150])
        check("readiness follows: no approved knowledge", "NO_APPROVED_KNOWLEDGE" in {b["code"] for b in c.get("/blog/readiness", headers=W).json()["blockers"]})
        print(f"\n{sum(results)}/{len(results)} checks passed", flush=True)
        if keep:
            with db_roles.new_owner_engine(SCRATCH).begin() as conn:
                conn.execute(text("UPDATE documents SET usage_permission = 'EXTERNAL_MARKETING_OK' WHERE approval_status = 'APPROVED'"))
            # leave the system as a fresh demo: remove the drafts made by the automated checks
            with db_roles.new_owner_engine(SCRATCH).begin() as conn:
                conn.execute(text("TRUNCATE blog_drafts"))
            print(f"KEEP: API http://127.0.0.1:{API_PORT} (dev auth on, scripted model). Ctrl-C / SIGTERM to drop the scratch DB.", flush=True)
            while True:
                time.sleep(60)
        return 0 if all(results) else 1
    finally:
        if not keep or sys.exc_info()[0] is not None:
            cleanup()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        db_roles.drop_database(SCRATCH); print("scratch database dropped")
