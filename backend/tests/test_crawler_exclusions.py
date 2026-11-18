"""Fix 4: built-in and source-specific exclusions are combined and applied by ONE rule everywhere."""
import itertools

import httpx
import pytest
from httpx import AsyncClient

from app.brain.crawler.url_policy import (
    builtin_exclusion, custom_exclusion, exclusion_reason, excluded_reason, not_allowed,
)
from app.database.session import SyncSessionLocal
from app.models.crawl import WebPage
from sqlalchemy import select
from tests.crawl_helpers import HOST, LONG, FakeSite, make_engine, make_source, pages, plain, run_crawl
from tests.knowledge_helpers import BASE, EDITOR, REVIEWER

NS = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'


def U(path):
    return f"https://{HOST}{path}"


def fetched(site):
    return {r["target"].split("?")[0] for r in site.requests if r["target"] not in ("/robots.txt", "/sitemap.xml")}


def statuses(sid):
    return {u.replace(f"https://{HOST}", ""): (p.status, p.error_code) for u, p in pages(sid).items()}


def make_site(paths):
    site = FakeSite().add("/robots.txt", "", ctype="text/plain")
    for p in paths:
        site.add(p, plain(f"Page {p}", [LONG * 2, f"unique text for {p} " * 8]))
    return site


# ====================================================================== the rule itself
BUILTIN = ["/account", "/login", "/admin/x", "/blog/page/2/", "/x?s=term", "/logo.png"]
CUSTOM = ["/private-area", "/private-area/doc", "/tmp/x"]
CLEAN = ["/", "/services", "/blog/post-1", "/about"]
CONFIG = {"excluded_paths": ["/private-area", "/tmp/*"], "allowed_paths": []}


@pytest.mark.parametrize("path", BUILTIN)
def test_seed_matching_only_builtin_heuristics_is_never_excluded_with_or_without_custom_rules(path):
    """THE regression: seeds used to be exempt from built-ins only when no custom exclusions existed."""
    assert exclusion_reason(U(path), [], [], is_seed=True) is None
    assert exclusion_reason(U(path), ["/private-area"], [], is_seed=True) is None           # was wrongly excluded before
    assert exclusion_reason(U(path), ["/private-area"], ["/blog"], is_seed=True) is None    # allowed_paths never gates seeds


@pytest.mark.parametrize("path", CUSTOM)
def test_seed_matching_a_custom_exclusion_is_excluded(path):
    assert exclusion_reason(U(path), CONFIG["excluded_paths"], [], is_seed=True) == "EXCLUDED_BY_CONFIG"


@pytest.mark.parametrize("path", BUILTIN)
def test_discovered_urls_get_builtin_rules_with_and_without_custom_rules(path):
    assert exclusion_reason(U(path), [], [], is_seed=False) is not None
    assert exclusion_reason(U(path), CONFIG["excluded_paths"], [], is_seed=False) is not None    # combined, not replaced


@pytest.mark.parametrize("path", CUSTOM)
def test_discovered_urls_get_custom_rules(path):
    assert exclusion_reason(U(path), CONFIG["excluded_paths"], [], is_seed=False) == "EXCLUDED_BY_CONFIG"
    assert exclusion_reason(U(path), [], [], is_seed=False) is None                              # not a restriction without config


@pytest.mark.parametrize("path", CLEAN)
def test_ordinary_pages_are_never_excluded(path):
    for seed in (True, False):
        assert exclusion_reason(U(path), CONFIG["excluded_paths"], [], is_seed=seed) is None


def test_allowed_paths_gate_discovered_urls_only():
    assert exclusion_reason(U("/about"), [], ["/blog"], is_seed=False) == "NOT_IN_ALLOWED_PATHS"
    assert exclusion_reason(U("/blog/x"), [], ["/blog"], is_seed=False) is None
    assert exclusion_reason(U("/about"), [], ["/blog"], is_seed=True) is None
    assert exclusion_reason(U("/blog/drafts/x"), ["/blog/drafts"], ["/blog"], is_seed=False) == "EXCLUDED_BY_CONFIG"


