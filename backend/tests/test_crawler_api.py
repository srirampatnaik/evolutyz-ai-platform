"""Public-web API: source registration/provenance, crawl permissions, pages, reingest, conflicts, review, auth."""
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from app.core.config import settings
from tests.crawl_helpers import FakeSite, HOST, LONG, article, make_engine, make_job, make_source, run_crawl
from tests.knowledge_helpers import BASE, EDITOR, EDITOR2, REVIEWER

SRC = {"title": "Company site", "source_type": "COMPANY_WEBSITE", "scope": "corporate",
       "source_url": "https://www.testco.example/", "access_classification": "PUBLIC"}


async def register(client, **over):
    r = await client.post(f"{BASE}/sources", json={**SRC, **over}, headers=EDITOR)
    assert r.status_code == 201, r.text
    return r.json()


async def approved(client, **over):
    src = await register(client, **over)
    r = await client.post(f"{BASE}/sources/{src['id']}/approve", headers=REVIEWER)
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ registration / provenance
async def test_register_public_sources_with_provenance(async_client: AsyncClient):
    s = await register(async_client)
    assert s["domain"] == "www.testco.example" and s["trust_class"] == "OFFICIAL_COMPANY" and s["origin"] == "OFFICIAL"
    assert s["crawl_policy"] == "AUTO" and s["crawl_status"] == "NEVER_CRAWLED" and s["approval_status"] == "PENDING"
    assert s["source_url"] == "https://www.testco.example/" and s["last_crawled_at"] is None and s["created_at"]
    assert s["last_successful_ingestion_at"] is None and s["crawl_error"] is None and s["access_classification"] == "PUBLIC"


@pytest.mark.parametrize("stype,expected_trust,expected_origin", [
    ("COMPANY_WEBSITE", "OFFICIAL_COMPANY", "OFFICIAL"), ("BLOG", "OFFICIAL_COMPANY", "OFFICIAL"),
    ("PRODUCT_WEBSITE", "OFFICIAL_PRODUCT", "OFFICIAL"), ("SOCIAL_CONTENT", "APPROVED_SOCIAL", "OFFICIAL"),
    ("THIRD_PARTY_ARTICLE", "THIRD_PARTY", "THIRD_PARTY"),
])
async def test_default_trust_classification_per_source_type(async_client, stype, expected_trust, expected_origin):
    s = await register(async_client, source_type=stype, title=stype)
    assert s["trust_class"] == expected_trust and s["origin"] == expected_origin


async def test_case_studies_and_public_references_need_explicit_trust_class(async_client: AsyncClient):
    for stype in ("CASE_STUDY", "PUBLIC_REFERENCE"):
        r = await async_client.post(f"{BASE}/sources", json={**SRC, "source_type": stype}, headers=EDITOR)
        assert r.status_code == 422, stype
        ok = await async_client.post(f"{BASE}/sources", json={**SRC, "source_type": stype, "trust_class": "THIRD_PARTY"}, headers=EDITOR)
        assert ok.status_code == 201 and ok.json()["origin"] == "THIRD_PARTY"


@pytest.mark.parametrize("over", [
    {"source_type": "THIRD_PARTY_ARTICLE", "trust_class": "OFFICIAL_COMPANY"},      # third party cannot be labelled official
    {"source_type": "COMPANY_WEBSITE", "trust_class": "THIRD_PARTY"},               # official site cannot be third party
    {"source_url": "http://127.0.0.1/admin"}, {"source_url": "http://169.254.169.254/"}, {"source_url": "http://localhost/"},
    {"source_url": "file:///etc/passwd"}, {"source_url": "ftp://example.com/"}, {"source_url": "https://u:p@testco.example/"},
    {"source_url": "https://www.testco.example:8443/"},
    {"source_type": "TXT_DOCUMENT", "source_url": None, "trust_class": "OFFICIAL_COMPANY"},
    {"crawl_config": {"seed_urls": ["https://other.example/x"]}},                   # seeds must stay on the source's domain
    {"crawl_config": {"max_pages": 99999}}, {"crawl_config": {"max_depth": 99}}, {"crawl_config": {"request_delay_seconds": 0}},
    {"crawl_config": {"allowed_paths": ["no-leading-slash"]}}, {"crawl_config": {"bogus": 1}},
])
async def test_invalid_public_sources_rejected(async_client: AsyncClient, over):
    r = await async_client.post(f"{BASE}/sources", json={**SRC, **over}, headers=EDITOR)
    assert r.status_code == 422, r.text


