"""Audit trail: EDIT events, deterministic ordering, separation of duties."""
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.brain.constitution.service import ConstitutionService
from app.models.brand_constitution import BrandConstitution, BrandConstitutionEvent
from app.schemas.brand import ConstitutionUpdate

BASE = "/api/v1/brand"
EDITOR = {"X-Dev-User-Id": "alice", "X-Dev-Roles": "brand_editor"}
EDITOR2 = {"X-Dev-User-Id": "alan", "X-Dev-Roles": "brand_editor"}
REVIEWER = {"X-Dev-User-Id": "rita", "X-Dev-Roles": "brand_reviewer"}
REVIEWER2 = {"X-Dev-User-Id": "ravi", "X-Dev-Roles": "brand_reviewer"}
SOURCES = [{"ref_id": "src-1", "title": "Placeholder source document"}]


async def create(client, scope="corporate", headers=EDITOR, name="Test Brand", **kw):
    r = await client.post(
        f"{BASE}/constitutions",
        json={"scope": scope, "rules": {"company_identity": {"brand_name": name}}, "source_references": SOURCES, **kw},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()


async def detail(client, cid):
    return (await client.get(f"{BASE}/constitutions/{cid}", headers=EDITOR)).json()


def actions(c):
    return [e["action"] for e in c["events"]]


# ------------------------------------------------------------------ EDIT events
async def test_each_successful_edit_creates_an_event(async_client: AsyncClient):
    c = await create(async_client)
    r1 = await async_client.put(f"{BASE}/constitutions/{c['id']}", json={"title": "Secret Title"}, headers=EDITOR)
    r2 = await async_client.put(
        f"{BASE}/constitutions/{c['id']}",
        json={"rules": {"company_identity": {"brand_name": "Different Brand"}}},
        headers=EDITOR2,
    )
    assert r1.status_code == r2.status_code == 200
    events = (await detail(async_client, c["id"]))["events"]
    assert [e["action"] for e in events] == ["CREATED", "EDIT", "EDIT"]
    e1, e2 = events[1], events[2]
    assert e1["actor_id"] == "alice" and e2["actor_id"] == "alan"
    assert e1["from_status"] == e1["to_status"] == "DRAFT"
    assert e1["created_at"]
    assert e1["comment"] == "Changed: title"
    assert e2["comment"] == "Changed: rules.company_identity"
    # change info is field names only; brand content is never duplicated into the audit trail
    for e in (e1, e2):
        assert "Secret Title" not in e["comment"] and "Different Brand" not in e["comment"]


async def test_edit_event_lists_all_changed_fields(async_client: AsyncClient):
    c = await create(async_client)
    r = await async_client.put(
        f"{BASE}/constitutions/{c['id']}",
        json={
            "change_summary": "tweak",
            "rules": {"company_identity": {"brand_name": "Test Brand"}, "banned_phrases": [{"phrase": "x"}]},
            "source_references": SOURCES + [{"ref_id": "src-2", "title": "Another"}],
        },
        headers=EDITOR,
    )
    assert r.status_code == 200
    edit = (await detail(async_client, c["id"]))["events"][-1]
    assert edit["comment"] == "Changed: change_summary, rules.banned_phrases, source_references"


async def test_noop_edit_creates_no_event(async_client: AsyncClient):
    c = await create(async_client, title="T")
    r = await async_client.put(
        f"{BASE}/constitutions/{c['id']}",
        json={"title": "T", "rules": c["rules"], "source_references": c["source_references"]},
        headers=EDITOR,
    )
    assert r.status_code == 200
    assert actions(await detail(async_client, c["id"])) == ["CREATED"]


async def test_failed_updates_create_no_audit_records(async_client: AsyncClient):
    c = await create(async_client)
    base_url = f"{BASE}/constitutions/{c['id']}"
    bad_bodies = [
        {"rules": {"product_positioning": [{"product_name": "P"}]}},                 # scope isolation -> 422
        {"source_references": SOURCES + SOURCES},                                    # duplicate ref ids -> 422
        {"rules": {"unknown_section": 1}},                                           # schema -> 422
    ]
    for body in bad_bodies:
        assert (await async_client.put(base_url, json={"title": "should-not-stick", **body}, headers=EDITOR)).status_code == 422
    # wrong role -> 403
    assert (await async_client.put(base_url, json={"title": "x"}, headers=REVIEWER)).status_code == 403
    # unknown id -> 404
    missing = f"{BASE}/constitutions/00000000-0000-0000-0000-000000000000"
    assert (await async_client.put(missing, json={"title": "x"}, headers=EDITOR)).status_code == 404

    after = await detail(async_client, c["id"])
    assert actions(after) == ["CREATED"] and after["title"] == c["title"]

    # state conflicts: in review and approved -> 409, still no EDIT events
    await async_client.post(f"{base_url}/submit", headers=EDITOR)
    assert (await async_client.put(base_url, json={"title": "x"}, headers=EDITOR)).status_code == 409
    await async_client.post(f"{base_url}/approve", headers=REVIEWER)
    assert (await async_client.put(base_url, json={"title": "x"}, headers=EDITOR)).status_code == 409
    assert "EDIT" not in actions(await detail(async_client, c["id"]))


async def test_update_and_event_are_atomic(async_client: AsyncClient, db_session, monkeypatch):
    c = await create(async_client)
    svc = ConstitutionService(db_session)

    async def boom():
        raise RuntimeError("commit failed")

    monkeypatch.setattr(db_session, "commit", boom)
    with pytest.raises(RuntimeError):
        await svc.update_draft(uuid.UUID(c["id"]), ConstitutionUpdate(title="Half-applied"), "alice")
    await db_session.rollback()

    after = await detail(async_client, c["id"])
    assert after["title"] == c["title"] and actions(after) == ["CREATED"]  # neither update nor event persisted


# ------------------------------------------------------------------ deterministic ordering
async def test_full_lifecycle_event_order(async_client: AsyncClient):
    c = await create(async_client)
    url = f"{BASE}/constitutions/{c['id']}"
    await async_client.put(url, json={"title": "a"}, headers=EDITOR)
    await async_client.put(url, json={"title": "b"}, headers=EDITOR)
    await async_client.post(f"{url}/submit", headers=EDITOR)
    await async_client.post(f"{url}/approve", headers=REVIEWER)
    d = await detail(async_client, c["id"])
    assert actions(d) == ["CREATED", "EDIT", "EDIT", "SUBMITTED", "APPROVED"]
    seqs = [e["seq"] for e in d["events"]]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)


