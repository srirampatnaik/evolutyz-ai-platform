"""Document supersession: newer approved versions replace older ones; history is kept; relationships preserved."""
import uuid
from datetime import date

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.brain.retrieval import EvidenceQuery, SupersededMode, retrieve_evidence
from app.database.session import SyncSessionLocal
from app.models.crawl import ClaimConflict
from app.models.knowledge import Document, DocumentChunk
from tests.crawl_helpers import FakeSite, LONG, html_page, make_engine, make_source, run_crawl
from tests.governance_helpers import doc_row, make_doc, make_entity, refresh_conflicts
from tests.knowledge_helpers import BASE, EDITOR, EDITOR2, REVIEWER

SUP = f"{BASE}/documents/{{}}/supersedes"


async def supersede(client, new, olds, reason="Final replaces the 2024 one-pager", headers=REVIEWER):
    return await client.post(SUP.format(new), json={"document_ids": [str(o) for o in olds], "reason": reason}, headers=headers)


# ====================================================================== the happy path and what is preserved
async def test_newer_approved_version_supersedes_older_and_history_is_preserved(async_client: AsyncClient):
    old = make_doc(texts=["Old content chunk one.", "Old content chunk two."], doc_date=date(2024, 7, 1), version="one-pager", approval="APPROVED")
    new = make_doc(texts=["New content."], doc_date=date(2026, 2, 1), version="Final", approval="APPROVED")
    r = await supersede(async_client, new, [old])
    assert r.status_code == 200, r.text
    new_doc, old_doc = r.json()
    assert new_doc["id"] == str(new) and new_doc["superseded_at"] is None and new_doc["superseded_by_id"] is None
    assert old_doc["id"] == str(old) and old_doc["superseded_at"] and old_doc["superseded_by_id"] == str(new)    # relationship preserved
    assert old_doc["supersession_reason"] == "Final replaces the 2024 one-pager"
    # the historical document is still fully available: record, content, chunks, files
    assert (await async_client.get(f"{BASE}/documents/{old}", headers=EDITOR)).status_code == 200
    chunks = (await async_client.get(f"{BASE}/documents/{old}/chunks", headers=EDITOR)).json()
    assert [c["content"] for c in chunks] == ["Old content chunk one.", "Old content chunk two."]
    with SyncSessionLocal() as s:
        assert s.get(Document, old).status == "PROCESSED" and len(s.execute(select(DocumentChunk).where(DocumentChunk.document_id == old)).scalars().all()) == 2


async def test_one_new_document_can_replace_several_old_ones(async_client: AsyncClient):
    olds = [make_doc(doc_date=date(2024, 7, 1)), make_doc(doc_date=date(2024, 8, 1))]
    new = make_doc(doc_date=date(2026, 2, 1))
    r = await supersede(async_client, new, olds)
    assert r.status_code == 200 and {d["superseded_by_id"] for d in r.json()[1:]} == {str(new)}


async def test_supersession_is_listed_by_the_documents_filter_and_unchanged_for_others(async_client: AsyncClient):
    old, new, other = make_doc(), make_doc(), make_doc()
    await supersede(async_client, new, [old])
    async def ids(flag):
        return {d["id"] for d in (await async_client.get(f"{BASE}/documents", params={"superseded": flag}, headers=EDITOR)).json()}
    assert await ids("true") == {str(old)} and await ids("false") == {str(new), str(other)}


# ====================================================================== rules
async def test_only_reviewers_may_supersede(async_client: AsyncClient):
    old, new = make_doc(), make_doc()
    assert (await supersede(async_client, new, [old], headers=EDITOR2)).status_code == 403
    assert (await async_client.post(SUP.format(new), json={"document_ids": [str(old)]})).status_code == 401
    assert doc_row(old).superseded_at is None


@pytest.mark.parametrize("kw,code", [
    ({"approval": "PENDING"}, "NEW_VERSION_NOT_APPROVED"), ({"approval": "REJECTED"}, "NEW_VERSION_NOT_APPROVED"),
    ({"status": "PENDING"}, "NEW_VERSION_NOT_PROCESSED"), ({"status": "FAILED"}, "NEW_VERSION_NOT_PROCESSED"),
])
async def test_the_replacement_must_be_approved_and_processed(async_client: AsyncClient, kw, code):
    old, new = make_doc(), make_doc(**kw)
    r = await supersede(async_client, new, [old])
    assert r.status_code == 409 and r.json()["details"]["code"] == code and doc_row(old).superseded_at is None


async def test_a_superseded_document_cannot_be_the_replacement(async_client: AsyncClient):
    a, b, c = make_doc(), make_doc(), make_doc()
    await supersede(async_client, b, [a])
    r = await supersede(async_client, a, [c])                      # a is itself superseded
    assert r.status_code == 409 and r.json()["details"]["code"] == "NEW_VERSION_SUPERSEDED"