async def test_crawl_config_is_stored_with_defaults(async_client: AsyncClient):
    cfg = {"seed_urls": ["https://www.testco.example/our-work", "https://www.testco.example/our-story/"],
           "max_depth": 1, "max_pages": 10, "allowed_paths": ["/our-work"], "excluded_paths": ["/our-work/drafts"]}
    s = await register(async_client, crawl_config=cfg)
    assert s["crawl_config"]["seed_urls"] == cfg["seed_urls"] and s["crawl_config"]["max_pages"] == 10
    assert s["crawl_config"]["request_delay_seconds"] == settings.CRAWL_REQUEST_DELAY_SECONDS and s["crawl_config"]["follow_sitemaps"] is True


async def test_linkedin_is_registered_as_approved_access_only(async_client: AsyncClient):
    s = await register(async_client, title="LinkedIn", source_type="SOCIAL_CONTENT",
                       source_url="https://www.linkedin.com/company/evolutyz-corp/")
    assert s["crawl_policy"] == "APPROVED_ACCESS_ONLY" and s["trust_class"] == "APPROVED_SOCIAL" and s["domain"] == "www.linkedin.com"
    await async_client.post(f"{BASE}/sources/{s['id']}/approve", headers=REVIEWER)
    r = await async_client.post(f"{BASE}/sources/{s['id']}/crawl", headers=EDITOR)     # even approved: never fetched
    assert r.status_code == 403 and r.json()["code"] == "CRAWL_NOT_PERMITTED" and r.json()["details"]["code"] == "APPROVED_ACCESS_ONLY"


# ------------------------------------------------------------------ starting crawls
async def test_crawl_requires_an_approved_source(async_client: AsyncClient, crawl_queue):
    s = await register(async_client)
    r = await async_client.post(f"{BASE}/sources/{s['id']}/crawl", headers=EDITOR)
    assert r.status_code == 403 and r.json()["details"]["code"] == "SOURCE_NOT_APPROVED" and crawl_queue["crawls"] == []
    rej = await register(async_client, title="Other", source_url="https://www.other-site.example/")
    await async_client.post(f"{BASE}/sources/{rej['id']}/reject", json={"comment": "no"}, headers=REVIEWER)
    assert (await async_client.post(f"{BASE}/sources/{rej['id']}/crawl", headers=EDITOR)).status_code == 403


async def test_start_crawl_creates_a_queued_job_with_resolved_options(async_client: AsyncClient, crawl_queue):
    s = await approved(async_client)
    r = await async_client.post(f"{BASE}/sources/{s['id']}/crawl", headers=EDITOR)
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["status"] == "QUEUED" and job["source_id"] == s["id"] and job["created_by"] == "erin"
    assert job["options"]["seed_urls"] == ["https://www.testco.example/"]                    # defaults to the source URL
    assert job["options"]["max_pages"] == settings.CRAWL_DEFAULT_MAX_PAGES and job["options"]["follow_sitemaps"] is True
    assert [str(j) for j in crawl_queue["crawls"]] == [job["id"]]
    assert (await async_client.get(f"{BASE}/sources/{s['id']}", headers=EDITOR)).json()["crawl_status"] == "QUEUED"
    got = (await async_client.get(f"{BASE}/crawl-jobs/{job['id']}", headers=REVIEWER)).json()
    assert got["id"] == job["id"] and got["stats"] == {}


async def test_post_crawl_with_source_in_body_and_overrides(async_client: AsyncClient, crawl_queue):
    s = await approved(async_client, crawl_config={"max_pages": 30, "max_depth": 3})
    body = {"source_id": s["id"], "max_pages": 5, "seed_urls": ["https://www.testco.example/our-work"], "excluded_paths": ["/x"]}
    r = await async_client.post(f"{BASE}/crawl", json=body, headers=EDITOR)
    assert r.status_code == 202
    o = r.json()["options"]
    assert o["max_pages"] == 5 and o["max_depth"] == 3 and o["seed_urls"] == ["https://www.testco.example/our-work"]
    assert o["excluded_paths"] == ["/x"]
    assert (await async_client.post(f"{BASE}/crawl", json={"max_pages": 3}, headers=EDITOR)).status_code == 422   # registry required


async def test_crawl_overrides_cannot_exceed_hard_limits_or_leave_the_domain(async_client: AsyncClient):
    s = await approved(async_client)
    for bad in ({"max_pages": settings.CRAWL_HARD_MAX_PAGES + 1}, {"max_depth": settings.CRAWL_HARD_MAX_DEPTH + 1}, {"max_pages": 0}):
        assert (await async_client.post(f"{BASE}/sources/{s['id']}/crawl", json=bad, headers=EDITOR)).status_code == 422
    for seeds in (["https://evil.example/x"], ["http://127.0.0.1/"], ["file:///etc/passwd"], ["https://blogs.testco.example/"]):
        r = await async_client.post(f"{BASE}/sources/{s['id']}/crawl", json={"seed_urls": seeds}, headers=EDITOR)
        assert r.status_code == 422, seeds


