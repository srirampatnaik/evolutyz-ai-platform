"""Entity-scoped conflict detection: company vs client vs product vs industry, ambiguity flagging, review, supersession."""
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.brain.crawler.claims import DocContext, EntityIndex, attribute_claim, extract_claim_matches
from app.database.session import SyncSessionLocal
from app.models.crawl import ClaimConflict
from app.models.knowledge import DocumentClaim, KnowledgeEntity
from tests.governance_helpers import doc_row, make_doc, make_entity, make_gov_source, refresh_conflicts
from tests.knowledge_helpers import BASE, EDITOR, REVIEWER

COMPANY_30 = "We have operated in 30 countries for many years."
CLIENT_10 = "Acme Foods operates in 10 countries."


def conflicts(scope="corporate", status=None):
    with SyncSessionLocal() as s:
        rows = s.execute(select(ClaimConflict).where(ClaimConflict.scope_key == scope)).scalars().all()
        return [(c.subject_type, c.metric, c.status, sorted({o["value"] for o in c.occurrences})) for c in rows
                if status is None or c.status == status]


def claims_of(doc_id):
    with SyncSessionLocal() as s:
        return [(c.metric, c.value, c.subject_type, c.attribution, c.review_status)
                for c in s.execute(select(DocumentClaim).where(DocumentClaim.document_id == doc_id)
                                   .order_by(DocumentClaim.metric, DocumentClaim.value)).scalars()]


# ====================================================================== attribution (pure)
class Fake:
    def __init__(self, i, t, n, aliases=()):
        self.id, self.entity_type, self.name, self.slug, self.aliases = i, t, n, n.lower(), list(aliases)


INDEX = EntityIndex([Fake("c1", "CLIENT", "Acme Foods", ["Acme"]), Fake("c2", "CLIENT", "Globex"),
                     Fake("p1", "PRODUCT", "Widget Pro"), Fake("co", "COMPANY", "TestCo", ["Test Company"])])
CTX = DocContext("corporate", "corporate")


@pytest.mark.parametrize("sentence,subject,how,reason", [
    ("Acme Foods operates in 10 countries.", "CLIENT", "EXPLICIT_ENTITY", None),
    ("ACME is present in 10 countries.", "CLIENT", "EXPLICIT_ENTITY", None),                   # alias, case-insensitive
    ("Widget Pro is used in 12 countries.", "PRODUCT", "EXPLICIT_ENTITY", None),
    ("TestCo operates in 30 countries.", "COMPANY", "EXPLICIT_ENTITY", None),
    ("We operate in 30 countries.", "COMPANY", "COMPANY_SELF_REFERENCE", None),
    ("Our teams span 30 countries.", "COMPANY", "COMPANY_SELF_REFERENCE", None),
    ("We delivered 120 projects for our clients.", "COMPANY", "COMPANY_SELF_REFERENCE", None),   # 'our' of 'our clients' is not the subject
    ("Our client operates in 10 countries.", "AMBIGUOUS", "NONE", "UNNAMED_CLIENT"),            # unnamed client: never guessed
    ("The customer has 500 employees.", "AMBIGUOUS", "NONE", "UNNAMED_CLIENT"),
    ("Operates in 40 countries.", "AMBIGUOUS", "NONE", "NO_SUBJECT_CUE"),
    ("Acme Foods and Globex span 9 countries.", "AMBIGUOUS", "NONE", "MULTIPLE_SUBJECTS"),
    ('The founder said "we work in 50 countries".', "AMBIGUOUS", "NONE", "QUOTED_SPEAKER_UNCLEAR"),
])
def test_attribution_uses_only_registered_entities_and_flags_the_rest(sentence, subject, how, reason):
    a = attribute_claim(sentence, CTX, INDEX)
    assert (a.subject_type, a.how, a.ambiguity_reason) == (subject, how, reason)


def test_unregistered_names_are_never_mapped_to_an_entity():
    a = attribute_claim("Initech operates in 10 countries.", CTX, INDEX)            # a client nobody registered
    assert a.subject_type == "AMBIGUOUS" and a.ambiguity_reason == "NO_SUBJECT_CUE"


