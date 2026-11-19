"""Phase A: reviewer-only, audited crawl-config updates; append-only source audit events (migration 0009);
shared source-row locking between config updates and crawl start / retry.

No test touches the network; sources and jobs are created directly in the isolated test database.
"""
import asyncio
import inspect
import os
import uuid

import pytest
from alembic import command
from alembic.config import Config
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from tests.db_roles import new_owner_engine  # privileged identity: DDL, TRUNCATE, trigger/migration proofs

import app.brain.knowledge.crawl_service as crawl_service
from app.brain.knowledge.crawl_service import CrawlService
from app.core.auth import Principal, Role
from app.core.exceptions import ConflictError
from app.database.session import AsyncSessionLocal, SyncSessionLocal
from tests.crawl_helpers import HOST, make_job, make_source
from tests.knowledge_helpers import BASE, EDITOR, EDITOR2, REVIEWER

REVIEWER_P = Principal(user_id="rhea", roles=frozenset({Role.KNOWLEDGE_REVIEWER}))
EDITOR_P = Principal(user_id="erin", roles=frozenset({Role.KNOWLEDGE_EDITOR}))

STORED = {
    "seed_urls": ["https://www.testco.example/", "https://www.testco.example/about"], "max_depth": 3, "max_pages": 40,
    "excluded_paths": ["/private"], "allowed_paths": ["/"], "request_delay_seconds": 2.5, "follow_sitemaps": False,
    "use_feeds": True, "feed_urls": [], "render_js": False,
}


def cfg_url(sid) -> str:
    return f"{BASE}/sources/{sid}/crawl-config"


def events_url(sid) -> str:
    return f"{BASE}/sources/{sid}/events"


async def put(client, sid, body, headers=REVIEWER):
    return await client.put(cfg_url(sid), json=body, headers=headers)


def sql(statement: str, **params):
    engine = new_owner_engine()
    try:
        with engine.begin() as conn:
            result = conn.execute(text(statement), params)
            return result.fetchall() if result.returns_rows else []
    finally:
        engine.dispose()


def stored_config(sid):
    return sql("SELECT crawl_config FROM knowledge_sources WHERE id = :i", i=str(sid))[0][0]


def event_count(sid=None) -> int:
    if sid is None:
        return sql("SELECT count(*) FROM knowledge_source_events")[0][0]
    return sql("SELECT count(*) FROM knowledge_source_events WHERE source_id = :i", i=str(sid))[0][0]


def set_approval(sid, status: str) -> None:
    with SyncSessionLocal() as s:
        s.execute(text("UPDATE knowledge_sources SET approval_status = :s WHERE id = :i"), {"s": status, "i": str(sid)})
        s.commit()


def insert_event(sid, **over):
    row = {"i": str(uuid.uuid4()), "s": str(sid), "t": "CRAWL_CONFIG_UPDATED", "a": "rhea", "c": "why",
           "n": '{"render_js": true}'}
    row.update(over)
    return sql("INSERT INTO knowledge_source_events (id, source_id, event_type, actor_id, comment, new_config) "
               "VALUES (:i, :s, :t, :a, :c, CAST(:n AS jsonb))", **row)


# ====================================================================== permissions
async def test_only_reviewers_can_change_the_crawl_config(async_client: AsyncClient):
    sid = make_source(config=dict(STORED))
    body = {"render_js": True, "comment": "enable"}
    assert (await async_client.put(cfg_url(sid), json=body)).status_code == 401
    assert (await put(async_client, sid, body, EDITOR)).status_code == 403
    both = {"X-Dev-User-Id": "dual", "X-Dev-Roles": "knowledge_editor,knowledge_reviewer"}
    assert (await put(async_client, sid, body, both)).status_code == 200      # a reviewer role is what counts
    brand = {"X-Dev-User-Id": "bea", "X-Dev-Roles": "brand_reviewer"}
    assert (await put(async_client, sid, {"render_js": False, "comment": "x"}, brand)).status_code == 403
    assert event_count(sid) == 1                                               # only the permitted call left a trail