async def test_only_one_active_crawl_per_source(async_client: AsyncClient):
    s = await approved(async_client)
    first = await async_client.post(f"{BASE}/sources/{s['id']}/crawl", headers=EDITOR)
    second = await async_client.post(f"{BASE}/sources/{s['id']}/crawl", headers=EDITOR)
    assert first.status_code == 202 and second.status_code == 409
    assert second.json()["details"]["code"] == "CRAWL_ALREADY_ACTIVE" and second.json()["details"]["job_id"] == first.json()["id"]


async def test_queue_outage_marks_job_failed(async_client, monkeypatch):
    import app.brain.knowledge.crawl_service as cs

    def broken(job_id):
        raise ConnectionError("broker down")

    monkeypatch.setattr(cs, "enqueue_crawl_job", broken)
    s = await approved(async_client)
    r = await async_client.post(f"{BASE}/sources/{s['id']}/crawl", headers=EDITOR)
    assert r.status_code == 202 and r.json()["status"] == "FAILED" and r.json()["error_code"] == "QUEUE_UNAVAILABLE"
    again = await async_client.post(f"{BASE}/sources/{s['id']}/crawl", headers=EDITOR)   # failure is not "active": can retry
    assert again.status_code == 202


# ------------------------------------------------------------------ authorization
async def test_crawl_endpoints_require_the_right_roles(async_client: AsyncClient):
    s = await approved(async_client)
    sid, none = s["id"], "00000000-0000-0000-0000-000000000000"
    for method, path in [("post", f"/sources/{sid}/crawl"), ("post", "/crawl"), ("get", f"/crawl-jobs/{none}"),
                         ("get", f"/sources/{sid}/pages"), ("get", f"/pages/{none}"), ("post", f"/pages/{none}/reingest"),
                         ("get", "/conflicts"), ("post", f"/documents/{none}/approve")]:
        assert (await getattr(async_client, method)(f"{BASE}{path}")).status_code == 401, path          # unauthenticated
    brand = {"X-Dev-User-Id": "bob", "X-Dev-Roles": "brand_editor,brand_reviewer"}
    assert (await async_client.post(f"{BASE}/sources/{sid}/crawl", headers=brand)).status_code == 403   # wrong role family
    assert (await async_client.post(f"{BASE}/sources/{sid}/crawl", headers=REVIEWER)).status_code == 403  # reviewers can't crawl
    assert (await async_client.post(f"{BASE}/pages/{none}/reingest", headers=REVIEWER)).status_code == 403
    assert (await async_client.get(f"{BASE}/sources/{sid}/pages", headers=REVIEWER)).status_code == 200  # but can read
    assert (await async_client.post(f"{BASE}/documents/{none}/approve", headers=EDITOR)).status_code == 403


async def test_production_rejects_dev_headers_on_crawl_endpoints(async_client, monkeypatch):
    s = await approved(async_client)
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert (await async_client.post(f"{BASE}/sources/{s['id']}/crawl", headers=EDITOR)).status_code == 401


async def test_restricted_sources_hide_crawl_data_from_other_editors(async_client: AsyncClient):
    s = await approved(async_client, access_classification="RESTRICTED")                   # created by erin
    job = (await async_client.post(f"{BASE}/sources/{s['id']}/crawl", headers=EDITOR)).json()
    assert (await async_client.post(f"{BASE}/sources/{s['id']}/crawl", headers=EDITOR2)).status_code == 404
    assert (await async_client.get(f"{BASE}/crawl-jobs/{job['id']}", headers=EDITOR2)).status_code == 404
    assert (await async_client.get(f"{BASE}/sources/{s['id']}/pages", headers=EDITOR2)).status_code == 404
    assert (await async_client.get(f"{BASE}/crawl-jobs/{job['id']}", headers=REVIEWER)).status_code == 200


# ------------------------------------------------------------------ pages / revisions / reingest
async def crawled_source(client, knowledge_storage_dir, site, **kw):
    s = await approved(client)
    from sqlalchemy import update  # noqa: F401
    from app.database.session import SyncSessionLocal
    from app.models.knowledge import KnowledgeSource

    with SyncSessionLocal() as db:   # attach the fake site's domain (registered above) to the source id
        src = db.get(KnowledgeSource, uuid.UUID(s["id"]))
        assert src.domain == HOST
    run_crawl(make_engine(site, knowledge_storage_dir, inline=True), uuid.UUID(s["id"]), max_depth=1, **kw)
    return s