def test_combined_rule_is_the_union_of_its_parts_for_discovered_urls():
    configs = [([], []), (["/private-area"], []), (["/tmp/*"], ["/blog", "/services"]), (["/blog/drafts"], ["/blog"])]
    for path, (excl, allow) in itertools.product(BUILTIN + CUSTOM + CLEAN + ["/blog/drafts/x"], configs):
        url = U(path)
        expected = builtin_exclusion(url) or custom_exclusion(url, excl) or not_allowed(url, allow)
        assert exclusion_reason(url, excl, allow, is_seed=False) == expected == excluded_reason(url, excl, allow)
        assert exclusion_reason(url, excl, allow, is_seed=True) == custom_exclusion(url, excl)    # seeds: explicit rules only


# ====================================================================== applied consistently by the crawler
@pytest.mark.parametrize("custom", [[], ["/private-area"]])
def test_seeds_matching_builtin_heuristics_are_crawled_regardless_of_custom_exclusions(knowledge_storage_dir, custom):
    site = make_site(["/", "/account", "/good", "/private-area/x"])
    site.add("/", plain("Home", [LONG * 2], links=["/login", "/private-area/x", "/good", "/account"]))
    sid = make_source()
    out = run_crawl(make_engine(site, knowledge_storage_dir), sid, max_depth=1, seed_urls=[U("/"), U("/account")],
                    excluded_paths=custom)
    got = fetched(site)
    assert {"/", "/account", "/good"} <= got and "/login" not in got                    # seed /account fetched in BOTH configs
    assert ("/private-area/x" in got) is (not custom)                                  # only a real restriction excludes it
    assert statuses(sid)["/account"][0] == "INGESTED" and out.stats["urls_excluded"] >= 1


def test_seed_matching_a_custom_exclusion_is_not_fetched_and_is_reported(knowledge_storage_dir):
    site = make_site(["/", "/private-area/seed"])
    sid = make_source()
    out = run_crawl(make_engine(site, knowledge_storage_dir), sid, max_depth=0,
                    seed_urls=[U("/"), U("/private-area/seed")], excluded_paths=["/private-area"])
    assert "/private-area/seed" not in fetched(site) and "/private-area/seed" not in statuses(sid)
    assert any("seed excluded (EXCLUDED_BY_CONFIG)" in n for n in out.stats["notes"])


CHANNEL_PATHS = ["/ok-page", "/login", "/account/profile", "/private-area/a", "/tmp/x", "/blog/page/2/", "/doc.pdf", "/services/data"]


@pytest.mark.parametrize("channel", ["link", "sitemap", "feed"])
@pytest.mark.parametrize("excluded,allowed", [([], []), (["/private-area", "/tmp/*"], []), (["/private-area"], ["/ok-page", "/services", "/login"])])
def test_every_discovery_channel_applies_the_same_exclusions(knowledge_storage_dir, channel, excluded, allowed):
    """A URL is crawled iff the shared rule allows it, whether it came from a link, a sitemap or a feed."""
    site = make_site(CHANNEL_PATHS)
    links = CHANNEL_PATHS if channel == "link" else []
    site.add("/", plain("Home", [LONG * 2], links=links))
    if channel == "sitemap":
        site.add("/sitemap.xml", f'<urlset {NS}>' + "".join(f"<url><loc>{U(p)}</loc></url>" for p in CHANNEL_PATHS) + "</urlset>")
    feed_urls = []
    if channel == "feed":
        site.add("/feed.xml", "<rss><channel>" + "".join(f"<item><link>{U(p)}</link></item>" for p in CHANNEL_PATHS) + "</channel></rss>",
                 ctype="application/rss+xml")
        feed_urls = [U("/feed.xml")]
    sid = make_source()
    run_crawl(make_engine(site, knowledge_storage_dir), sid, max_depth=1, excluded_paths=excluded, allowed_paths=allowed,
              feed_urls=feed_urls)
    expected = {p for p in CHANNEL_PATHS if exclusion_reason(U(p), excluded, allowed, is_seed=False) is None}
    assert fetched(site) - {"/", "/feed.xml"} == expected
    assert expected                                                                     # the matrix is not vacuous


def test_a_url_that_is_both_a_seed_and_a_discovered_link_follows_the_seed_rule(knowledge_storage_dir):
    site = make_site(["/account"])
    site.add("/", plain("Home", [LONG * 2], links=["/account"]))                         # the link alone would be excluded
    sid = make_source()
    run_crawl(make_engine(site, knowledge_storage_dir), sid, max_depth=1, seed_urls=[U("/"), U("/account")], excluded_paths=["/x"])
    assert site.hits("/account") == 1 and statuses(sid)["/account"][0] == "INGESTED"


