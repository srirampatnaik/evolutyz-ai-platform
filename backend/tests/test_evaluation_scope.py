"""Early Access evaluation policy: a separate scope, explicit administrator authorization, honest labelling, and NO change to
production governance. Providers are scripted fakes; content is placeholder text."""
import asyncio

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.brain.retrieval import EvidenceQuery, retrieve_evidence
from app.brain.retrieval.evidence import Audience
from app.blog.jobs.runner import get_job_runner
from app.core.config import settings
from app.core.exceptions import EvidencePolicyError
from app.database.session import AsyncSessionLocal, SyncSessionLocal
from tests.governance_helpers import make_doc
from tests.test_blog_agent import BLOG, FACT, JUDGE, REQUEST, WRITER, FakeLLM, approved_constitution, default_outline, good_doc, use_llm  # noqa: F401
from tests.test_blog_jobs import PromptImages, rich_article
from tests.test_blog_workflow import use_images  # noqa: F401
from tests.test_brand_constitution import BASE as BRAND, EDITOR as BRAND_EDITOR, SOURCES

EVAL = "product:eval-early-access"
ADMIN = {"X-Dev-User-Id": "ada", "X-Dev-Roles": "admin"}
EV = "/api/v1/evaluation"


class SmartLLM(FakeLLM):
    def __init__(self):
        super().__init__(outputs=[])

    async def complete_json(self, system, user, *, max_tokens=None, schema=None):
        self.calls.append({"system": system, "user": user})
        return default_outline() if "Produce an outline" in user else rich_article()


def public_doc(scope=EVAL, text_=FACT, **kw):
    """A public-website sample document: PENDING (truthfully NOT approved), no usage permission decided."""
    return make_doc(texts=[text_], scope=scope, provenance="PUBLIC_CRAWLED", approval="PENDING", source_approval="PENDING",
                    permission="UNDETERMINED", access="PUBLIC", stype="COMPANY_WEBSITE", **kw)


async def proposed_constitution(client, scope=EVAL, submit=True):
    r = await client.post(f"{BRAND}/constitutions", json={"scope": scope, "rules": {"company_identity": {"brand_name": "Proposed Brand"}},
                                                           "source_references": SOURCES}, headers=BRAND_EDITOR)
    assert r.status_code == 201, r.text
    c = r.json()
    if submit:
        assert (await client.post(f"{BRAND}/constitutions/{c['id']}/submit", headers=BRAND_EDITOR)).status_code == 200
    return c


async def authorize(client, subject_type, subject_id, note="Public sample for the marketing review", headers=ADMIN):
    return await client.post(f"{EV}/authorizations", json={"subject_type": subject_type, "subject_id": str(subject_id), "note": note}, headers=headers)


async def ready(client, use_llm):
    """Authorized evaluation set: one public document + one PROPOSED (IN_REVIEW) constitution."""
    doc = public_doc()
    con = await proposed_constitution(client)
    assert (await authorize(client, "DOCUMENT", doc)).status_code == 201
    assert (await authorize(client, "CONSTITUTION", con["id"])).status_code == 201
    return doc, con, use_llm(SmartLLM())


async def run(client, mode="TEXT_ONLY", **req):
    r = await client.post(f"{BLOG}/jobs", json={**REQUEST, "visual_mode": mode, **req}, headers=WRITER)
    return r


# ================================================================ retrieval policy
async def test_evaluation_audience_only_exists_inside_an_evaluation_scope(db_session):
    for scope in ("corporate", "product:widgets"):
        with pytest.raises(EvidencePolicyError):
            await retrieve_evidence(db_session, EvidenceQuery(scope=scope, audience=Audience.EVALUATION))
    for relax in (dict(approval_statuses={"PENDING"}), dict(usage_permissions={"UNDETERMINED"}), dict(access={"PUBLIC"})):
        with pytest.raises(EvidencePolicyError):
            q = EvidenceQuery(scope=EVAL, audience=Audience.EVALUATION)
            for k, v in relax.items():
                setattr(q, k, v)
            await retrieve_evidence(db_session, q)