def test_apostrophes_do_not_break_registered_names():
    idx = EntityIndex([Fake("c9", "CLIENT", "Domino's")])
    assert attribute_claim("Dominos operates in 80 countries.", CTX, idx).subject_type == "CLIENT"
    assert attribute_claim("Domino’s operates in 80 countries.", CTX, idx).subject_type == "CLIENT"


def test_document_metadata_provides_documented_defaults():
    client = INDEX.refs[0]
    with_client = DocContext("corporate", "corporate", client=client)
    a = attribute_claim("Operates in 83 countries.", with_client, INDEX)
    assert (a.subject_type, a.how, a.subject_label) == ("CLIENT", "DOCUMENT_CLIENT", "Acme Foods")
    assert attribute_claim("We operate in 30 countries.", with_client, INDEX).subject_type == "COMPANY"   # explicit cue wins
    assert attribute_claim("Our client operates in 10 countries.", with_client, INDEX).subject_type == "CLIENT"
    industry = DocContext("corporate", "corporate", industry="retail")
    a = attribute_claim("The retail sector spans 90 countries.", industry, INDEX)
    assert (a.subject_type, a.subject_key, a.how) == ("INDUSTRY", "retail", "INDUSTRY_CUE")
    assert attribute_claim("Operates in 90 countries.", industry, INDEX).subject_type == "AMBIGUOUS"      # no 'sector' cue
    product = DocContext("product:widget", "product", product_key="widget")
    a = attribute_claim("Used in 12 countries.", product, INDEX)
    assert (a.subject_type, a.subject_key) == ("PRODUCT", "product:widget")
    official = DocContext("corporate", "corporate", trust_class="OFFICIAL_COMPANY")
    assert attribute_claim("Founded in 2010.", official, INDEX).how == "OFFICIAL_SOURCE_DEFAULT"
    third = DocContext("corporate", "corporate", trust_class="THIRD_PARTY")
    assert attribute_claim("Founded in 2010.", third, INDEX).subject_type == "AMBIGUOUS"                # third parties: never assumed


def test_matches_carry_their_sentence():
    ms = extract_claim_matches("First sentence. We operate in 30 countries. Acme serves 10 countries.")
    assert [(m.metric, m.value) for m in ms] == [("countries", 30), ("countries", 10)]
    assert "operate in 30" in ms[0].sentence and "Acme" in ms[1].sentence


# ====================================================================== conflicts per subject
def test_client_claim_does_not_conflict_with_company_claim():
    """The motivating example: a client in 10 countries vs a company in 30 countries."""
    make_entity("Acme Foods", aliases=["Acme"])
    make_doc(texts=[COMPANY_30], claims=True)
    make_doc(texts=[CLIENT_10], claims=True)
    assert refresh_conflicts() == 0 and conflicts() == []


def test_company_level_conflicts_are_still_detected():
    make_doc(texts=["We have operated in 30 countries."], claims=True)
    make_doc(texts=["We have operated in 25 countries."], claims=True)
    assert refresh_conflicts() == 1
    assert conflicts() == [("COMPANY", "countries", "OPEN", [25, 30])]


def test_client_level_conflicts_are_detected_for_the_same_client_only():
    make_entity("Acme Foods", aliases=["Acme"])
    make_entity("Globex")
    make_doc(texts=["Acme Foods operates in 10 countries."], claims=True)
    make_doc(texts=["Acme operates in 14 countries."], claims=True)                 # same client, different value: conflict
    make_doc(texts=["Globex operates in 99 countries."], claims=True)               # different client: unrelated
    assert refresh_conflicts() == 1
    assert conflicts() == [("CLIENT", "countries", "OPEN", [10, 14])]
    with SyncSessionLocal() as s:
        c = s.execute(select(ClaimConflict)).scalar_one()
        assert c.subject_label == "Acme Foods" and all(o["subject_type"] == "CLIENT" for o in c.occurrences)