async def test_cannot_supersede_itself_or_twice(async_client: AsyncClient):
    a, b, c = make_doc(), make_doc(), make_doc()
    assert (await supersede(async_client, a, [a])).status_code == 422
    assert (await supersede(async_client, b, [a])).status_code == 200
    again = await supersede(async_client, c, [a])
    assert again.status_code == 409 and again.json()["details"]["code"] == "ALREADY_SUPERSEDED" and again.json()["details"]["superseded_by_id"] == str(b)


async def test_documents_in_other_brand_scopes_cannot_be_superseded(async_client: AsyncClient):
    new, foreign = make_doc(scope="corporate"), make_doc(scope="product:widget")
    r = await supersede(async_client, new, [foreign])
    assert r.status_code == 422 and doc_row(foreign).superseded_at is None


async def test_the_replacement_must_not_be_older(async_client: AsyncClient):
    old, new = make_doc(doc_date=date(2026, 2, 1)), make_doc(doc_date=date(2024, 7, 1))
    r = await supersede(async_client, new, [old])
    assert r.status_code == 422 and r.json()["details"]["code"] == "NOT_NEWER"
    undated_old, dated_new = make_doc(), make_doc(doc_date=date(2026, 1, 1))
    assert (await supersede(async_client, dated_new, [undated_old])).status_code == 200            # missing dates do not block
    same_day_old, same_day_new = make_doc(doc_date=date(2026, 1, 1)), make_doc(doc_date=date(2026, 1, 1))
    assert (await supersede(async_client, same_day_new, [same_day_old])).status_code == 200


async def test_unknown_and_hidden_documents(async_client: AsyncClient):
    new = make_doc()
    assert (await supersede(async_client, new, [uuid.uuid4()])).status_code == 404
    assert (await supersede(async_client, uuid.uuid4(), [new])).status_code == 404
    hidden = make_doc(access="RESTRICTED", created_by="someone-else")
    assert (await supersede(async_client, new, [hidden], headers=REVIEWER)).status_code == 200      # reviewers see RESTRICTED
    hidden2 = make_doc(access="RESTRICTED", created_by="someone-else")
    plain_editor_reviewer = {"X-Dev-User-Id": "nobody", "X-Dev-Roles": "knowledge_editor"}
    assert (await supersede(async_client, make_doc(), [hidden2], headers=plain_editor_reviewer)).status_code == 403


async def test_failed_supersession_changes_nothing(async_client: AsyncClient):
    a, b, new = make_doc(), make_doc(superseded_by=make_doc()), make_doc()
    r = await supersede(async_client, new, [a, b])                  # b is already superseded -> whole request refused
    assert r.status_code == 409 and doc_row(a).superseded_at is None and doc_row(a).superseded_by_id is None


# ====================================================================== retrieval: default vs historical
async def test_default_retrieval_excludes_superseded_and_historical_retrieval_is_explicit(db_session):
    old = make_doc(texts=["historical"], permission="EXTERNAL_MARKETING_OK", doc_date=date(2024, 1, 1))
    new = make_doc(texts=["current"], permission="EXTERNAL_MARKETING_OK", doc_date=date(2026, 1, 1))
    from sqlalchemy import update
    from datetime import datetime, timezone

    with SyncSessionLocal() as s:
        s.execute(update(Document).where(Document.id == old).values(superseded_at=datetime.now(timezone.utc), superseded_by_id=new)); s.commit()

    async def got(**kw):
        return [c.content for c in await retrieve_evidence(db_session, EvidenceQuery(scope="corporate", **kw), None)]

    from app.brain.retrieval import Audience

    assert await got(audience=Audience.INTERNAL) == ["current"]                                                 # default: current only
    assert await got(audience=Audience.INTERNAL, superseded=SupersededMode.ONLY) == ["historical"]              # evaluation queries
    assert sorted(await got(audience=Audience.INTERNAL, superseded=SupersededMode.INCLUDE)) == ["current", "historical"]
    assert await got() == ["current"]                                                                           # external: never historical
    hist = (await retrieve_evidence(db_session, EvidenceQuery(scope="corporate", audience=Audience.INTERNAL, superseded=SupersededMode.ONLY)))[0]
    assert hist.document["superseded"] is True and hist.document["superseded_by_id"] == str(new)                # relationship in the citation data


# ====================================================================== un-supersede
async def test_unsupersede_restores_the_document(async_client: AsyncClient):
    old, new = make_doc(), make_doc()
    await supersede(async_client, new, [old])
    r = await async_client.post(f"{BASE}/documents/{old}/unsupersede", json={"reason": "wrong pairing"}, headers=REVIEWER)
    assert r.status_code == 200 and r.json()["superseded_at"] is None and r.json()["superseded_by_id"] is None and r.json()["supersession_reason"] is None
    assert (await async_client.post(f"{BASE}/documents/{old}/unsupersede", json={}, headers=REVIEWER)).status_code == 409   # not superseded now
    assert (await async_client.post(f"{BASE}/documents/{new}/unsupersede", json={}, headers=EDITOR2)).status_code == 403


