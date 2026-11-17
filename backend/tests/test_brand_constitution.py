"""Brand Constitution: lifecycle, versioning, immutability, scope isolation, auth.

Uses placeholder test data only (no real Evolutyz brand content).
"""
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.brain.constitution import brand
from app.core.exceptions import NoApprovedConstitutionError

BASE = "/api/v1/brand"
EDITOR = {"X-Dev-User-Id": "alice", "X-Dev-Roles": "brand_editor"}
EDITOR2 = {"X-Dev-User-Id": "alan", "X-Dev-Roles": "brand_editor"}
REVIEWER = {"X-Dev-User-Id": "rita", "X-Dev-Roles": "brand_reviewer"}

SOURCES = [{"ref_id": "src-1", "title": "Placeholder source document"}]


def rules(name="Test Brand", **extra):
    body = {"company_identity": {"brand_name": name}}
    body.update(extra)
    return body


async def create(client, scope="corporate", name="Test Brand", headers=EDITOR, **kw):
    payload = {"scope": scope, "rules": kw.pop("rules", rules(name)), "source_references": SOURCES, **kw}
    r = await client.post(f"{BASE}/constitutions", json=payload, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


async def approve_flow(client, scope="corporate", name="Test Brand"):
    c = await create(client, scope, name)
    assert (await client.post(f"{BASE}/constitutions/{c['id']}/submit", headers=EDITOR)).status_code == 200
    r = await client.post(f"{BASE}/constitutions/{c['id']}/approve", json={"comment": "ok"}, headers=REVIEWER)
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ creation / update
async def test_create_draft(async_client: AsyncClient):
    c = await create(async_client, title="First draft")
    assert c["status"] == "DRAFT"
    assert c["version_number"] == 1
    assert c["scope"] == "corporate" and c["scope_type"] == "corporate"
    assert c["is_active"] is False
    assert c["author_id"] == "alice"
    assert c["events"][0]["action"] == "CREATED"
    got = await async_client.get(f"{BASE}/constitutions/{c['id']}", headers=EDITOR)
    assert got.status_code == 200 and got.json()["id"] == c["id"]


async def test_create_rejects_invalid_scope_and_unknown_fields(async_client: AsyncClient):
    r = await async_client.post(f"{BASE}/constitutions", json={"scope": "everything"}, headers=EDITOR)
    assert r.status_code == 422 and r.json()["code"] == "VALIDATION_FAILED"
    r = await async_client.post(
        f"{BASE}/constitutions", json={"scope": "corporate", "rules": {"not_a_section": 1}}, headers=EDITOR
    )
    assert r.status_code == 422


async def test_update_draft(async_client: AsyncClient):
    c = await create(async_client)
    r = await async_client.put(
        f"{BASE}/constitutions/{c['id']}",
        json={"title": "Renamed", "rules": rules("Renamed Brand")},
        headers=EDITOR,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["title"] == "Renamed"
    assert body["rules"]["company_identity"]["brand_name"] == "Renamed Brand"
    assert body["source_references"][0]["ref_id"] == "src-1"  # untouched field preserved


# ------------------------------------------------------------------ submission / workflow
async def test_submit_requires_completeness(async_client: AsyncClient):
    r = await async_client.post(f"{BASE}/constitutions", json={"scope": "corporate"}, headers=EDITOR)
    cid = r.json()["id"]
    r = await async_client.post(f"{BASE}/constitutions/{cid}/submit", headers=EDITOR)
    assert r.status_code == 422
    problems = r.json()["details"]["problems"]
    assert any("brand_name" in p for p in problems) and any("source reference" in p for p in problems)


async def test_submit_validates_claim_evidence(async_client: AsyncClient):
    c = await create(
        async_client,
        rules=rules(approved_claims=[{"claim": "placeholder claim"}], preferred_terminology=[{"term": "x"}],
                    banned_phrases=[{"phrase": "X"}]),
    )
    r = await async_client.post(f"{BASE}/constitutions/{c['id']}/submit", headers=EDITOR)
    assert r.status_code == 422
    text_ = " ".join(r.json()["details"]["problems"])
    assert "approved_claims[0]" in text_ and "both a preferred term and a banned phrase" in text_


async def test_submit_and_approve_workflow(async_client: AsyncClient):
    c = await create(async_client)
    r = await async_client.post(f"{BASE}/constitutions/{c['id']}/submit", headers=EDITOR)
    assert r.status_code == 200 and r.json()["status"] == "IN_REVIEW" and r.json()["submitted_at"]

    r = await async_client.post(f"{BASE}/constitutions/{c['id']}/approve", json={"comment": "Looks good"}, headers=REVIEWER)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "APPROVED" and body["is_active"] is True
    assert body["reviewer_id"] == "rita" and body["review_comment"] == "Looks good"
    assert body["approved_at"] and body["effective_at"]
    assert [e["action"] for e in body["events"]] == ["CREATED", "SUBMITTED", "APPROVED"]


async def test_reject_workflow_requires_comment(async_client: AsyncClient):
    c = await create(async_client)
    await async_client.post(f"{BASE}/constitutions/{c['id']}/submit", headers=EDITOR)

    r = await async_client.post(f"{BASE}/constitutions/{c['id']}/reject", json={}, headers=REVIEWER)
    assert r.status_code == 422

    r = await async_client.post(f"{BASE}/constitutions/{c['id']}/reject", json={"comment": "Needs sources"}, headers=REVIEWER)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "REJECTED" and body["review_comment"] == "Needs sources" and body["is_active"] is False

    # a rejected version never becomes active content
    r = await async_client.get(f"{BASE}/rules/corporate", headers=EDITOR)
    assert r.status_code == 404


async def test_invalid_transitions_conflict(async_client: AsyncClient):
    c = await create(async_client)
    # cannot approve a draft that was never submitted
    r = await async_client.post(f"{BASE}/constitutions/{c['id']}/approve", headers=REVIEWER)
    assert r.status_code == 409
    await async_client.post(f"{BASE}/constitutions/{c['id']}/submit", headers=EDITOR)
    # cannot edit while in review, nor submit twice
    assert (await async_client.put(f"{BASE}/constitutions/{c['id']}", json={"title": "x"}, headers=EDITOR)).status_code == 409
    assert (await async_client.post(f"{BASE}/constitutions/{c['id']}/submit", headers=EDITOR)).status_code == 409


# ------------------------------------------------------------------ authorization
async def test_authentication_and_roles(async_client: AsyncClient):
    assert (await async_client.get(f"{BASE}/constitutions")).status_code == 401
    # reviewers cannot author; editors cannot approve
    r = await async_client.post(f"{BASE}/constitutions", json={"scope": "corporate"}, headers=REVIEWER)
    assert r.status_code == 403
    c = await create(async_client)
    await async_client.post(f"{BASE}/constitutions/{c['id']}/submit", headers=EDITOR)
    r = await async_client.post(f"{BASE}/constitutions/{c['id']}/approve", headers=EDITOR2)
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN"
    # unknown roles grant nothing
    r = await async_client.get(f"{BASE}/constitutions", headers={"X-Dev-User-Id": "x", "X-Dev-Roles": "admin"})
    assert r.status_code == 403


async def test_author_cannot_approve_own_constitution(async_client: AsyncClient):
    both = {"X-Dev-User-Id": "alice", "X-Dev-Roles": "brand_editor,brand_reviewer"}
    c = await create(async_client, headers=both)
    await async_client.post(f"{BASE}/constitutions/{c['id']}/submit", headers=both)
    r = await async_client.post(f"{BASE}/constitutions/{c['id']}/approve", headers=both)
    assert r.status_code == 403 and r.json()["code"] == "SEPARATION_OF_DUTIES"


# ------------------------------------------------------------------ versioning / active
async def test_new_version_supersedes_active(async_client: AsyncClient):
    v1 = await approve_flow(async_client, name="Brand v1")
    assert v1["version_number"] == 1

    # changing an approved constitution = new version based on it
    v2 = await create(async_client, base_constitution_id=v1["id"], rules=rules("Brand v2"))
    assert v2["version_number"] == 2 and v2["status"] == "DRAFT" and v2["based_on_id"] == v1["id"]
    # v1 still the active rules while v2 is a draft
    r = await async_client.get(f"{BASE}/rules/corporate", headers=EDITOR)
    assert r.json()["version"] == 1

    await async_client.post(f"{BASE}/constitutions/{v2['id']}/submit", headers=EDITOR)
    await async_client.post(f"{BASE}/constitutions/{v2['id']}/approve", headers=REVIEWER)

    r = await async_client.get(f"{BASE}/rules/corporate", headers=EDITOR)
    body = r.json()
    assert body["version"] == 2 and body["rules"]["company_identity"]["brand_name"] == "Brand v2"

    versions = (await async_client.get(f"{BASE}/constitutions/{v1['id']}/versions", headers=EDITOR)).json()
    assert [(v["version_number"], v["status"], v["is_active"]) for v in versions] == [
        (2, "APPROVED", True), (1, "ARCHIVED", False),
    ]


async def test_base_constitution_must_share_scope(async_client: AsyncClient):
    v1 = await approve_flow(async_client)
    r = await async_client.post(
        f"{BASE}/constitutions", json={"scope": "product:widget", "base_constitution_id": v1["id"]}, headers=EDITOR
    )
    assert r.status_code == 422


async def test_get_active_rules_shape(async_client: AsyncClient):
    approved = await approve_flow(async_client)
    r = await async_client.get(f"{BASE}/rules/corporate", headers=EDITOR)
    assert r.status_code == 200
    body = r.json()
    assert body["scope"] == "corporate"
    assert body["constitution_id"] == approved["id"]
    assert body["version"] == 1 and body["approval_status"] == "APPROVED"
    assert body["effective_date"] and body["source_references"][0]["ref_id"] == "src-1"
    assert "company_identity" in body["rules"]


# ------------------------------------------------------------------ immutability
async def test_approved_version_immutable_via_api(async_client: AsyncClient):
    v1 = await approve_flow(async_client)
    r = await async_client.put(f"{BASE}/constitutions/{v1['id']}", json={"title": "tamper"}, headers=EDITOR)
    assert r.status_code == 409 and "immutable" in r.json()["error"]
    # nor can it be resubmitted / re-approved / rejected
    for action in ("submit", "approve", "reject"):
        hdr = EDITOR if action == "submit" else REVIEWER
        r = await async_client.post(f"{BASE}/constitutions/{v1['id']}/{action}", json={"comment": "x"}, headers=hdr)
        assert r.status_code == 409, action
    after = (await async_client.get(f"{BASE}/constitutions/{v1['id']}", headers=EDITOR)).json()
    assert after["title"] == v1["title"] and after["rules"] == v1["rules"]


async def test_approved_version_immutable_at_database_level(async_client: AsyncClient, db_session):
    v1 = await approve_flow(async_client)
    with pytest.raises(DBAPIError) as exc:
        await db_session.execute(
            text("UPDATE brand_constitutions SET rules = '{}'::jsonb WHERE id = :id"), {"id": v1["id"]}
        )
    assert "immutable" in str(exc.value)
    await db_session.rollback()
    with pytest.raises(DBAPIError):
        await db_session.execute(text("DELETE FROM brand_constitutions WHERE id = :id"), {"id": v1["id"]})
    await db_session.rollback()


async def test_archived_version_stays_immutable(async_client: AsyncClient, db_session):
    v1 = await approve_flow(async_client)
    v2 = await create(async_client, base_constitution_id=v1["id"])
    await async_client.post(f"{BASE}/constitutions/{v2['id']}/submit", headers=EDITOR)
    await async_client.post(f"{BASE}/constitutions/{v2['id']}/approve", headers=REVIEWER)
    r = await async_client.put(f"{BASE}/constitutions/{v1['id']}", json={"title": "tamper"}, headers=EDITOR)
    assert r.status_code == 409
    with pytest.raises(DBAPIError):
        await db_session.execute(
            text("UPDATE brand_constitutions SET status = 'DRAFT' WHERE id = :id"), {"id": v1["id"]}
        )
    await db_session.rollback()


# ------------------------------------------------------------------ scope isolation
async def test_scope_isolation(async_client: AsyncClient):
    await approve_flow(async_client, "corporate", "Corporate Brand")
    prod = await approve_flow(async_client, "product:widget", "Widget Brand")
    assert prod["version_number"] == 1  # versions are numbered per scope

    corp_rules = (await async_client.get(f"{BASE}/rules/corporate", headers=EDITOR)).json()
    prod_rules = (await async_client.get(f"{BASE}/rules/product:widget", headers=EDITOR)).json()
    assert corp_rules["rules"]["company_identity"]["brand_name"] == "Corporate Brand"
    assert prod_rules["rules"]["company_identity"]["brand_name"] == "Widget Brand"
    assert prod_rules["product_key"] == "widget" and corp_rules["product_key"] is None

    # a product with no approved constitution does NOT fall back to corporate (or vice versa)
    r = await async_client.get(f"{BASE}/rules/product:gadget", headers=EDITOR)
    assert r.status_code == 404 and r.json()["code"] == "NO_APPROVED_CONSTITUTION"

    # activating a new product version leaves the corporate constitution active
    v2 = await create(async_client, "product:widget", "Widget v2")
    await async_client.post(f"{BASE}/constitutions/{v2['id']}/submit", headers=EDITOR)
    await async_client.post(f"{BASE}/constitutions/{v2['id']}/approve", headers=REVIEWER)
    assert (await async_client.get(f"{BASE}/rules/corporate", headers=EDITOR)).json()["version"] == 1

    listed = (await async_client.get(f"{BASE}/constitutions", params={"scope": "product:widget"}, headers=EDITOR)).json()
    assert {c["scope"] for c in listed} == {"product:widget"}


async def test_product_messaging_not_allowed_in_corporate_scope(async_client: AsyncClient):
    pos = [{"product_name": "Widget", "positioning_statement": "placeholder"}]
    r = await async_client.post(
        f"{BASE}/constitutions", json={"scope": "corporate", "rules": {"product_positioning": pos}}, headers=EDITOR
    )
    assert r.status_code == 422 and "scope isolation" in r.json()["error"]

    # product scope accepts its own product, rejects another product's
    ok = await async_client.post(
        f"{BASE}/constitutions",
        json={"scope": "product:widget", "rules": {"product_positioning": [{**pos[0], "product_key": "widget"}]}},
        headers=EDITOR,
    )
    assert ok.status_code == 201
    bad = await async_client.post(
        f"{BASE}/constitutions",
        json={"scope": "product:widget", "rules": {"product_positioning": [{**pos[0], "product_key": "gadget"}]}},
        headers=EDITOR,
    )
    assert bad.status_code == 422

    # also enforced on update
    c = await create(async_client)
    r = await async_client.put(
        f"{BASE}/constitutions/{c['id']}", json={"rules": {"product_positioning": pos}}, headers=EDITOR
    )
    assert r.status_code == 422


# ------------------------------------------------------------------ restoration
async def test_restore_earlier_version_creates_new_controlled_version(async_client: AsyncClient):
    v1 = await approve_flow(async_client, name="Original")
    v2 = await create(async_client, base_constitution_id=v1["id"], rules=rules("Changed"))
    await async_client.post(f"{BASE}/constitutions/{v2['id']}/submit", headers=EDITOR)
    await async_client.post(f"{BASE}/constitutions/{v2['id']}/approve", headers=REVIEWER)

    r = await async_client.post(f"{BASE}/constitutions/{v1['id']}/restore", json={}, headers=EDITOR)
    assert r.status_code == 201
    v3 = r.json()
    assert v3["version_number"] == 3 and v3["status"] == "DRAFT" and v3["restored_from_id"] == v1["id"]
    assert v3["rules"]["company_identity"]["brand_name"] == "Original"
    assert v3["events"][0]["action"] == "RESTORED"
    # restoration is controlled: still v2 until v3 is reviewed and approved
    assert (await async_client.get(f"{BASE}/rules/corporate", headers=EDITOR)).json()["version"] == 2

    await async_client.post(f"{BASE}/constitutions/{v3['id']}/submit", headers=EDITOR)
    await async_client.post(f"{BASE}/constitutions/{v3['id']}/approve", headers=REVIEWER)
    active = (await async_client.get(f"{BASE}/rules/corporate", headers=EDITOR)).json()
    assert active["version"] == 3 and active["rules"]["company_identity"]["brand_name"] == "Original"
    # the original v1 row is untouched
    assert (await async_client.get(f"{BASE}/constitutions/{v1['id']}", headers=EDITOR)).json()["version_number"] == 1


async def test_restore_guards(async_client: AsyncClient):
    v1 = await approve_flow(async_client)
    assert (await async_client.post(f"{BASE}/constitutions/{v1['id']}/restore", json={}, headers=EDITOR)).status_code == 409  # active
    draft = await create(async_client)
    assert (await async_client.post(f"{BASE}/constitutions/{draft['id']}/restore", json={}, headers=EDITOR)).status_code == 409  # never approved


# ------------------------------------------------------------------ unapproved retrieval
async def test_unapproved_constitutions_never_returned(async_client: AsyncClient):
    r = await async_client.get(f"{BASE}/rules/corporate", headers=EDITOR)
    assert r.status_code == 404
    body = r.json()
    assert body["code"] == "NO_APPROVED_CONSTITUTION" and body["details"]["scope"] == "corporate"

    c = await create(async_client)
    assert (await async_client.get(f"{BASE}/rules/corporate", headers=EDITOR)).status_code == 404  # draft
    await async_client.post(f"{BASE}/constitutions/{c['id']}/submit", headers=EDITOR)
    assert (await async_client.get(f"{BASE}/rules/corporate", headers=EDITOR)).status_code == 404  # in review


async def test_invalid_scope_on_rules_endpoint(async_client: AsyncClient):
    r = await async_client.get(f"{BASE}/rules/not-a-scope", headers=EDITOR)
    assert r.status_code == 422


async def test_unknown_constitution_id(async_client: AsyncClient):
    r = await async_client.get(f"{BASE}/constitutions/00000000-0000-0000-0000-000000000000", headers=EDITOR)
    assert r.status_code == 404 and r.json()["code"] == "NOT_FOUND"


# ------------------------------------------------------------------ harness interface
async def test_brand_get_rules_interface(async_client: AsyncClient):
    with pytest.raises(NoApprovedConstitutionError) as exc:
        await brand.get_rules("corporate")
    assert exc.value.to_dict()["code"] == "NO_APPROVED_CONSTITUTION"

    approved = await approve_flow(async_client)
    result = await brand.get_rules("corporate")
    assert str(result.constitution_id) == approved["id"]
    assert result.scope == "corporate" and result.version == 1
    assert result.approval_status.value == "APPROVED" and result.effective_date is not None
    assert result.rules.company_identity.brand_name == "Test Brand"
    assert result.source_references[0].ref_id == "src-1"

    with pytest.raises(NoApprovedConstitutionError):
        await brand.get_rules("product:widget")  # no cross-scope fallback


async def test_concurrent_active_uniqueness_enforced_by_database(async_client: AsyncClient, db_session):
    v1 = await approve_flow(async_client)
    v2 = await create(async_client, base_constitution_id=v1["id"])
    with pytest.raises(DBAPIError):  # two active rows for one scope is impossible
        await db_session.execute(
            text("UPDATE brand_constitutions SET is_active = true, status = 'APPROVED' WHERE id = :id"), {"id": v2["id"]}
        )
    await db_session.rollback()