def test_document_level_client_reference_scopes_claims_without_naming_the_client_in_the_text():
    acme = make_entity("Acme Foods")
    a = make_doc(texts=["The programme covers 83 countries."], client=acme, claims=True)
    b = make_doc(texts=["The programme covers 43 countries."], client=acme, claims=True)
    make_doc(texts=["We operate in 30 countries."], claims=True)
    assert [c[3] for c in claims_of(a)] == ["DOCUMENT_CLIENT"]
    assert refresh_conflicts() == 1 and conflicts() == [("CLIENT", "countries", "OPEN", [43, 83])]


def test_product_specific_claims_are_isolated_from_company_claims():
    make_entity("Widget Pro", "PRODUCT")
    make_doc(texts=["We operate in 30 countries."], claims=True)
    make_doc(texts=["Widget Pro is used in 12 countries."], claims=True)
    make_doc(texts=["Widget Pro is used in 15 countries."], claims=True)
    refresh_conflicts()
    assert conflicts() == [("PRODUCT", "countries", "OPEN", [12, 15])]               # only the two PRODUCT claims collide


def test_product_brand_scope_never_conflicts_with_corporate_scope():
    make_doc(texts=["We operate in 30 countries."], claims=True)
    make_doc(texts=["Used in 12 countries."], scope="product:widget", claims=True)
    make_doc(texts=["Used in 14 countries."], scope="product:widget", claims=True)
    refresh_conflicts("corporate"); refresh_conflicts("product:widget")
    assert conflicts("corporate") == []
    assert conflicts("product:widget") == [("PRODUCT", "countries", "OPEN", [12, 14])]


def test_industry_level_statistics_conflict_only_within_the_same_industry():
    make_doc(texts=["The retail sector spans 90 countries."], industry="retail", claims=True)
    make_doc(texts=["The retail industry spans 70 countries."], industry="retail", claims=True)
    make_doc(texts=["The healthcare sector spans 20 countries."], industry="healthcare", claims=True)
    make_doc(texts=["We operate in 30 countries."], claims=True)
    refresh_conflicts()
    assert conflicts() == [("INDUSTRY", "countries", "OPEN", [70, 90])]


def test_third_party_and_unlabelled_claims_are_flagged_not_compared():
    d1 = make_doc(texts=["Operates in 40 countries."], claims=True)                  # no subject cue
    d2 = make_doc(texts=["Operates in 25 countries."], claims=True)
    make_doc(texts=["Founded in 2012."], stype="THIRD_PARTY_ARTICLE", trust="THIRD_PARTY", claims=True)
    make_doc(texts=["Founded in 2010."], stype="THIRD_PARTY_ARTICLE", trust="THIRD_PARTY", claims=True)
    assert refresh_conflicts() == 0 and conflicts() == []                            # ambiguous claims never create conflicts
    assert claims_of(d1) == [("countries", 40, "AMBIGUOUS", "NONE", "OPEN")]
    with SyncSessionLocal() as s:
        open_items = s.execute(select(DocumentClaim).where(DocumentClaim.review_status == "OPEN")).scalars().all()
        assert len(open_items) == 4 and {c.ambiguity_reason for c in open_items} == {"NO_SUBJECT_CUE"}


def test_official_company_website_defaults_to_company_voice():
    make_doc(texts=["Founded in 2010."], stype="COMPANY_WEBSITE", trust="OFFICIAL_COMPANY", claims=True)
    make_doc(texts=["Founded in 2012."], stype="COMPANY_WEBSITE", trust="OFFICIAL_COMPANY", claims=True)
    refresh_conflicts()
    assert conflicts() == [("COMPANY", "founded_year", "OPEN", [2010, 2012])]