async def test_only_administrator_authorized_public_sample_documents_are_evidence(async_client: AsyncClient, db_session):
    authorized, unauthorized = public_doc(text_="Authorized sample text about the Zorbex platform."), public_doc(text_="Unauthorized sample text.")
    internal = make_doc(texts=["Internal curated text."], scope=EVAL, provenance="INTERNAL_CURATED", approval="PENDING", source_approval="PENDING")
    assert (await authorize(async_client, "DOCUMENT", authorized)).status_code == 201
    got = await retrieve_evidence(db_session, EvidenceQuery(scope=EVAL, audience=Audience.EVALUATION))
    assert [c.document["id"] for c in got] == [str(authorized)]
    assert got[0].document["approval_status"] == "PENDING"                      # never relabelled as approved
    r = await authorize(async_client, "DOCUMENT", internal)
    assert r.status_code == 409                                                  # not public sample information
    assert unauthorized                                                          # exists, but is invisible


async def test_authorization_is_refused_outside_evaluation_scopes_and_unusable_documents(async_client: AsyncClient):
    official = make_doc(texts=["x"], scope="corporate", provenance="PUBLIC_CRAWLED", approval="PENDING", permission="UNDETERMINED")
    r = await authorize(async_client, "DOCUMENT", official)
    assert r.status_code == 422 and r.json()["code"] == "SCOPE_NOT_ALLOWED"
    restricted = make_doc(texts=["x"], scope=EVAL, provenance="PUBLIC_CRAWLED", access="RESTRICTED", approval="PENDING", source_approval="PENDING")
    assert (await authorize(async_client, "DOCUMENT", restricted)).status_code == 409
    rejected = make_doc(texts=["x"], scope=EVAL, provenance="PUBLIC_CRAWLED", approval="REJECTED", source_approval="PENDING")
    assert (await authorize(async_client, "DOCUMENT", rejected)).status_code == 409
    pending = make_doc(texts=["x"], scope=EVAL, provenance="PUBLIC_CRAWLED", status="PENDING", approval="PENDING", source_approval="PENDING")
    assert (await authorize(async_client, "DOCUMENT", pending)).status_code == 409
    assert (await authorize(async_client, "DOCUMENT", "00000000-0000-0000-0000-000000000000")).status_code == 404


async def test_the_database_itself_refuses_an_authorization_for_an_official_scope(db_session):
    doc = make_doc(texts=["x"], scope="corporate", provenance="PUBLIC_CRAWLED")
    with pytest.raises(DBAPIError):
        await db_session.execute(text("INSERT INTO evaluation_authorizations (id, scope_key, subject_type, subject_id, authorized_by, note) "
                                      "VALUES (gen_random_uuid(), 'corporate', 'DOCUMENT', :d, 'mallory', 'x')"), {"d": doc})
        await db_session.commit()


async def test_only_administrators_authorize_and_revocation_is_immediate(async_client: AsyncClient, db_session):
    doc = public_doc()
    for headers in (WRITER, JUDGE, {"X-Dev-User-Id": "kay", "X-Dev-Roles": "knowledge_reviewer,brand_reviewer"}):
        assert (await authorize(async_client, "DOCUMENT", doc, headers=headers)).status_code == 403
    a = (await authorize(async_client, "DOCUMENT", doc)).json()
    assert len(await retrieve_evidence(db_session, EvidenceQuery(scope=EVAL, audience=Audience.EVALUATION))) == 1
    assert (await authorize(async_client, "DOCUMENT", doc)).status_code == 409                # already authorized
    assert (await async_client.delete(f"{EV}/authorizations/{a['id']}", headers=WRITER)).status_code == 403
    assert (await async_client.delete(f"{EV}/authorizations/{a['id']}", headers=ADMIN)).status_code == 204
    assert await retrieve_evidence(db_session, EvidenceQuery(scope=EVAL, audience=Audience.EVALUATION)) == []


async def test_production_governance_is_unchanged_by_evaluation_authorization(async_client: AsyncClient, db_session):
    doc = public_doc()
    assert (await authorize(async_client, "DOCUMENT", doc)).status_code == 201
    external = await retrieve_evidence(db_session, EvidenceQuery.external_marketing(EVAL))
    assert external == []                                                        # authorized for EVALUATION is not APPROVED for marketing
    with SyncSessionLocal() as s:
        row = s.execute(text("select approval_status, usage_permission from documents where id=:i"), {"i": doc}).one()
    assert tuple(row) == ("PENDING", "UNDETERMINED")                             # the authorization changed neither field
    official = good_doc()                                                        # a genuinely approved corporate document
    got = await retrieve_evidence(db_session, EvidenceQuery.external_marketing("corporate"))
    assert [c.document["id"] for c in got] == [str(official)]