async def test_unknown_source_is_404(async_client: AsyncClient):
    r = await put(async_client, uuid.uuid4(), {"render_js": True, "comment": "x"})
    assert r.status_code == 404


async def test_editors_and_reviewers_can_read_the_audit_trail(async_client: AsyncClient):
    sid = make_source(config=dict(STORED))
    assert (await put(async_client, sid, {"render_js": True, "comment": "go"})).status_code == 200
    assert (await async_client.get(events_url(sid))).status_code == 401
    for who in (EDITOR, REVIEWER):
        r = await async_client.get(events_url(sid), headers=who)
        assert r.status_code == 200 and len(r.json()) == 1
    assert (await async_client.get(events_url(uuid.uuid4()), headers=EDITOR)).status_code == 404


async def test_audit_trail_of_a_restricted_source_is_hidden_from_other_editors(async_client: AsyncClient):
    sid = make_source(config=dict(STORED), access="RESTRICTED", created_by="erin")
    assert (await put(async_client, sid, {"render_js": True, "comment": "go"})).status_code == 200
    assert (await async_client.get(events_url(sid), headers=EDITOR)).status_code == 200          # the creator
    assert (await async_client.get(events_url(sid), headers=EDITOR2)).status_code == 404         # someone else


# ====================================================================== request validation
@pytest.mark.parametrize("body", [
    {"render_js": True},                                           # no comment
    {"render_js": True, "comment": ""},
    {"render_js": True, "comment": "   "},
    {"comment": "nothing to change"},                              # neither field
    {"render_js": True, "comment": "x", "max_pages": 5},           # unrelated settings are not editable here
    {"render_js": True, "comment": "x", "seed_urls": ["https://www.testco.example/"]},
    {"render_js": "maybe", "comment": "x"},
    {},
])
async def test_request_body_validation(async_client: AsyncClient, body):
    sid = make_source(config=dict(STORED))
    assert (await put(async_client, sid, body)).status_code == 422
    assert stored_config(sid) == STORED and event_count() == 0


@pytest.mark.parametrize("host", [
    "*.cdn.example", "cdn.*.example", "https://cdn.example", "cdn.example:8443", "cdn.example/path", "cdn.example?x=1",
    "user@cdn.example", "10.0.0.1", "93.184.216.34", "[::1]", "localhost", "intranet.local", "svc.internal",
    "metadata.google.internal", "cdn", "a b.example", "-bad.example", "bad-.example", "cdn..example", ".cdn.example",
    "cdn.example.", "xn--.", "linkedin.com", "www.linkedin.com", "company.linkedin.com", "facebook.com", "x.com",
    "под.example", "", "a" * 64 + ".example", ("a." * 130) + "example",
])
async def test_invalid_hosts_are_rejected(async_client: AsyncClient, host):
    sid = make_source(config=dict(STORED))
    r = await put(async_client, sid, {"render_js": True, "render_allowed_hosts": [host], "comment": "x"})
    assert r.status_code == 422, host
    assert stored_config(sid) == STORED and event_count() == 0


async def test_at_most_ten_hosts_and_no_duplicates(async_client: AsyncClient):
    sid = make_source(config=dict(STORED))
    ten = [f"h{i}.cdn.example" for i in range(10)]
    r = await put(async_client, sid, {"render_js": True, "render_allowed_hosts": ten + ["h10.cdn.example"], "comment": "x"})
    assert r.status_code == 422
    r = await put(async_client, sid, {"render_js": True, "render_allowed_hosts": ten, "comment": "ten is fine"})
    assert r.status_code == 200 and len(r.json()["crawl_config"]["render_allowed_hosts"]) == 10
    dup = await put(async_client, sid, {"render_allowed_hosts": ["a.cdn.example", "A.CDN.example"], "comment": "x"})
    assert dup.status_code == 422                                              # case-insensitive duplicate
    twin = await put(async_client, sid, {"render_allowed_hosts": ["www.cdn.example", "cdn.example"], "comment": "x"})
    assert twin.status_code == 422                                             # www twin = same site for the crawler