def test_historical_documents_do_not_conflict_with_their_replacement():
    old = make_doc(texts=["Acme Foods operates in 83 countries."], claims=True)
    make_entity("Acme Foods")
    new = make_doc(texts=["Acme Foods operates in 43 countries."], claims=True)
    # entity was registered AFTER the first document was extracted, so re-extract it (as re-processing would)
    from app.brain.crawler.claims import record_document_claims

    with SyncSessionLocal() as s:
        record_document_claims(s, old); s.commit()
    assert refresh_conflicts() == 1
    from sqlalchemy import update
    from app.models.knowledge import Document
    from datetime import datetime, timezone

    with SyncSessionLocal() as s:
        s.execute(update(Document).where(Document.id == old).values(superseded_at=datetime.now(timezone.utc), superseded_by_id=new))
        s.commit()
    assert refresh_conflicts() == 0 and conflicts(status="OPEN") == [] and conflicts()[0][2] == "CLEARED"


def test_rejected_and_unprocessed_documents_are_ignored():
    make_doc(texts=["We operate in 30 countries."], claims=True)
    make_doc(texts=["We operate in 25 countries."], approval="REJECTED", claims=True)
    make_doc(texts=["We operate in 20 countries."], status="PENDING", claims=True)
    assert refresh_conflicts() == 0


# ====================================================================== review workflow (API)
async def test_ambiguous_claims_are_listed_and_can_be_assigned_to_a_registered_client(async_client: AsyncClient):
    acme = (await async_client.post(f"{BASE}/entities", json={"scope": "corporate", "entity_type": "CLIENT", "name": "Acme Foods"},
                                    headers=EDITOR)).json()["id"]
    make_doc(texts=["We operate in 30 countries."], claims=True)
    a = make_doc(texts=["Operates in 83 countries."], claims=True)                   # ambiguous
    b = make_doc(texts=["Operates in 43 countries."], claims=True)                   # ambiguous
    refresh_conflicts()
    assert conflicts() == []
    items = (await async_client.get(f"{BASE}/claims/review", params={"scope": "corporate"}, headers=EDITOR)).json()
    assert len(items) == 2 and {i["ambiguity_reason"] for i in items} == {"NO_SUBJECT_CUE"} and items[0]["review_status"] == "OPEN"
    assert all(i["scope"] == "corporate" and i["snippet"] for i in items)
    # editors cannot resolve; reviewers can, and entities are validated (never guessed)
    assign = {"action": "ASSIGN", "subject_type": "CLIENT", "entity_id": acme, "note": "confirmed with the case study owner"}
    assert (await async_client.post(f"{BASE}/claims/{items[0]['id']}/resolve", json=assign, headers=EDITOR)).status_code == 403
    r1 = await async_client.post(f"{BASE}/claims/{items[0]['id']}/resolve", json=assign, headers=REVIEWER)
    assert r1.status_code == 200 and r1.json()["review_status"] == "RESOLVED" and r1.json()["resolved_subject_label"] == "Acme Foods"
    assert conflicts() == []                                                         # only one client claim so far
    await async_client.post(f"{BASE}/claims/{items[1]['id']}/resolve", json=assign, headers=REVIEWER)
    assert conflicts() == [("CLIENT", "countries", "OPEN", [43, 83])]                # now a client-level conflict, not company-level
    assert (await async_client.post(f"{BASE}/claims/{items[0]['id']}/resolve", json=assign, headers=REVIEWER)).status_code == 409
    assert (await async_client.get(f"{BASE}/claims/review", params={"status": "RESOLVED"}, headers=EDITOR)).json()[0]["resolved_by"] == "rhea"


async def test_dismissed_claims_never_conflict(async_client: AsyncClient):
    make_doc(texts=["We operate in 30 countries."], claims=True)
    amb = make_doc(texts=["Operates in 31 countries."], claims=True)
    items = (await async_client.get(f"{BASE}/claims/review", headers=EDITOR)).json()
    r = await async_client.post(f"{BASE}/claims/{items[0]['id']}/resolve", json={"action": "DISMISS", "note": "marketing copy"}, headers=REVIEWER)
    assert r.json()["review_status"] == "DISMISSED" and refresh_conflicts() == 0
    assert (await async_client.get(f"{BASE}/claims/review", headers=EDITOR)).json() == []     # the open queue is empty now