async def test_superseded_event_orders_after_original_events(async_client: AsyncClient):
    v1 = await create(async_client)
    await async_client.post(f"{BASE}/constitutions/{v1['id']}/submit", headers=EDITOR)
    await async_client.post(f"{BASE}/constitutions/{v1['id']}/approve", headers=REVIEWER)
    v2 = await create(async_client, base_constitution_id=v1["id"])
    await async_client.post(f"{BASE}/constitutions/{v2['id']}/submit", headers=EDITOR)
    await async_client.post(f"{BASE}/constitutions/{v2['id']}/approve", headers=REVIEWER)
    assert actions(await detail(async_client, v1["id"])) == ["CREATED", "SUBMITTED", "APPROVED", "SUPERSEDED"]
    assert actions(await detail(async_client, v2["id"])) == ["CREATED", "SUBMITTED", "APPROVED"]


async def test_events_in_one_transaction_order_by_seq_not_timestamp(async_client: AsyncClient, db_session):
    c = await create(async_client)
    names = ["E1", "E2", "E3", "E4", "E5", "E6"]
    for n in names:  # one transaction -> identical now() timestamps
        db_session.add(BrandConstitutionEvent(constitution_id=uuid.UUID(c["id"]), action=n, actor_id="t"))
    await db_session.commit()

    rows = (
        await db_session.execute(
            select(BrandConstitutionEvent)
            .where(BrandConstitutionEvent.action.in_(names))
            .order_by(BrandConstitutionEvent.seq)
        )
    ).scalars().all()
    assert [r.action for r in rows] == names                      # insertion order preserved
    assert len({r.created_at for r in rows}) == 1                 # ...even though timestamps all tie
    seqs = [r.seq for r in rows]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)   # strictly increasing


# ------------------------------------------------------------------ separation of duties
async def test_author_cannot_approve_own(async_client: AsyncClient):
    both = {"X-Dev-User-Id": "alice", "X-Dev-Roles": "brand_editor,brand_reviewer"}
    c = await create(async_client, headers=both)
    url = f"{BASE}/constitutions/{c['id']}"
    await async_client.post(f"{url}/submit", headers=both)
    r = await async_client.post(f"{url}/approve", headers=both)
    assert r.status_code == 403
    assert r.json()["code"] == "SEPARATION_OF_DUTIES" and r.json()["details"]["action"] == "approve"
    d = await detail(async_client, c["id"])
    assert d["status"] == "IN_REVIEW" and d["is_active"] is False


async def test_author_cannot_reject_own(async_client: AsyncClient):
    both = {"X-Dev-User-Id": "alice", "X-Dev-Roles": "brand_editor,brand_reviewer"}
    c = await create(async_client, headers=both)
    url = f"{BASE}/constitutions/{c['id']}"
    await async_client.post(f"{url}/submit", headers=both)
    r = await async_client.post(f"{url}/reject", json={"comment": "nope"}, headers=both)
    assert r.status_code == 403
    assert r.json()["code"] == "SEPARATION_OF_DUTIES" and r.json()["details"]["action"] == "reject"
    assert (await detail(async_client, c["id"]))["status"] == "IN_REVIEW"


async def test_independent_reviewers_can_still_approve_and_reject(async_client: AsyncClient):
    a = await create(async_client)
    b = await create(async_client)
    for c in (a, b):
        await async_client.post(f"{BASE}/constitutions/{c['id']}/submit", headers=EDITOR)
    assert (await async_client.post(f"{BASE}/constitutions/{a['id']}/approve", headers=REVIEWER)).status_code == 200
    assert (
        await async_client.post(f"{BASE}/constitutions/{b['id']}/reject", json={"comment": "no"}, headers=REVIEWER2)
    ).status_code == 200


async def test_editor_and_reviewer_permissions_unchanged(async_client: AsyncClient):
    c = await create(async_client)
    url = f"{BASE}/constitutions/{c['id']}"
    assert (await async_client.post(f"{url}/submit", headers=EDITOR2)).status_code == 200  # any editor may submit
    assert (await async_client.post(f"{url}/approve", headers=EDITOR)).status_code == 403   # editors cannot review
    assert (await async_client.post(f"{BASE}/constitutions", json={"scope": "corporate"}, headers=REVIEWER)).status_code == 403