async def test_hosts_are_exact_and_normalised_to_lowercase(async_client: AsyncClient):
    sid = make_source(config=dict(STORED))
    r = await put(async_client, sid, {"render_js": True, "render_allowed_hosts": ["API.Testco-Cdn.Example"],
                                      "comment": "api host"})
    assert r.status_code == 200 and r.json()["crawl_config"]["render_allowed_hosts"] == ["api.testco-cdn.example"]


async def test_the_source_own_host_is_always_allowed_and_must_not_be_listed(async_client: AsyncClient):
    sid = make_source(config=dict(STORED))
    for own in (HOST, HOST.removeprefix("www.")):
        r = await put(async_client, sid, {"render_js": True, "render_allowed_hosts": [own], "comment": "x"})
        assert r.status_code == 422, own
    assert event_count() == 0


async def test_hosts_require_rendering_to_be_enabled(async_client: AsyncClient):
    sid = make_source(config=dict(STORED))
    r = await put(async_client, sid, {"render_allowed_hosts": ["cdn.example"], "comment": "x"})
    assert r.status_code == 422                                                # render_js is still false
    ok = await put(async_client, sid, {"render_js": True, "render_allowed_hosts": ["cdn.example"], "comment": "on"})
    assert ok.status_code == 200
    off = await put(async_client, sid, {"render_js": False, "comment": "off but hosts remain"})
    assert off.status_code == 422                                              # would leave an allowance behind
    off = await put(async_client, sid, {"render_js": False, "render_allowed_hosts": [], "comment": "off"})
    assert off.status_code == 200 and off.json()["crawl_config"]["render_allowed_hosts"] == []
    assert off.json()["crawl_config"]["render_js"] is False


async def test_no_change_is_refused_and_leaves_no_event(async_client: AsyncClient):
    sid = make_source(config=dict(STORED))
    r = await put(async_client, sid, {"render_js": False, "comment": "already false"})
    assert r.status_code == 409 and r.json()["details"]["code"] == "NO_CHANGE"
    assert (await put(async_client, sid, {"render_js": True, "comment": "on"})).status_code == 200
    again = await put(async_client, sid, {"render_js": True, "comment": "on again"})
    assert again.status_code == 409 and again.json()["details"]["code"] == "NO_CHANGE"
    assert event_count(sid) == 1


# ====================================================================== what may and may not be reconfigured
async def test_unrelated_crawl_settings_are_preserved_exactly(async_client: AsyncClient):
    sid = make_source(config=dict(STORED))
    r = await put(async_client, sid, {"render_js": True, "render_allowed_hosts": ["cdn.example"], "comment": "enable"})
    assert r.status_code == 200
    expected = {**STORED, "render_js": True, "render_allowed_hosts": ["cdn.example"]}
    assert stored_config(sid) == expected and r.json()["crawl_config"] == expected
    r2 = await put(async_client, sid, {"render_allowed_hosts": ["cdn.example", "api.cdn.example"], "comment": "more"})
    assert r2.status_code == 200
    assert stored_config(sid) == {**expected, "render_allowed_hosts": ["cdn.example", "api.cdn.example"]}


async def test_source_without_a_stored_config_gets_only_the_changed_keys(async_client: AsyncClient):
    sid = make_source(config=None)
    r = await put(async_client, sid, {"render_js": True, "comment": "enable"})
    assert r.status_code == 200 and stored_config(sid) == {"render_js": True}
    ev = (await async_client.get(events_url(sid), headers=REVIEWER)).json()[0]
    assert ev["previous_config"] is None and ev["new_config"] == {"render_js": True}