def test_allowed_paths_do_not_block_explicit_seeds(knowledge_storage_dir):
    site = make_site(["/", "/about", "/blog/x", "/contact"])
    site.add("/", plain("Home", [LONG * 2], links=["/contact", "/blog/x"]))
    sid = make_source()
    run_crawl(make_engine(site, knowledge_storage_dir), sid, max_depth=1, seed_urls=[U("/"), U("/about")], allowed_paths=["/blog"])
    got = fetched(site)
    assert {"/", "/about", "/blog/x"} <= got and "/contact" not in got


def test_reingest_applies_the_sources_current_rules(knowledge_storage_dir):
    site = make_site(["/seeded", "/account", "/private-area/p", "/regular"])
    sid = make_source(config={"excluded_paths": ["/private-area"]})
    with SyncSessionLocal() as s:
        from app.brain.crawler.engine import url_hash

        def mk(path, via):
            p = WebPage(source_id=sid, scope_key="corporate", url=U(path), url_hash=url_hash(U(path)), domain="testco.example",
                        depth=0, discovered_via=via, status="DISCOVERED", page_metadata={})
            s.add(p); s.flush(); return p.id

        seeded_builtin, discovered_builtin, discovered_custom, regular = (
            mk("/account", "SEED"), mk("/login", "LINK"), mk("/private-area/p", "LINK"), mk("/regular", "LINK"))
        s.commit()
    eng = make_engine(site, knowledge_storage_dir)
    assert eng.reingest_page(seeded_builtin)["status"] == "INGESTED"                    # explicit seed: built-in heuristics do not apply
    assert eng.reingest_page(discovered_builtin) == {"status": "SKIPPED", "error_code": "EXCLUDED_PATH"}
    assert eng.reingest_page(discovered_custom) == {"status": "SKIPPED", "error_code": "EXCLUDED_BY_CONFIG"}
    assert eng.reingest_page(regular)["status"] == "INGESTED"
    assert "/private-area/p" not in fetched(site) and "/login" not in fetched(site)


# ====================================================================== API validation uses the same rule
SRC = {"title": "Site", "source_type": "COMPANY_WEBSITE", "scope": "corporate", "source_url": "https://www.testco.example/"}


async def test_registering_a_seed_that_matches_excluded_paths_is_rejected(async_client: AsyncClient):
    bad = {**SRC, "crawl_config": {"seed_urls": [U("/private-area/x")], "excluded_paths": ["/private-area"]}}
    r = await async_client.post(f"{BASE}/sources", json=bad, headers=EDITOR)
    assert r.status_code == 422 and "excluded_paths" in r.text


async def test_registering_a_seed_that_only_matches_builtin_heuristics_is_allowed(async_client: AsyncClient):
    ok = {**SRC, "crawl_config": {"seed_urls": [U("/account"), U("/login-help/x")], "excluded_paths": ["/private-area"]}}
    r = await async_client.post(f"{BASE}/sources", json=ok, headers=EDITOR)
    assert r.status_code == 201 and r.json()["crawl_config"]["seed_urls"] == [U("/account"), U("/login-help/x")]


async def test_crawl_overrides_are_validated_with_the_same_rule(async_client: AsyncClient):
    s = (await async_client.post(f"{BASE}/sources", json={**SRC, "crawl_config": {"excluded_paths": ["/private-area"]}}, headers=EDITOR)).json()
    await async_client.post(f"{BASE}/sources/{s['id']}/approve", headers=REVIEWER)
    bad_seed = await async_client.post(f"{BASE}/sources/{s['id']}/crawl", json={"seed_urls": [U("/private-area/x")]}, headers=EDITOR)
    assert bad_seed.status_code == 422 and bad_seed.json()["details"]["excluded_seeds"][0]["reason"] == "EXCLUDED_BY_CONFIG"
    ok_seed = await async_client.post(f"{BASE}/sources/{s['id']}/crawl", json={"seed_urls": [U("/account")]}, headers=EDITOR)
    assert ok_seed.status_code == 202 and ok_seed.json()["options"]["excluded_paths"] == ["/private-area"]