async def test_pages_list_detail_and_revision_history(async_client, knowledge_storage_dir):
    import httpx

    version = {"v": 1}
    site = FakeSite().add("/robots.txt", "", ctype="text/plain")
    site.add("/", lambda r: httpx.Response(200, text=article("TestCo Home", [LONG * 2 + f"edition {version['v']}"], links=["/private"]),
                                           headers={"content-type": "text/html"}))
    s = await crawled_source(async_client, knowledge_storage_dir, site)
    version["v"] = 2
    run_crawl(make_engine(site, knowledge_storage_dir, inline=True), uuid.UUID(s["id"]), max_depth=0)

    listed = (await async_client.get(f"{BASE}/sources/{s['id']}/pages", headers=EDITOR)).json()
    home = next(p for p in listed if p["url"] == "https://www.testco.example/")
    assert home["status"] == "INGESTED" and home["title"] == "TestCo Home" and home["content_hash"] and home["scope"] == "corporate"
    assert home["first_discovered_at"] and home["last_fetched_at"] and home["last_successful_ingestion_at"] and home["http_status"] == 200
    by_status = (await async_client.get(f"{BASE}/sources/{s['id']}/pages", params={"status": "failed"}, headers=EDITOR)).json()
    assert all(p["status"] == "FAILED" for p in by_status)

    detail = (await async_client.get(f"{BASE}/pages/{home['id']}", headers=EDITOR)).json()
    assert detail["source_trust_class"] == "OFFICIAL_COMPANY" and detail["source_origin"] == "OFFICIAL"
    assert [(r["revision_number"], r["is_current"]) for r in detail["revisions"]] == [(2, True), (1, False)]
    assert detail["revisions"][0]["document_id"] != detail["revisions"][1]["document_id"]
    assert detail["current_document_id"] == detail["revisions"][0]["document_id"] and detail["metadata"]["final_url"]
    doc = (await async_client.get(f"{BASE}/documents/{detail['current_document_id']}", headers=EDITOR)).json()
    assert doc["status"] == "PROCESSED" and doc["approval_status"] == "PENDING" and doc["superseded_at"] is None
    old = (await async_client.get(f"{BASE}/documents/{detail['revisions'][1]['document_id']}", headers=EDITOR)).json()
    assert old["superseded_at"] is not None                                    # history kept and marked superseded
    assert (await async_client.get(f"{BASE}/pages/00000000-0000-0000-0000-000000000000", headers=EDITOR)).status_code == 404


async def test_reingest_queues_a_task_and_respects_permissions(async_client, knowledge_storage_dir, crawl_queue):
    site = FakeSite().add("/robots.txt", "", ctype="text/plain").add("/", article("TestCo Home", [LONG * 2]))
    s = await crawled_source(async_client, knowledge_storage_dir, site)
    page = (await async_client.get(f"{BASE}/sources/{s['id']}/pages", headers=EDITOR)).json()[0]
    r = await async_client.post(f"{BASE}/pages/{page['id']}/reingest", headers=EDITOR)
    assert r.status_code == 202 and r.json() == {"page_id": page["id"], "task_id": "reingest-task-1", "queued": True, "force": False}
    forced = await async_client.post(f"{BASE}/pages/{page['id']}/reingest", params={"force": "true"}, headers=EDITOR)
    assert forced.json()["force"] is True and [f for _, f in crawl_queue["reingests"]] == [False, True]


async def test_reingest_unchanged_skipped_changed_versioned_and_force_regenerates(async_client, knowledge_storage_dir):
    import httpx

    version = {"v": 1}
    site = FakeSite().add("/robots.txt", "", ctype="text/plain")
    site.add("/", lambda r: httpx.Response(200, text=article("TestCo Home", [LONG * 2 + f"edition {version['v']}"]),
                                           headers={"content-type": "text/html"}))
    s = await crawled_source(async_client, knowledge_storage_dir, site)
    page_id = uuid.UUID((await async_client.get(f"{BASE}/sources/{s['id']}/pages", headers=EDITOR)).json()[0]["id"])
    eng = make_engine(site, knowledge_storage_dir, inline=True)
    assert eng.reingest_page(page_id)["status"] == "UNCHANGED"
    from app.database.session import SyncSessionLocal
    from sqlalchemy import func, select
    from app.models.knowledge import IngestionJob

    with SyncSessionLocal() as db:
        jobs = db.execute(select(func.count()).select_from(IngestionJob)).scalar()
    eng.reingest_page(page_id, force=True)                                       # same content: chunks regenerated via a new job
    with SyncSessionLocal() as db:
        assert db.execute(select(func.count()).select_from(IngestionJob)).scalar() == jobs + 1
    version["v"] = 2
    assert eng.reingest_page(page_id)["outcome"] == "NEW_REVISION"
    detail = (await async_client.get(f"{BASE}/pages/{page_id}", headers=EDITOR)).json()
    assert len(detail["revisions"]) == 2