async def test_approval_trust_and_metadata_are_untouched(async_client: AsyncClient):
    sid = make_source(config=dict(STORED), approved=True)
    before = sql("SELECT approval_status, reviewed_by, trust_class, crawl_policy, access_classification, title, source_url, "
                 "domain, scope_key, created_by FROM knowledge_sources WHERE id = :i", i=str(sid))
    assert (await put(async_client, sid, {"render_js": True, "comment": "go"})).status_code == 200
    after = sql("SELECT approval_status, reviewed_by, trust_class, crawl_policy, access_classification, title, source_url, "
                "domain, scope_key, created_by FROM knowledge_sources WHERE id = :i", i=str(sid))
    assert before == after


async def test_a_pending_source_can_be_configured_without_being_approved(async_client: AsyncClient):
    sid = make_source(config=dict(STORED), approved=False)
    assert (await put(async_client, sid, {"render_js": True, "comment": "prepare"})).status_code == 200
    assert sql("SELECT approval_status FROM knowledge_sources WHERE id = :i", i=str(sid))[0][0] == "PENDING"


async def test_rejected_sources_cannot_be_reconfigured(async_client: AsyncClient):
    sid = make_source(config=dict(STORED))
    set_approval(sid, "REJECTED")
    r = await put(async_client, sid, {"render_js": True, "comment": "x"})
    assert r.status_code == 409 and r.json()["details"]["code"] == "SOURCE_REJECTED" and event_count() == 0


async def test_approved_access_only_sources_cannot_be_configured(async_client: AsyncClient):
    sid = make_source(domain="www.linkedin.com", url="https://www.linkedin.com/company/testco/", policy="APPROVED_ACCESS_ONLY",
                      stype="SOCIAL_CONTENT", trust="APPROVED_SOCIAL", config=None, approved=True)
    r = await put(async_client, sid, {"render_js": True, "comment": "x"})
    assert r.status_code == 403 and r.json()["details"]["code"] == "APPROVED_ACCESS_ONLY" and event_count() == 0
    # a restricted domain is refused even if someone mislabelled the policy AUTO
    sid2 = make_source(domain="www.linkedin.com", url="https://www.linkedin.com/company/other/", policy="AUTO",
                       stype="SOCIAL_CONTENT", trust="APPROVED_SOCIAL", config=None, approved=True)
    assert (await put(async_client, sid2, {"render_js": True, "comment": "x"})).status_code == 403


async def test_creating_a_source_cannot_bypass_the_audited_path(async_client: AsyncClient):
    src = {"title": "Site", "source_type": "COMPANY_WEBSITE", "scope": "corporate",
           "source_url": "https://www.testco.example/", "access_classification": "PUBLIC"}
    bad = await async_client.post(f"{BASE}/sources", headers=EDITOR, json={**src, "crawl_config": {"render_js": True}})
    assert bad.status_code == 422
    bad2 = await async_client.post(f"{BASE}/sources", headers=EDITOR,
                                   json={**src, "crawl_config": {"render_allowed_hosts": ["cdn.example"]}})
    assert bad2.status_code == 422
    ok = await async_client.post(f"{BASE}/sources", headers=EDITOR, json={**src, "crawl_config": {"render_js": False}})
    assert ok.status_code == 201 and ok.json()["crawl_config"]["render_js"] is False


async def test_config_cannot_change_while_a_crawl_is_active(async_client: AsyncClient):
    sid = make_source(config=dict(STORED))
    job = make_job(sid)                                                        # QUEUED
    r = await put(async_client, sid, {"render_js": True, "comment": "x"})
    assert r.status_code == 409 and r.json()["details"]["code"] == "CRAWL_ACTIVE"
    assert r.json()["details"]["job_id"] == str(job)
    assert stored_config(sid) == STORED and event_count() == 0
    sql("UPDATE crawl_jobs SET status = 'RUNNING' WHERE id = :i", i=str(job))
    assert (await put(async_client, sid, {"render_js": True, "comment": "x"})).status_code == 409
    sql("UPDATE crawl_jobs SET status = 'COMPLETED' WHERE id = :i", i=str(job))
    assert (await put(async_client, sid, {"render_js": True, "comment": "now fine"})).status_code == 200