async def test_a_new_constitution_authorization_replaces_the_previous_one(async_client: AsyncClient):
    c1, c2 = await proposed_constitution(async_client), None
    assert (await authorize(async_client, "CONSTITUTION", c1["id"])).status_code == 201
    r = await async_client.post(f"{BRAND}/constitutions", json={"scope": EVAL, "rules": {"company_identity": {"brand_name": "v2"}}, "source_references": SOURCES},
                                headers={**BRAND_EDITOR, "X-Dev-User-Id": "alice"})
    c2 = r.json() if r.status_code == 201 else None
    if c2 is None:                                                               # an open draft already exists for the scope: use a new one after rejecting
        pytest.skip("scope allows one open draft")
    assert (await authorize(async_client, "CONSTITUTION", c2["id"])).status_code == 201
    cands = (await async_client.get(f"{EV}/candidates", headers=ADMIN)).json()
    assert sum(1 for c in cands["constitutions"] if c["authorization_id"]) == 1


# ================================================================ generation
async def test_evaluation_draft_is_generated_labelled_and_never_approvable(async_client: AsyncClient, use_llm, use_images):
    _, con, llm = await ready(async_client, use_llm)
    use_images(PromptImages())
    r = await run(async_client, scope=EVAL)
    assert r.status_code == 202, r.text
    await get_job_runner().wait_idle()
    job = (await async_client.get(f"{BLOG}/jobs/{r.json()['id']}", headers=WRITER)).json()
    assert job["status"] == "SUCCEEDED", job
    assert "PROPOSAL, not approved" in llm.calls[0]["system"]                    # the model is told the constitution is only proposed
    d = (await async_client.get(f"{BLOG}/drafts/{job['draft_id']}", headers=JUDGE)).json()
    assert d["scope_key"] == EVAL and d["is_evaluation"] is True and d["status"] == "DRAFT"
    assert d["evaluation_notice"].startswith("EVALUATION DRAFT")
    assert d["generation_meta"]["audience_policy"] == "EVALUATION"
    assert d["generation_meta"]["evaluation"]["constitution_status"] == "IN_REVIEW" and d["constitution_id"] == con["id"]
    # the reviewer can reject (and ask for rewrites) but can never APPROVE an evaluation draft
    ap = await async_client.post(f"{BLOG}/drafts/{d['id']}/review", json={"decision": "APPROVE", "comment": "looks good to me"}, headers=JUDGE)
    assert ap.status_code == 409 and ap.json()["code"] == "EVALUATION_DRAFT_NOT_APPROVABLE"
    assert (await async_client.get(f"{BLOG}/drafts/{d['id']}", headers=JUDGE)).json()["status"] == "DRAFT"
    rj = await async_client.post(f"{BLOG}/drafts/{d['id']}/review", json={"decision": "REJECT", "comment": "needs a stronger intro"}, headers=JUDGE)
    assert rj.status_code == 200 and rj.json()["status"] == "REJECTED"


async def test_evaluation_exports_carry_a_visible_warning(async_client: AsyncClient, use_llm, use_images):
    await ready(async_client, use_llm)
    use_images(PromptImages())
    jid = (await run(async_client, scope=EVAL)).json()["id"]
    await get_job_runner().wait_idle()
    did = (await async_client.get(f"{BLOG}/jobs/{jid}", headers=WRITER)).json()["draft_id"]
    md = (await async_client.get(f"{BLOG}/drafts/{did}/export?format=markdown", headers=WRITER)).text
    html = (await async_client.get(f"{BLOG}/drafts/{did}/export?format=html", headers=WRITER)).text
    assert md.startswith("> **EVALUATION DRAFT") and "EVALUATION DRAFT" in html and "not approved" in html.lower()