# ====================================================================== conflicts interplay (the CB-48 style case)
async def test_superseding_clears_the_conflict_between_an_old_and_a_new_version(async_client: AsyncClient):
    make_entity("Acme Foods")
    old = make_doc(texts=["Acme Foods operates in 83 countries."], doc_date=date(2024, 7, 1), claims=True)
    new = make_doc(texts=["Acme Foods operates in 43 countries."], doc_date=date(2026, 2, 1), claims=True)
    assert refresh_conflicts() == 1                                                         # two current documents disagree
    await supersede(async_client, new, [old])
    with SyncSessionLocal() as s:
        c = s.execute(select(ClaimConflict)).scalar_one()
        assert c.status == "CLEARED" and c.cleared_at                                        # the historical claim left the conflict set
    await async_client.post(f"{BASE}/documents/{old}/unsupersede", json={}, headers=REVIEWER)
    with SyncSessionLocal() as s:
        assert s.execute(select(ClaimConflict)).scalar_one().status == "OPEN"               # restoring it makes them disagree again


# ====================================================================== crawler-managed supersession
def test_crawled_page_versions_record_what_replaced_them(knowledge_storage_dir):
    version = {"v": 1}
    site = FakeSite().add("/robots.txt", "", ctype="text/plain")
    site.add("/", lambda r: httpx.Response(200, text=html_page("TestCo Home", f"<p>{LONG * 3} edition {version['v']}</p>", nav=False),
                                           headers={"content-type": "text/html"}))
    sid = make_source()
    eng = make_engine(site, knowledge_storage_dir, inline=True)
    run_crawl(eng, sid, max_depth=0)
    version["v"] = 2
    run_crawl(eng, sid, max_depth=0)
    with SyncSessionLocal() as s:
        docs = s.execute(select(Document).order_by(Document.created_at)).scalars().all()
        old, new = docs
        assert old.superseded_at is not None and old.superseded_by_id == new.id                  # relationship preserved
        assert "newer version of the same web page" in old.supersession_reason
        assert new.superseded_at is None and new.superseded_by_id is None
        assert s.execute(select(DocumentChunk).where(DocumentChunk.document_id == old.id)).scalars().all()   # history kept


async def test_crawler_managed_versions_cannot_be_manually_superseded_or_restored(async_client: AsyncClient, knowledge_storage_dir):
    version = {"v": 1}
    site = FakeSite().add("/robots.txt", "", ctype="text/plain")
    site.add("/", lambda r: httpx.Response(200, text=html_page("TestCo Home", f"<p>{LONG * 3} edition {version['v']}</p>", nav=False),
                                           headers={"content-type": "text/html"}))
    sid = make_source()
    eng = make_engine(site, knowledge_storage_dir, inline=True)
    run_crawl(eng, sid, max_depth=0)
    version["v"] = 2
    run_crawl(eng, sid, max_depth=0)
    with SyncSessionLocal() as s:
        old, new = s.execute(select(Document).order_by(Document.created_at)).scalars().all()
        old_id, new_id = old.id, new.id
        s.execute(Document.__table__.update().where(Document.id == new_id).values(approval_status="APPROVED")); s.commit()
    unsup = await async_client.post(f"{BASE}/documents/{old_id}/unsupersede", json={}, headers=REVIEWER)
    assert unsup.status_code == 409 and unsup.json()["details"]["code"] == "MANAGED_BY_CRAWLER"
    other = make_doc()
    r = await supersede(async_client, other, [new_id])                                       # cannot replace a crawler-managed page
    assert r.status_code == 409 and r.json()["details"]["code"] == "MANAGED_BY_CRAWLER"


def test_database_guards_the_supersession_relationship():
    from sqlalchemy.exc import DBAPIError, IntegrityError

    a, b = make_doc(scope="corporate"), make_doc(scope="product:widget")
    with SyncSessionLocal() as s:
        with pytest.raises(IntegrityError):                       # cannot point at a document in another brand scope
            s.execute(Document.__table__.update().where(Document.id == a).values(superseded_at=date.today(), superseded_by_id=b)); s.commit()
        s.rollback()
        with pytest.raises(IntegrityError):                       # cannot supersede itself
            s.execute(Document.__table__.update().where(Document.id == a).values(superseded_at=date.today(), superseded_by_id=a)); s.commit()
        s.rollback()
        with pytest.raises(IntegrityError):                       # a replacement link without a superseded timestamp is inconsistent
            s.execute(Document.__table__.update().where(Document.id == a).values(superseded_by_id=make_doc())); s.commit()