async def test_active_crawl_started_through_the_api_blocks_the_update(async_client: AsyncClient, crawl_queue):
    sid = make_source(config=dict(STORED))
    assert (await async_client.post(f"{BASE}/sources/{sid}/crawl", headers=EDITOR)).status_code == 202
    assert (await put(async_client, sid, {"render_js": True, "comment": "x"})).status_code == 409
    assert event_count() == 0


async def test_a_new_crawl_snapshots_the_updated_config(async_client: AsyncClient, crawl_queue):
    sid = make_source(config=dict(STORED))
    assert (await put(async_client, sid, {"render_js": True, "render_allowed_hosts": ["cdn.example"],
                                          "comment": "enable"})).status_code == 200
    r = await async_client.post(f"{BASE}/sources/{sid}/crawl", headers=EDITOR)
    assert r.status_code == 202
    opts = r.json()["options"]
    assert opts["render_js"] is True and opts["render_allowed_hosts"] == ["cdn.example"]
    assert opts["max_pages"] == 40 and opts["excluded_paths"] == ["/private"]  # unrelated settings carried over


async def test_governance_of_documents_is_untouched(async_client: AsyncClient):
    from tests.governance_helpers import make_doc

    sid = make_source(config=dict(STORED))
    doc = make_doc(scope="corporate", source_id=sid, approval="PENDING", permission="UNDETERMINED",
                   provenance="PUBLIC_CRAWLED", stype="COMPANY_WEBSITE")
    query = ("SELECT approval_status, usage_permission, provenance_class, usage_permission_set_by, reviewed_by, status "
             "FROM documents WHERE id = :i")
    before = sql(query, i=str(doc))
    assert before[0][:3] == ("PENDING", "UNDETERMINED", "PUBLIC_CRAWLED")
    assert (await put(async_client, sid, {"render_js": True, "comment": "go"})).status_code == 200
    assert sql(query, i=str(doc)) == before


# ====================================================================== audit trail content
async def test_each_change_appends_a_complete_event(async_client: AsyncClient):
    sid = make_source(config=dict(STORED))
    r1 = await put(async_client, sid, {"render_js": True, "render_allowed_hosts": ["cdn.example"],
                                       "comment": "  Enable rendering for the SPA.  "})
    assert r1.status_code == 200
    r2 = await put(async_client, sid, {"render_allowed_hosts": ["cdn.example", "api.example"], "comment": "Allow the API."},
                   {"X-Dev-User-Id": "rita", "X-Dev-Roles": "knowledge_reviewer"})
    assert r2.status_code == 200
    events = (await async_client.get(events_url(sid), headers=EDITOR)).json()
    assert [e["comment"] for e in events] == ["Allow the API.", "Enable rendering for the SPA."]   # newest first, trimmed
    assert [e["actor_id"] for e in events] == ["rita", "rhea"]
    assert events[0]["seq"] > events[1]["seq"]
    first, second = events[1], events[0]
    assert first["event_type"] == second["event_type"] == "CRAWL_CONFIG_UPDATED"
    assert first["previous_config"] == STORED
    assert first["new_config"] == {**STORED, "render_js": True, "render_allowed_hosts": ["cdn.example"]}
    assert second["previous_config"] == first["new_config"]                    # the trail chains
    assert second["new_config"]["render_allowed_hosts"] == ["cdn.example", "api.example"]
    assert all(e["created_at"] and e["source_id"] == str(sid) for e in events)


async def test_failed_requests_leave_no_audit_event(async_client: AsyncClient):
    sid = make_source(config=dict(STORED))
    await put(async_client, sid, {"render_js": True, "comment": ""})                      # 422
    await put(async_client, sid, {"render_js": True, "comment": "x"}, EDITOR)             # 403
    await put(async_client, sid, {"render_js": False, "comment": "x"})                    # 409 no change
    make_job(sid)
    await put(async_client, sid, {"render_js": True, "comment": "x"})                     # 409 active
    assert event_count() == 0