async def test_resolution_validates_the_subject(async_client: AsyncClient):
    make_doc(texts=["Operates in 31 countries."], claims=True)
    claim = (await async_client.get(f"{BASE}/claims/review", headers=EDITOR)).json()[0]["id"]
    product = (await async_client.post(f"{BASE}/entities", json={"scope": "corporate", "entity_type": "PRODUCT", "name": "Widget Pro"}, headers=EDITOR)).json()["id"]
    other_scope = (await async_client.post(f"{BASE}/entities", json={"scope": "product:x", "entity_type": "CLIENT", "name": "Elsewhere"}, headers=EDITOR)).json()["id"]
    bad = [{"action": "ASSIGN"}, {"action": "ASSIGN", "subject_type": "CLIENT"}, {"action": "ASSIGN", "subject_type": "INDUSTRY"},
           {"action": "ASSIGN", "subject_type": "CLIENT", "entity_id": product},            # a PRODUCT entity is not a CLIENT
           {"action": "ASSIGN", "subject_type": "CLIENT", "entity_id": other_scope},        # entity from another brand scope
           {"action": "ASSIGN", "subject_type": "CLIENT", "entity_id": "00000000-0000-0000-0000-000000000000"}]
    for body in bad:
        assert (await async_client.post(f"{BASE}/claims/{claim}/resolve", json=body, headers=REVIEWER)).status_code == 422, body
    ok = await async_client.post(f"{BASE}/claims/{claim}/resolve", json={"action": "ASSIGN", "subject_type": "COMPANY"}, headers=REVIEWER)
    assert ok.status_code == 200 and ok.json()["resolved_subject_key"] == "company"


def test_review_decisions_survive_reprocessing():
    from app.brain.crawler.claims import record_document_claims

    doc = make_doc(texts=["Operates in 31 countries."], claims=True)
    with SyncSessionLocal() as s:
        c = s.execute(select(DocumentClaim)).scalar_one()
        c.review_status, c.resolved_subject_type, c.resolved_subject_key, c.resolved_by = "RESOLVED", "COMPANY", "company", "rhea"
        s.commit()
        record_document_claims(s, doc); s.commit()                                   # document re-processed
        again = s.execute(select(DocumentClaim)).scalar_one()
        assert (again.review_status, again.resolved_subject_type, again.resolved_by) == ("RESOLVED", "COMPANY", "rhea")


async def test_conflicts_api_exposes_the_subject(async_client: AsyncClient):
    make_entity("Acme Foods")
    make_doc(texts=["Acme Foods operates in 10 countries."], claims=True)
    make_doc(texts=["Acme Foods operates in 14 countries."], claims=True)
    refresh_conflicts()
    rows = (await async_client.get(f"{BASE}/conflicts", params={"scope": "corporate", "status": "open"}, headers=EDITOR)).json()
    assert len(rows) == 1 and rows[0]["subject_type"] == "CLIENT" and rows[0]["subject_label"] == "Acme Foods"
    assert (await async_client.get(f"{BASE}/conflicts", params={"subject_type": "company"}, headers=EDITOR)).json() == []
    assert len((await async_client.get(f"{BASE}/conflicts", params={"subject_type": "client"}, headers=EDITOR)).json()) == 1


async def test_changing_a_documents_client_reattributes_its_claims(async_client: AsyncClient):
    acme = (await async_client.post(f"{BASE}/entities", json={"scope": "corporate", "entity_type": "CLIENT", "name": "Acme Foods"}, headers=EDITOR)).json()["id"]
    doc = make_doc(texts=["The programme covers 83 countries."], claims=True)
    assert claims_of(doc)[0][2] == "AMBIGUOUS"
    r = await async_client.patch(f"{BASE}/documents/{doc}/metadata", json={"client_entity_id": acme}, headers=EDITOR)
    assert r.status_code == 200 and claims_of(doc)[0][2:] == ("CLIENT", "DOCUMENT_CLIENT", "NONE")