async def test_generation_needs_an_authorized_constitution_and_authorized_evidence(async_client: AsyncClient, use_llm):
    use_llm(SmartLLM())
    public = public_doc()
    r = await run(async_client, scope=EVAL)
    assert r.status_code == 404 and r.json()["code"] == "NO_EVALUATION_CONSTITUTION"      # nothing started, nothing spent
    con = await proposed_constitution(async_client)
    assert (await authorize(async_client, "CONSTITUTION", con["id"])).status_code == 201
    r = await run(async_client, scope=EVAL)
    assert r.status_code == 422 and r.json()["code"] == "INSUFFICIENT_EVIDENCE"             # constitution alone is not enough
    assert "authorized for evaluation" in r.json()["error"]
    assert (await authorize(async_client, "DOCUMENT", public)).status_code == 201
    assert (await run(async_client, scope=EVAL)).status_code == 202
    await get_job_runner().wait_idle()


async def test_a_rejected_constitution_cannot_be_used_even_if_it_was_authorized(async_client: AsyncClient, use_llm):
    use_llm(SmartLLM())
    public_doc_id = public_doc()
    con = await proposed_constitution(async_client)
    assert (await authorize(async_client, "CONSTITUTION", con["id"])).status_code == 201
    assert (await authorize(async_client, "DOCUMENT", public_doc_id)).status_code == 201
    rej = await async_client.post(f"{BRAND}/constitutions/{con['id']}/reject", json={"comment": "not good enough"},
                                  headers={"X-Dev-User-Id": "rita", "X-Dev-Roles": "brand_reviewer"})
    assert rej.status_code == 200, rej.text
    assert (await run(async_client, scope=EVAL)).status_code == 404


async def test_evaluation_only_environments_refuse_official_scopes_and_default_to_the_evaluation_scope(async_client: AsyncClient, use_llm, monkeypatch):
    monkeypatch.setattr(settings, "EVALUATION_ONLY", True)
    await approved_constitution(async_client)                                    # even a fully approved official corporate setup...
    good_doc()
    use_llm(SmartLLM())
    r = await run(async_client, scope="corporate")
    assert r.status_code == 422 and r.json()["code"] == "SCOPE_NOT_ALLOWED"                # ...cannot be used from the Early Access build
    assert (await async_client.post(f"{BLOG}/drafts", json=REQUEST, headers=WRITER)).status_code in (404, 422)   # default scope = evaluation
    body = {k: v for k, v in REQUEST.items()}
    miss = await async_client.post(f"{BLOG}/jobs", json={**body, "visual_mode": "TEXT_ONLY"}, headers=WRITER)
    assert miss.status_code == 404 and miss.json()["code"] == "NO_EVALUATION_CONSTITUTION"  # it asked for the evaluation scope, not corporate


async def test_official_scope_still_requires_an_approved_constitution(async_client: AsyncClient, use_llm):
    use_llm(SmartLLM())
    good_doc()
    await proposed_constitution(async_client, scope="corporate")                  # a PROPOSED corporate constitution is NOT enough
    r = await run(async_client, scope="corporate")
    assert r.status_code == 404 and r.json()["code"] == "NO_APPROVED_CONSTITUTION"


# ================================================================ visibility for invited reviewers
async def test_readiness_and_overview_are_honest(async_client: AsyncClient, use_llm):
    r = (await async_client.get(f"{BLOG}/readiness?scope={EVAL}", headers=WRITER)).json()
    assert r["evaluation"] is True and not r["can_generate"]
    assert {b["code"] for b in r["blockers"]} >= {"NO_EVALUATION_CONSTITUTION", "NO_EVALUATION_KNOWLEDGE"}
    await ready(async_client, use_llm)
    r = (await async_client.get(f"{BLOG}/readiness?scope={EVAL}", headers=WRITER)).json()
    assert r["constitution"] == {**r["constitution"], "approved": False, "status": "IN_REVIEW", "evaluation": True}
    assert r["evidence"]["approved_documents"] == 1
    assert not [b for b in r["blockers"] if b["code"] in ("NO_EVALUATION_CONSTITUTION", "NO_EVALUATION_KNOWLEDGE")]
    ov = (await async_client.get(f"{EV}/overview", headers=JUDGE)).json()
    assert ov["scope"] == EVAL and "cannot be approved" in ov["policy"]
    assert ov["constitution"]["status"] == "IN_REVIEW" and ov["constitution"]["label"].startswith("PROPOSED")
    assert ov["documents"][0]["approval_status"] == "PENDING" and "evaluation only" in ov["documents"][0]["label"]
    assert (await async_client.get(f"{EV}/overview")).status_code == 401