async def test_reingest_never_bypasses_robots_or_approval(async_client, knowledge_storage_dir):
    site = FakeSite().add("/robots.txt", "User-agent: *\nDisallow: /\n", ctype="text/plain").add("/", article("X", [LONG * 2]))
    sid = make_source()
    from app.database.session import SyncSessionLocal
    from app.models.crawl import WebPage
    from app.brain.crawler.engine import url_hash

    with SyncSessionLocal() as db:
        p = WebPage(source_id=sid, scope_key="corporate", url="https://www.testco.example/", url_hash=url_hash("https://www.testco.example/"),
                    domain="testco.example", depth=0, discovered_via="MANUAL", status="DISCOVERED", page_metadata={})
        db.add(p); db.commit(); pid = p.id
    assert make_engine(site, knowledge_storage_dir).reingest_page(pid)["error_code"] == "ROBOTS_DISALLOWED" and site.hits("/") == 0
    unapproved = make_source(approved=False, scope="product:x")
    with SyncSessionLocal() as db:
        p2 = WebPage(source_id=unapproved, scope_key="product:x", url="https://www.testco.example/", url_hash="b" * 64,
                     domain="testco.example", depth=0, discovered_via="MANUAL", status="DISCOVERED", page_metadata={})
        db.add(p2); db.commit(); pid2 = p2.id
    assert make_engine(site, knowledge_storage_dir).reingest_page(pid2)["error_code"] == "CRAWL_NOT_PERMITTED"


# ------------------------------------------------------------------ conflicts + content approval
async def test_conflicts_endpoint_lists_flagged_statistics(async_client, knowledge_storage_dir):
    site = FakeSite().add("/robots.txt", "", ctype="text/plain")
    site.add("/", article("Home", [LONG * 2], links=["/about", "/story"]))
    site.add("/about", article("About", ["Founded in 2010 by placeholder people. " + LONG]))
    site.add("/story", article("Story", ["Founded in 2012 by placeholder people. " + LONG]))
    await crawled_source(async_client, knowledge_storage_dir, site)
    rows = (await async_client.get(f"{BASE}/conflicts", params={"scope": "corporate", "status": "open"}, headers=EDITOR)).json()
    assert len(rows) == 1 and rows[0]["metric"] == "founded_year" and rows[0]["scope"] == "corporate"
    assert {o["value"] for o in rows[0]["occurrences"]} == {2010, 2012}
    assert all(o["url"] and o["trust_class"] == "OFFICIAL_COMPANY" for o in rows[0]["occurrences"])
    assert (await async_client.get(f"{BASE}/conflicts", params={"scope": "product:other"}, headers=EDITOR)).json() == []
    assert (await async_client.get(f"{BASE}/conflicts", params={"scope": "bogus"}, headers=EDITOR)).status_code == 422


async def test_crawled_documents_need_explicit_review_by_someone_else(async_client, knowledge_storage_dir):
    site = FakeSite().add("/robots.txt", "", ctype="text/plain").add("/", article("TestCo Home", [LONG * 2]))
    s = await crawled_source(async_client, knowledge_storage_dir, site)
    doc_id = (await async_client.get(f"{BASE}/documents", params={"scope": "corporate"}, headers=EDITOR)).json()[0]["id"]
    assert (await async_client.get(f"{BASE}/documents/{doc_id}", headers=EDITOR)).json()["approval_status"] == "PENDING"
    assert (await async_client.post(f"{BASE}/documents/{doc_id}/reject", json={}, headers=REVIEWER)).status_code == 422
    both = {"X-Dev-User-Id": "erin", "X-Dev-Roles": "knowledge_editor,knowledge_reviewer"}   # crawl was created by erin
    sod = await async_client.post(f"{BASE}/documents/{doc_id}/approve", headers=both)
    assert sod.status_code == 403 and sod.json()["code"] == "SEPARATION_OF_DUTIES"
    ok = await async_client.post(f"{BASE}/documents/{doc_id}/approve", json={"comment": "verified"}, headers=REVIEWER)
    assert ok.status_code == 200 and ok.json()["approval_status"] == "APPROVED"
    assert (await async_client.post(f"{BASE}/documents/{doc_id}/approve", headers=REVIEWER)).status_code == 409