async def test_events_pagination(async_client: AsyncClient):
    sid = make_source(config=dict(STORED))
    for i in range(3):
        flag = i % 2 == 0
        assert (await put(async_client, sid, {"render_js": flag, "comment": f"c{i}"})).status_code == 200
    page = (await async_client.get(events_url(sid) + "?limit=2&offset=1", headers=REVIEWER)).json()
    assert [e["comment"] for e in page] == ["c1", "c0"]


# ====================================================================== database guarantees
def test_events_are_append_only_at_the_database_level():
    sid = make_source(config=dict(STORED))
    insert_event(sid, c="original")
    with pytest.raises(DBAPIError) as exc:
        sql("UPDATE knowledge_source_events SET comment = 'tampered'")
    assert "append-only" in str(exc.value)
    with pytest.raises(DBAPIError) as exc:
        sql("DELETE FROM knowledge_source_events")
    assert "append-only" in str(exc.value)
    assert sql("SELECT comment FROM knowledge_source_events")[0][0] == "original"


def test_a_source_with_audit_history_cannot_be_deleted():
    sid = make_source(config=dict(STORED))
    insert_event(sid)
    with pytest.raises(IntegrityError):
        sql("DELETE FROM knowledge_sources WHERE id = :i", i=str(sid))
    assert event_count(sid) == 1


@pytest.mark.parametrize("over", [
    {"c": ""}, {"c": "   "}, {"c": None}, {"t": "SOMETHING_ELSE"},
])
def test_event_check_constraints(over):
    sid = make_source(config=dict(STORED))
    with pytest.raises(IntegrityError):
        insert_event(sid, **over)
    assert event_count() == 0


def test_a_config_event_needs_a_new_config():
    sid = make_source(config=dict(STORED))
    with pytest.raises(IntegrityError):
        sql("INSERT INTO knowledge_source_events (id, source_id, event_type, actor_id, comment) "
            "VALUES (:i, :s, 'CRAWL_CONFIG_UPDATED', 'rhea', 'why')", i=str(uuid.uuid4()), s=str(sid))


def test_event_sequence_is_strictly_increasing():
    sid = make_source(config=dict(STORED))
    for _ in range(4):
        insert_event(sid)
    seqs = [r[0] for r in sql("SELECT seq FROM knowledge_source_events ORDER BY created_at, seq")]
    assert seqs == sorted(seqs) and len(set(seqs)) == 4


async def test_the_change_and_its_audit_event_commit_atomically(monkeypatch):
    """If the audit event cannot be written, the configuration change must not be persisted either."""
    sid = make_source(config=dict(STORED))

    real = crawl_service.KnowledgeSourceEvent

    def broken(**kw):
        kw["event_type"] = "NOT_A_VALID_TYPE"           # violates ck_knowledge_source_events_type at commit
        return real(**kw)

    monkeypatch.setattr(crawl_service, "KnowledgeSourceEvent", broken)
    from app.schemas.knowledge import CrawlConfigUpdate

    async with AsyncSessionLocal() as session:
        with pytest.raises(IntegrityError):
            await CrawlService(session).update_crawl_config(
                sid, REVIEWER_P, CrawlConfigUpdate(render_js=True, comment="will fail"))
    assert stored_config(sid) == STORED and event_count() == 0


# ====================================================================== migration 0009
def _alembic_cfg() -> Config:
    root = os.path.dirname(os.path.dirname(__file__))
    cfg = Config(os.path.join(root, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(root, "alembic"))
    return cfg


def test_migration_0009_objects():
    cons = {r[0]: r[1] for r in sql("SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                                    "WHERE conrelid = 'knowledge_source_events'::regclass")}
    assert {"ck_knowledge_source_events_type", "ck_knowledge_source_events_config_complete"} <= set(cons)
    fk = [d for d in cons.values() if d.startswith("FOREIGN KEY")]
    assert len(fk) == 1 and "REFERENCES knowledge_sources(id) ON DELETE RESTRICT" in fk[0]
    idx = {r[0] for r in sql("SELECT indexname FROM pg_indexes WHERE tablename = 'knowledge_source_events'")}
    assert {"ix_knowledge_source_events_source", "uq_knowledge_source_events_seq"} <= idx
    trig = sql("SELECT tgname, tgenabled, pg_get_triggerdef(oid) FROM pg_trigger "
               "WHERE tgrelid = 'knowledge_source_events'::regclass AND NOT tgisinternal")
    assert len(trig) == 1 and trig[0][0] == "trg_knowledge_source_events_append_only" and trig[0][1] == "O"
    assert "BEFORE DELETE OR UPDATE" in trig[0][2] and "FOR EACH ROW" in trig[0][2]
    assert sql("SELECT count(*) FROM pg_class WHERE relname = 'knowledge_source_events_seq_seq'")[0][0] == 1


def test_migration_0009_roundtrip_and_downgrade_guard():
    cfg, engine = _alembic_cfg(), new_owner_engine()
    sid = make_source(config=dict(STORED))
    insert_event(sid)
    try:
        with pytest.raises(Exception) as exc:
            command.downgrade(cfg, "0008_knowledge_governance")
        assert "Refusing to downgrade 0009" in str(exc.value)
        assert event_count() == 1                                              # the trail survived the refused downgrade
        with engine.begin() as c:
            c.execute(text("TRUNCATE knowledge_source_events"))                # deliberate, explicit removal
        command.downgrade(cfg, "0008_knowledge_governance")
        with engine.begin() as c:
            assert c.execute(text("SELECT to_regclass('knowledge_source_events')")).scalar() is None
            assert c.execute(text("SELECT count(*) FROM pg_proc WHERE proname = 'knowledge_source_events_append_only'")).scalar() == 0
            assert c.execute(text("SELECT count(*) FROM knowledge_sources")).scalar() == 1   # sources untouched
    finally:
        command.upgrade(cfg, "head")
        engine.dispose()
    assert event_count() == 0 and sql("SELECT count(*) FROM knowledge_sources")[0][0] == 1


# ====================================================================== source-row locking (real concurrency)
class Gate:
    """Pauses ONE named session right after it has been granted the source-row lock."""

    def __init__(self, who: str) -> None:
        self.who, self.entered, self.release = who, asyncio.Event(), asyncio.Event()
        self.calls = []


def install_gate(monkeypatch, who: str) -> Gate:
    gate, real = Gate(who), crawl_service.lock_source_row

    async def wrapped(session, source_id):
        src = await real(session, source_id)
        name = session.info.get("who")
        gate.calls.append(name)
        if name == gate.who and not gate.entered.is_set():
            gate.entered.set()
            await gate.release.wait()
        return src

    monkeypatch.setattr(crawl_service, "lock_source_row", wrapped)
    return gate


async def _run(who: str, coro_factory):
    async with AsyncSessionLocal() as session:
        session.info["who"] = who
        return await coro_factory(CrawlService(session))


def _update(**kw):
    from app.schemas.knowledge import CrawlConfigUpdate
    return lambda svc: svc.update_crawl_config(kw["sid"], REVIEWER_P, CrawlConfigUpdate(
        render_js=True, comment="enable rendering"))


async def _blocked(task, seconds: float = 0.6) -> bool:
    await asyncio.sleep(seconds)
    return not task.done()


async def test_a_crawl_cannot_start_midway_through_a_config_update(monkeypatch, crawl_queue):
    sid = make_source(config=dict(STORED))
    gate = install_gate(monkeypatch, "update")
    upd = asyncio.create_task(_run("update", _update(sid=sid)))
    await asyncio.wait_for(gate.entered.wait(), 10)                            # the update holds the row lock, mid-flight
    start = asyncio.create_task(_run("start", lambda svc: svc.start_crawl(sid, EDITOR_P)))
    assert await _blocked(start), "crawl start must wait for the config update"
    assert sql("SELECT count(*) FROM crawl_jobs")[0][0] == 0 and crawl_queue["crawls"] == []
    gate.release.set()
    updated, job = await asyncio.wait_for(asyncio.gather(upd, start), 15)
    assert updated.crawl_config["render_js"] is True
    assert job.options["render_js"] is True                                    # it started AFTER the change, with it
    assert event_count(sid) == 1 and sql("SELECT count(*) FROM crawl_jobs")[0][0] == 1


async def test_a_config_update_cannot_slip_in_midway_through_a_crawl_start(monkeypatch, crawl_queue):
    sid = make_source(config=dict(STORED))
    gate = install_gate(monkeypatch, "start")
    start = asyncio.create_task(_run("start", lambda svc: svc.start_crawl(sid, EDITOR_P)))
    await asyncio.wait_for(gate.entered.wait(), 10)                            # the start holds the row lock, mid-flight
    upd = asyncio.create_task(_run("update", _update(sid=sid)))
    assert await _blocked(upd), "config update must wait for the crawl start"
    assert event_count() == 0 and stored_config(sid) == STORED
    gate.release.set()
    job = await asyncio.wait_for(start, 15)
    with pytest.raises(ConflictError) as exc:                                  # ...and then sees the active crawl
        await asyncio.wait_for(upd, 15)
    assert exc.value.details["code"] == "CRAWL_ACTIVE" and exc.value.details["job_id"] == str(job.id)
    assert job.options["render_js"] is False                                   # the crawl kept the config it started with
    assert stored_config(sid) == STORED and event_count() == 0


async def test_crawl_retry_takes_the_same_lock(monkeypatch, crawl_queue):
    sid = make_source(config=dict(STORED))
    jid = make_job(sid)
    sql("UPDATE crawl_jobs SET status = 'FAILED', attempts = 1, finished_at = now() WHERE id = :i", i=str(jid))
    gate = install_gate(monkeypatch, "update")
    upd = asyncio.create_task(_run("update", _update(sid=sid)))
    await asyncio.wait_for(gate.entered.wait(), 10)
    retry = asyncio.create_task(_run("retry", lambda svc: svc.retry_crawl_job(jid, EDITOR_P)))
    assert await _blocked(retry), "crawl retry must wait for the config update"
    assert sql("SELECT status FROM crawl_jobs WHERE id = :i", i=str(jid))[0][0] == "FAILED"
    gate.release.set()
    updated, job = await asyncio.wait_for(asyncio.gather(upd, retry), 15)
    assert updated.crawl_config["render_js"] is True and job.status == "QUEUED"


async def test_concurrent_config_updates_are_serialised_and_both_audited(monkeypatch):
    from app.schemas.knowledge import CrawlConfigUpdate

    sid = make_source(config=dict(STORED))

    def change(hosts):
        return lambda svc: svc.update_crawl_config(sid, REVIEWER_P, CrawlConfigUpdate(
            render_js=True, render_allowed_hosts=hosts, comment="concurrent"))

    results = await asyncio.gather(_run("a", change(["a.cdn.example"])), _run("b", change(["b.cdn.example"])),
                                   return_exceptions=True)
    assert all(not isinstance(r, Exception) for r in results)
    rows = sql("SELECT previous_config, new_config FROM knowledge_source_events ORDER BY seq")
    assert len(rows) == 2
    assert rows[1][0] == rows[0][1]                                            # the second saw the first's committed result
    assert stored_config(sid) == rows[1][1]


def test_every_crawl_start_path_takes_the_shared_source_lock():
    """Regression guard: start, retry and the config update must all use the one locking helper."""
    for fn in (CrawlService.start_crawl, CrawlService.retry_crawl_job, CrawlService.update_crawl_config):
        assert "_locked_source(" in inspect.getsource(fn), fn.__name__
    assert "lock_source_row(self.session" in inspect.getsource(CrawlService._locked_source)
    assert "with_for_update()" in inspect.getsource(crawl_service.lock_source_row)
    assert "populate_existing" in inspect.getsource(crawl_service.lock_source_row)
