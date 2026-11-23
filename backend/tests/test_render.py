"""Phase B: JavaScript rendering. Policy, budgets, request broker and engine integration (no browser needed: a scripted
fake browser sends its requests through the real RequestBroker and SafeFetcher against the fake site).

The real-browser and container-isolation tests live in tests/renderer/ and run only against the renderer container.
"""
import re
from pathlib import Path

import httpx
import pytest

from app.brain.crawler.fetcher import FetchResult
from app.brain.crawler.renderer import (
    Abort, ESSENTIAL_TYPES, Fulfill, RENDER_BLOCKED, RENDER_BUDGET_EXCEEDED, RENDER_BUSY, RENDER_CRASHED, RENDER_DISABLED,
    RENDER_ERROR_CODES, RENDER_FAILED, RENDER_TIMEOUT, RENDERER_UNAVAILABLE, RenderBudget, RenderError, RenderPolicy,
)
from app.core.config import settings
from app.database.session import SyncSessionLocal
from app.models.crawl import CrawlJob
from app.models.knowledge import Document, DocumentChunk
from sqlalchemy import select

from tests.crawl_helpers import (
    HOST, LONG, FakeClock, FakeSite, article, make_engine, make_job, make_source, pages, run_crawl,
)
from tests.render_helpers import SHELL, FakeBrowser, make_broker, plain_page, rendered_html

CDN = "cdn.testco.example"
API = "api.testco.example"
BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent


def U(path, host=HOST):
    return f"https://{host}{path}"


def st(source_id):
    return {u.replace(f"https://{HOST}", ""): (p.status, p.error_code) for u, p in pages(source_id).items()}


@pytest.fixture
def site():
    s = FakeSite()
    s.add("/robots.txt", "", ctype="text/plain")
    s.add("/sitemap.xml", "", status=404, ctype="text/plain")
    return s


@pytest.fixture
def rendering_on(monkeypatch):
    monkeypatch.setattr(settings, "CRAWL_JS_RENDERING_ENABLED", True)


def run_with_browser(site, storage_dir, browser, **options):
    sid = make_source(scope=options.pop("scope", "corporate"))
    eng = make_engine(site, storage_dir, renderer=browser, inline=options.pop("inline", False))
    job_id = make_job(sid, **{"max_depth": 0, **options})
    outcome = eng.run(job_id)
    return sid, outcome


def doc_response(site, host=HOST, path="/", html=SHELL):
    return FetchResult(url=U(path, host), final_url=U(path, host), status_code=200,
                       headers={"content-type": "text/html; charset=utf-8"}, body=html.encode())


# ====================================================================== 1. host policy
def test_primary_host_follows_the_site_rule_and_extra_hosts_are_exact():
    policy = RenderPolicy(primary_host="www.testco.example", extra_hosts=("cdn.testco.example",))
    assert policy.host_allowed("www.testco.example") and policy.host_allowed("testco.example")     # www. ignored, as in the crawler
    assert policy.host_allowed("cdn.testco.example")
    for host in ("evil.testco.example", "www.cdn.testco.example", "sub.cdn.testco.example", "testco.example.evil.com",
                 "cdn.testco.example.evil.com", "CDN2.testco.example", "", "localhost", "127.0.0.1"):
        assert not policy.host_allowed(host), host
    assert policy.host_allowed("CDN.TESTCO.EXAMPLE.")        # case and trailing dot are normalised
    assert policy.allowed_hosts == ["www.testco.example", "cdn.testco.example"]


def test_render_error_codes_are_the_approved_set():
    assert RENDER_ERROR_CODES == {"RENDER_DISABLED", "RENDERER_UNAVAILABLE", "RENDER_BUSY", "RENDER_TIMEOUT", "RENDER_CRASHED",
                                  "RENDER_BLOCKED", "RENDER_BUDGET_EXCEEDED", "RENDER_FAILED"}
    assert ESSENTIAL_TYPES == {"document", "script", "xhr", "fetch"}


# ====================================================================== 2. the request broker (every browser request)
def test_only_get_requests_are_ever_proxied(site):
    site.add("/api/x", "{}", ctype="application/json")
    b = make_broker(site, primary=HOST)
    for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
        d = b.handle(U("/api/x"), method=method, resource_type="fetch")
        assert isinstance(d, Abort) and d.code == "METHOD_NOT_ALLOWED"
    assert site.hits("/api/x") == 0                                    # nothing reached the network


@pytest.mark.parametrize("url,code", [
    ("http://127.0.0.1/", "SSRF_BLOCKED"), ("http://localhost/x", "SSRF_BLOCKED"), ("http://169.254.169.254/latest/meta-data", "SSRF_BLOCKED"),
    ("http://[::1]/", "SSRF_BLOCKED"), ("http://10.0.0.5/", "SSRF_BLOCKED"), ("http://2130706433/", "SSRF_BLOCKED"),
    ("http://0x7f.1/", "SSRF_BLOCKED"), ("http://metadata.google.internal/", "SSRF_BLOCKED"), ("http://db.internal/", "SSRF_BLOCKED"),
    ("file:///etc/passwd", "UNSUPPORTED_SCHEME"), ("ftp://example.com/x", "UNSUPPORTED_SCHEME"), ("gopher://x/", "UNSUPPORTED_SCHEME"),
    ("https://user:pw@www.testco.example/", "CREDENTIALS_IN_URL"), ("https://www.testco.example:8443/", "PORT_NOT_ALLOWED"),
    ("javascript:alert(1)", "UNSUPPORTED_SCHEME"), ("", "INVALID_URL"),
])
def test_non_public_and_unsupported_targets_never_reach_the_network(site, url, code):
    b = make_broker(site, primary=HOST)
    d = b.handle(url, resource_type="fetch")
    assert isinstance(d, Abort) and d.code == code, (url, d)
    assert site.requests == []


def test_hosts_outside_the_allow_list_are_blocked_without_any_request(site):
    site.add("/lib.js", "x", host="evil.example", ctype="text/javascript")
    site.add("/img.png", "x", host=CDN, ctype="image/png")
    b = make_broker(site, primary=HOST, extra=())                       # the CDN is NOT approved
    for url in (U("/lib.js", "evil.example"), U("/img.png", CDN), U("/x", "sub." + HOST), U("/x", "www." + CDN)):
        d = b.handle(url, resource_type="script")
        assert isinstance(d, Abort) and d.code == "HOST_NOT_ALLOWED", url
    assert site.requests == []
    assert all(x.essential for x in b.blocked) and len(b.blocked) == 4


def test_an_approved_extra_host_is_reachable_but_still_subject_to_ssrf_checks(site):
    site.add("/lib.js", "var x=1", host=CDN, ctype="text/javascript")
    site.host("rebind.testco.example", "10.0.0.5")                      # an APPROVED host that resolves to a private address
    b = make_broker(site, primary=HOST, extra=(CDN, "rebind.testco.example"))
    ok = b.handle(U("/lib.js", CDN), resource_type="script")
    assert isinstance(ok, Fulfill) and ok.status == 200 and ok.body == b"var x=1"
    bad = b.handle(U("/x", "rebind.testco.example"), resource_type="script")
    assert isinstance(bad, Abort) and bad.code == "SSRF_BLOCKED"
    assert [r["host"] for r in site.requests] == [CDN]                  # the private-resolving host was never contacted


def test_restricted_platforms_are_never_loaded_even_if_listed(site):
    b = make_broker(site, primary=HOST, extra=("www.linkedin.com", "linkedin.com"))
    d = b.handle("https://www.linkedin.com/company/evolutyz", resource_type="document")
    assert isinstance(d, Abort) and d.code == "APPROVED_ACCESS_ONLY" and site.requests == []


def test_cookies_and_credentials_are_never_forwarded_and_response_cookies_never_reach_the_browser(site):
    site.add("/data.json", httpx.Response(200, content=b'{"a":1}', headers={
        "content-type": "application/json", "set-cookie": "sid=1; HttpOnly", "content-encoding": "identity",
        "strict-transport-security": "max-age=1", "alt-svc": 'h3=":443"', "x-keep": "yes"}))
    b = make_broker(site, primary=HOST)
    d = b.handle(U("/data.json"), resource_type="fetch", request_headers={
        "accept": "application/json", "origin": "https://www.testco.example", "referer": "https://www.testco.example/",
        "cookie": "session=SECRET", "authorization": "Bearer SECRET", "x-custom": "leak"})
    assert isinstance(d, Fulfill)
    sent = site.requests[-1]["headers"]
    assert "cookie" not in sent and "authorization" not in sent and "x-custom" not in sent
    assert sent["origin"] == "https://www.testco.example" and sent["accept"] == "application/json"
    lowered = {k.lower() for k in d.headers}
    assert not ({"set-cookie", "content-encoding", "content-length", "strict-transport-security", "alt-svc"} & lowered)
    assert d.headers["x-keep"] == "yes"


def test_the_already_fetched_document_is_served_without_a_second_request(site):
    doc = doc_response(site)
    b = make_broker(site, primary=HOST, document=doc)
    d = b.handle(U("/"), resource_type="document", is_main_document=True)
    assert isinstance(d, Fulfill) and d.body == SHELL.encode() and site.requests == []
    again = b.handle(U("/"), resource_type="document", is_main_document=True)   # a second navigation DOES go to the network
    assert isinstance(again, (Fulfill, Abort)) and len(site.requests) == 1
    other = make_broker(make_site := FakeSite(), primary=HOST, document=doc)
    make_site.add("/other", "x")
    other.handle(U("/other"), resource_type="document", is_main_document=True)  # a different URL is not the cached one
    assert make_site.hits("/other") == 1


# ---- redirects
def test_redirects_are_followed_by_the_broker_hop_by_hop_and_never_handed_to_the_browser(site):
    """Phase B spike finding: if a 3xx were fulfilled to Chromium it would follow the Location through its OWN network stack,
    bypassing the broker. So the broker follows redirects itself, validating every hop, and returns only the final response."""
    site.add("/go", httpx.Response(302, headers={"location": "/dest"}))
    site.add("/dest", "FINAL", ctype="text/plain")
    site.add("/off", httpx.Response(302, headers={"location": "https://evil.example/x"}))
    site.add("/internal", httpx.Response(302, headers={"location": "https://127.0.0.1/admin"}))
    site.add("/internal-http", httpx.Response(302, headers={"location": "http://127.0.0.1/admin"}))
    site.add("/down", httpx.Response(302, headers={"location": "http://www.testco.example/insecure"}))
    site.add("/nolocation", httpx.Response(302))
    b = make_broker(site, primary=HOST)
    ok = b.handle(U("/go"), resource_type="fetch")
    assert isinstance(ok, Fulfill) and ok.status == 200 and ok.body == b"FINAL"
    assert "location" not in {k.lower() for k in ok.headers}
    assert b.budget.redirects == 1 and site.hits("/dest") == 1
    for path, code in (("/off", "REDIRECT_OFF_DOMAIN"), ("/internal", "SSRF_BLOCKED"), ("/internal-http", "REDIRECT_DOWNGRADE"),
                       ("/down", "REDIRECT_DOWNGRADE"), ("/nolocation", "BAD_REDIRECT")):
        d = b.handle(U(path), resource_type="document", is_main_document=True)
        assert isinstance(d, Abort) and d.code == code, path
    assert not any(r["host"] in ("evil.example", "127.0.0.1") for r in site.requests)


def test_every_redirect_hop_is_checked_against_robots_and_the_ssrf_rules(site):
    site.host("rebind.testco.example", "10.0.0.5")
    site.add("/to-cdn", httpx.Response(302, headers={"location": f"https://{CDN}/private/x.js"}))
    site.add("/private/x.js", "x", host=CDN, ctype="text/javascript")
    site.add("/to-rebind", httpx.Response(302, headers={"location": "https://rebind.testco.example/x"}))
    site.add("/via-cdn", httpx.Response(302, headers={"location": f"https://{CDN}/ok.js"}))
    site.add("/ok.js", "x", host=CDN, ctype="text/javascript")
    b = make_broker(site, primary=HOST, extra=(CDN, "rebind.testco.example"), robots={CDN: "User-agent: *\nDisallow: /private\n"})
    blocked = b.handle(U("/to-cdn"), resource_type="script")                       # target host is approved, robots say no
    assert isinstance(blocked, Abort) and blocked.code == "ROBOTS_DISALLOWED" and site.hits("/private/x.js", CDN) == 0
    rebound = b.handle(U("/to-rebind"), resource_type="script")                    # approved host, but it resolves privately
    assert isinstance(rebound, Abort) and rebound.code == "SSRF_BLOCKED"
    allowed = b.handle(U("/via-cdn"), resource_type="script")                      # an approved, robots-clean hop is followed
    assert isinstance(allowed, Fulfill) and allowed.status == 200 and site.hits("/ok.js", CDN) == 1


def test_redirect_budget_is_ten_hops_per_page(site):
    for i in range(10):                                  # c0 -> c1 -> ... -> c10 (10 hops) -> final
        site.add(f"/c{i}", httpx.Response(302, headers={"location": f"/c{i + 1}"}))
    site.add("/c10", "END", ctype="text/plain")
    b = make_broker(site, primary=HOST)
    ok = b.handle(U("/c0"), resource_type="document", is_main_document=True)
    assert isinstance(ok, Fulfill) and ok.body == b"END" and b.budget.redirects == 10
    for i in range(12):                                  # a longer chain: the 11th hop exceeds the budget
        site.add(f"/d{i}", httpx.Response(302, headers={"location": f"/d{i + 1}"}))
    fresh = make_broker(site, primary=HOST)
    with pytest.raises(RenderError) as exc:
        fresh.handle(U("/d0"), resource_type="document", is_main_document=True)
    assert exc.value.code == RENDER_BUDGET_EXCEEDED
    site.add("/loop", httpx.Response(302, headers={"location": "/loop"}))          # an infinite loop ends at the same budget
    with pytest.raises(RenderError) as exc2:
        make_broker(site, primary=HOST).handle(U("/loop"), resource_type="fetch")
    assert exc2.value.code == RENDER_BUDGET_EXCEEDED


def test_the_browser_never_receives_any_3xx(site):
    site.add("/a", httpx.Response(301, headers={"location": "/b"}))
    site.add("/b", httpx.Response(307, headers={"location": "/c"}))
    site.add("/c", "ok", ctype="text/plain")
    for rtype, main in (("document", True), ("fetch", False), ("script", False), ("image", False)):
        d = make_broker(site, primary=HOST).handle(U("/a"), resource_type=rtype, is_main_document=main)
        assert isinstance(d, Fulfill) and d.status == 200


# ---- budgets
def test_request_cap_is_sixty_per_page(site):
    site.add("/a", "x")
    b = make_broker(site, primary=HOST)
    for _ in range(60):
        b.handle(U("/a"), resource_type="script")
    with pytest.raises(RenderError) as exc:
        b.handle(U("/a"), resource_type="script")
    assert exc.value.code == RENDER_BUDGET_EXCEEDED and b.budget.requests == 61


def test_byte_cap_is_fifteen_megabytes_total(site):
    site.add("/big", b"x" * 1000)
    b = make_broker(site, primary=HOST, max_bytes=2500)
    assert isinstance(b.handle(U("/big"), resource_type="script"), Fulfill)
    assert isinstance(b.handle(U("/big"), resource_type="script"), Fulfill)
    third = b.handle(U("/big"), resource_type="script")                 # only 500 bytes of budget are left: refused WHILE streaming
    assert isinstance(third, Abort) and third.code == "RESPONSE_TOO_LARGE" and b.budget.bytes <= 2500
    # a response we already hold (the prefetched document) that exceeds the budget aborts the whole render
    doc = FetchResult(url=U("/"), final_url=U("/"), status_code=200, headers={"content-type": "text/html"}, body=b"x" * 3000)
    big = make_broker(site, primary=HOST, document=doc, max_bytes=2500)
    with pytest.raises(RenderError) as exc:
        big.handle(U("/"), resource_type="document", is_main_document=True)
    assert exc.value.code == RENDER_BUDGET_EXCEEDED
    assert RenderBudget.from_settings().max_bytes == 15 * 1024 * 1024
    assert RenderBudget.from_settings().max_requests == 60 and RenderBudget.from_settings().max_redirects == 10


def test_a_single_response_cannot_exceed_the_remaining_byte_budget(site):
    site.add("/huge", b"y" * 5000)
    b = make_broker(site, primary=HOST, max_bytes=1000)
    d = b.handle(U("/huge"), resource_type="script")                   # fetch_once is capped at the remaining budget
    assert isinstance(d, Abort) and d.code == "RESPONSE_TOO_LARGE"


def test_time_limit_is_thirty_seconds_wall_clock(site):
    clock = FakeClock()
    site.add("/a", "x")
    b = make_broker(site, primary=HOST, clock=clock)
    b.handle(U("/a"), resource_type="script")
    clock.now = 31.0
    with pytest.raises(RenderError) as exc:
        b.handle(U("/a"), resource_type="script")
    assert exc.value.code == RENDER_TIMEOUT
    assert RenderBudget.from_settings().max_requests == settings.CRAWL_RENDER_MAX_SUBREQUESTS == 60
    assert settings.CRAWL_RENDER_TIMEOUT_SECONDS == 30


# ---- robots
def test_robots_apply_per_origin_and_extra_hosts_fail_closed(site):
    site.add("/app.js", "x", ctype="text/javascript")
    site.add("/private/x.js", "x", host=CDN, ctype="text/javascript")
    site.add("/ok.js", "x", host=CDN, ctype="text/javascript")
    robots = {HOST: "User-agent: *\nDisallow: /secret\n", CDN: "User-agent: *\nDisallow: /private\n"}
    b = make_broker(site, primary=HOST, extra=(CDN,), robots=robots)
    assert isinstance(b.handle(U("/app.js"), resource_type="script"), Fulfill)
    assert isinstance(b.handle(U("/ok.js", CDN), resource_type="script"), Fulfill)
    for url in (U("/secret/a.js"), U("/private/x.js", CDN)):
        d = b.handle(url, resource_type="script")
        assert isinstance(d, Abort) and d.code == "ROBOTS_DISALLOWED"
    assert site.hits("/secret/a.js") == 0 and site.hits("/private/x.js", CDN) == 0


def test_robots_unreachable_for_an_extra_host_denies_everything_from_it(site):
    from app.brain.crawler.fetcher import load_robots
    site.add("/robots.txt", "boom", host=CDN, status=500, ctype="text/plain")
    site.add("/ok.js", "x", host=CDN, ctype="text/javascript")
    fetcher_site = site
    from tests.crawl_helpers import make_fetcher
    policy = load_robots(make_fetcher(fetcher_site), "https", CDN, [CDN])            # what the engine's per-origin loader does
    assert policy.deny_all
    b = make_broker(site, primary=HOST, extra=(CDN,))
    b.robots_for = lambda scheme, host: policy if host == CDN else load_robots(make_fetcher(site), scheme, host, [host])
    d = b.handle(U("/ok.js", CDN), resource_type="script")
    assert isinstance(d, Abort) and d.code == "ROBOTS_DISALLOWED" and site.hits("/ok.js", CDN) == 0


# ---- optional vs essential
def test_blocked_assets_are_recorded_with_essential_flags(site):
    b = make_broker(site, primary=HOST)
    for rtype in ("image", "font", "media", "stylesheet", "ping", "other"):
        b.handle(U("/x", "tracker.example"), resource_type=rtype)
    for rtype in ("script", "xhr", "fetch"):
        b.handle(U("/x", "tracker.example"), resource_type=rtype)
    assert [x.essential for x in b.blocked] == [False] * 6 + [True] * 3
    assert len(b.essential_blocked()) == 3 and b.main_document_blocked() is None
    b.handle(U("/doc", "tracker.example"), resource_type="document", is_main_document=True)
    assert b.main_document_blocked() is not None
    summary = b.summary()
    assert summary["blocked"] == 10 and summary["blocked_by_code"] == {"HOST_NOT_ALLOWED": 10}
    assert "?" not in b.blocked[0].url                                   # query strings (tokens) are never recorded


# ====================================================================== 3. engine integration
def test_rendering_is_disabled_by_default_and_the_fallback_is_a_deliberate_skip(site, knowledge_storage_dir):
    site.add("/", SHELL)
    browser = FakeBrowser()
    sid, outcome = run_with_browser(site, knowledge_storage_dir, browser, render_js=True)
    assert settings.CRAWL_JS_RENDERING_ENABLED is False
    assert browser.calls == [] and st(sid)["/"] == ("SKIPPED", RENDER_DISABLED)
    assert outcome.status == "COMPLETED" and outcome.stats["pages_failed"] == 0                  # a skip, not a failure


def test_rendering_needs_both_the_global_flag_and_the_source_opt_in(site, knowledge_storage_dir, rendering_on):
    site.add("/", SHELL)
    browser = FakeBrowser()
    sid, _ = run_with_browser(site, knowledge_storage_dir, browser, render_js=False)             # source did not opt in
    assert browser.calls == [] and st(sid)["/"] == ("SKIPPED", "EMPTY_PAGE")


def test_rendering_is_a_fallback_only_pages_with_text_are_never_rendered(site, knowledge_storage_dir, rendering_on):
    site.add("/", article("Plain", [LONG * 2]))
    browser = FakeBrowser()
    sid, _ = run_with_browser(site, knowledge_storage_dir, browser, render_js=True)
    assert browser.calls == [] and st(sid)["/"][0] == "INGESTED"


def test_an_empty_shell_is_rendered_ingested_and_chunked_with_governance_defaults(site, knowledge_storage_dir, rendering_on):
    site.add("/", SHELL)
    browser = FakeBrowser(html=rendered_html("Services", [LONG * 3]))
    sid, outcome = run_with_browser(site, knowledge_storage_dir, browser, render_js=True, inline=True)
    assert browser.calls == [U("/")] and outcome.status == "COMPLETED"
    assert st(sid)["/"] == ("INGESTED", None)
    assert outcome.stats["pages_rendered"] == 1 and outcome.stats["pages_failed"] == 0
    with SyncSessionLocal() as s:
        doc = s.execute(select(Document)).scalar_one()
        assert pages(sid)[U("/")].page_metadata["extraction_method"] == "playwright"
        assert s.execute(select(DocumentChunk)).scalars().all(), "readable chunks were created"
        # governance is unchanged: crawled content is PENDING / UNDETERMINED / PUBLIC_CRAWLED and never marketing-usable
        assert (doc.approval_status, doc.usage_permission, doc.provenance_class) == ("PENDING", "UNDETERMINED", "PUBLIC_CRAWLED")


def test_subrequests_go_through_the_broker_and_only_approved_hosts_reach_the_network(site, knowledge_storage_dir, rendering_on):
    site.add("/", SHELL)
    site.add("/app.js", "x", ctype="text/javascript")
    site.add("/lib.js", "x", host=CDN, ctype="text/javascript")
    site.add("/track.js", "x", host="tracker.example", ctype="text/javascript")
    browser = FakeBrowser(subrequests=[(U("/app.js"), "script"), (U("/lib.js", CDN), "script"),
                                       (U("/track.js", "tracker.example"), "script"), ("http://127.0.0.1/admin", "fetch"),
                                       (U("/pic.png", "tracker.example"), "image")])
    sid, outcome = run_with_browser(site, knowledge_storage_dir, browser, render_js=True, render_allowed_hosts=[CDN])
    hosts = {r["host"] for r in site.requests}
    assert hosts == {HOST, CDN}                                          # never the tracker, never loopback
    assert st(sid)["/"][0] == "INGESTED"                                 # optional/blocked assets did not fail a page with text
    assert outcome.stats["render_blocked_assets"] == 3


def test_extra_hosts_are_ignored_unless_reviewer_approved_in_the_job_options(site, knowledge_storage_dir, rendering_on):
    site.add("/", SHELL)
    site.add("/lib.js", "x", host=CDN, ctype="text/javascript")
    browser = FakeBrowser(subrequests=[(U("/lib.js", CDN), "script")])
    sid, _ = run_with_browser(site, knowledge_storage_dir, browser, render_js=True)              # no render_allowed_hosts
    assert site.hits("/lib.js", CDN) == 0


def test_per_origin_robots_for_extra_hosts_in_the_engine_fail_closed(site, knowledge_storage_dir, rendering_on):
    site.add("/", SHELL)
    site.add("/robots.txt", "User-agent: *\nDisallow: /nope\n", host=CDN, ctype="text/plain")
    site.add("/nope/a.js", "x", host=CDN, ctype="text/javascript")
    site.add("/fine.js", "x", host=CDN, ctype="text/javascript")
    site.add("/robots.txt", "err", host=API, status=503, ctype="text/plain")
    site.add("/data.json", "{}", host=API, ctype="application/json")
    browser = FakeBrowser(subrequests=[(U("/nope/a.js", CDN), "script"), (U("/fine.js", CDN), "script"),
                                       (U("/data.json", API), "fetch")])
    sid, outcome = run_with_browser(site, knowledge_storage_dir, browser, render_js=True, render_allowed_hosts=[CDN, API])
    assert site.hits("/nope/a.js", CDN) == 0 and site.hits("/fine.js", CDN) == 1
    assert site.hits("/data.json", API) == 0                              # robots.txt 503 => deny all (fail closed)
    assert site.hits("/robots.txt", CDN) == 1 and site.hits("/robots.txt", API) >= 1


@pytest.mark.parametrize("error,code", [
    (RenderError(RENDER_TIMEOUT, "slow"), RENDER_TIMEOUT), (RenderError(RENDER_CRASHED, "boom"), RENDER_CRASHED),
    (RenderError(RENDER_BUSY, "busy"), RENDER_BUSY), (RenderError(RENDERER_UNAVAILABLE, "down"), RENDERER_UNAVAILABLE),
    (RenderError(RENDER_BLOCKED, "blocked"), RENDER_BLOCKED), (RenderError(RENDER_BUDGET_EXCEEDED, "big"), RENDER_BUDGET_EXCEEDED),
    (RenderError(RENDER_FAILED, "meh"), RENDER_FAILED), (RuntimeError("renderer bug"), RENDER_FAILED),
])
def test_render_failures_fail_the_page_not_the_crawl_and_end_as_completed_with_errors(site, knowledge_storage_dir, rendering_on,
                                                                                     error, code):
    site.add("/", plain_page("Home", links=["/spa"]))
    site.add("/spa", SHELL)
    browser = FakeBrowser(raises=error)
    sid, outcome = run_with_browser(site, knowledge_storage_dir, browser, render_js=True, max_depth=1)
    assert st(sid)["/"][0] == "INGESTED" and st(sid)["/spa"] == ("FAILED", code)
    assert outcome.status == "COMPLETED_WITH_ERRORS" and outcome.stats["pages_failed"] == 1


def test_no_renderer_configured_is_renderer_unavailable(site, knowledge_storage_dir, rendering_on, monkeypatch):
    monkeypatch.setattr(settings, "CRAWL_RENDERER_WS_ENDPOINT", "")
    site.add("/", SHELL)
    sid, outcome = run_with_browser(site, knowledge_storage_dir, None, render_js=True)
    assert st(sid)["/"] == ("FAILED", RENDERER_UNAVAILABLE) and outcome.status == "COMPLETED_WITH_ERRORS"


def test_a_blocked_main_document_fails_with_render_blocked(site, knowledge_storage_dir, rendering_on):
    site.add("/", SHELL)
    site.add("/robots.txt", "User-agent: *\nDisallow: /\nAllow: /$\n", ctype="text/plain")        # the page itself is allowed

    class Redirecting(FakeBrowser):
        def render(self, request):
            self.calls.append(request.url)
            d = request.broker.handle("https://evil.example/", resource_type="document", is_main_document=True)
            assert isinstance(d, Abort)
            raise RenderError(RENDER_BLOCKED, f"The main document was blocked ({d.code}).")

    sid, outcome = run_with_browser(site, knowledge_storage_dir, Redirecting(), render_js=True)
    assert st(sid)["/"] == ("FAILED", RENDER_BLOCKED)


def test_empty_page_with_blocked_essential_resources_is_render_blocked_but_blocked_images_are_fine(site, knowledge_storage_dir,
                                                                                                   rendering_on):
    site.add("/", SHELL)
    site.add("/two", SHELL)
    empty = rendered_html("Empty", ["x"])
    scripts = FakeBrowser(html=empty, subrequests=[(U("/bundle.js", "tracker.example"), "script")])
    sid, _ = run_with_browser(site, knowledge_storage_dir, scripts, render_js=True)
    assert st(sid)["/"] == ("FAILED", RENDER_BLOCKED)
    images = FakeBrowser(html=empty, subrequests=[(U("/pic.png", "tracker.example"), "image")])
    sid2, _ = run_with_browser(site, knowledge_storage_dir, images, render_js=True, scope="product:img")
    assert st(sid2)["/"] == ("SKIPPED", "EMPTY_PAGE")                     # not a render failure: the page is simply empty


def test_the_rendered_page_cap_is_enforced_at_runtime_per_job(site, knowledge_storage_dir, rendering_on, monkeypatch):
    monkeypatch.setattr(settings, "CRAWL_RENDER_MAX_PAGES_PER_JOB", 2)
    site.add("/", plain_page("Home", links=["/a", "/b", "/c", "/d"]))
    # the home page has text, so it is not rendered; the four shells are
    for p in ("/a", "/b", "/c", "/d"):
        site.add(p, SHELL)
    browser = FakeBrowser()
    sid, outcome = run_with_browser(site, knowledge_storage_dir, browser, render_js=True, max_depth=1)
    assert len(browser.calls) == 2                                        # the cap, not the page count
    states = sorted(code for (status, code) in st(sid).values() if status == "FAILED")
    assert states == [RENDER_BUDGET_EXCEEDED] * 2
    assert outcome.status == "COMPLETED_WITH_ERRORS" and outcome.stats["pages_rendered"] == 2
    assert settings.CRAWL_RENDER_MAX_PAGES_PER_JOB == 2 and True


def test_default_per_job_cap_is_fifty():
    from app.core.config import Settings
    assert Settings(_env_file=None).CRAWL_RENDER_MAX_PAGES_PER_JOB == 50


def test_robots_blocked_pages_are_never_rendered(site, knowledge_storage_dir, rendering_on):
    site.add("/robots.txt", "User-agent: *\nDisallow: /spa\n", ctype="text/plain")
    site.add("/", plain_page("Home", links=["/spa"]))
    site.add("/spa", SHELL)
    browser = FakeBrowser()
    sid, _ = run_with_browser(site, knowledge_storage_dir, browser, render_js=True, max_depth=1)
    assert browser.calls == [] and st(sid)["/spa"] == ("BLOCKED", "ROBOTS_DISALLOWED") and site.hits("/spa") == 0


def test_links_found_in_the_rendered_dom_are_crawled(site, knowledge_storage_dir, rendering_on):
    site.add("/", SHELL)
    site.add("/about", plain_page("About"))
    browser = FakeBrowser(html=rendered_html("Home", [LONG * 2], links=["/about"]))
    sid, _ = run_with_browser(site, knowledge_storage_dir, browser, render_js=True, max_depth=1)
    assert st(sid)["/"][0] == "INGESTED" and st(sid)["/about"][0] == "INGESTED"


def test_conditional_get_is_skipped_for_render_sources_only(site, knowledge_storage_dir, rendering_on):
    site.add("/", article("Plain", [LONG * 2]), headers={"etag": '"v1"'})
    sid = make_source()
    eng = make_engine(site, knowledge_storage_dir, renderer=FakeBrowser())
    eng.run(make_job(sid, max_depth=0, render_js=False))
    eng.run(make_job(sid, max_depth=0, render_js=False))
    assert site.requests[-1]["headers"].get("if-none-match") == '"v1"'                           # normal sources: conditional GET
    sid2 = make_source(scope="product:render")
    eng2 = make_engine(site, knowledge_storage_dir, renderer=FakeBrowser())
    eng2.run(make_job(sid2, max_depth=0, render_js=True))
    eng2.run(make_job(sid2, max_depth=0, render_js=True))
    assert "if-none-match" not in site.requests[-1]["headers"]                                   # render sources: always a full GET


def test_crawl_options_carry_the_reviewer_approved_hosts():
    from app.brain.crawler.engine import CrawlOptions
    o = CrawlOptions.from_dict({"render_js": True, "render_allowed_hosts": ["cdn.a.example"], "bogus": 1})
    assert o.render_js and o.render_allowed_hosts == ["cdn.a.example"]
    assert CrawlOptions.from_dict({}).render_allowed_hosts == [] and CrawlOptions.from_dict({}).render_js is False


def test_rendering_settings_default_to_disabled_everywhere():
    from app.core.config import Settings
    s = Settings(_env_file=None)
    assert s.CRAWL_JS_RENDERING_ENABLED is False
    assert (s.CRAWL_RENDER_TIMEOUT_SECONDS, s.CRAWL_RENDER_MAX_SUBREQUESTS, s.CRAWL_RENDER_MAX_BYTES,
            s.CRAWL_RENDER_MAX_REDIRECTS, s.CRAWL_RENDER_MAX_PAGES_PER_JOB) == (30.0, 60, 15 * 1024 * 1024, 10, 50)


# ====================================================================== 4. the limiter
def test_limiter_reports_busy_when_the_cap_is_reached_and_releases_slots(monkeypatch):
    import sys, types
    from app.brain.crawler.renderer import RenderLimiter

    counters = {}

    class FakeRedis:
        @classmethod
        def from_url(cls, *_a, **_k):
            return cls()
        def incr(self, key): counters[key] = counters.get(key, 0) + 1; return counters[key]
        def decr(self, key): counters[key] -= 1
        def expire(self, *_a): return True

    monkeypatch.setitem(sys.modules, "redis", types.SimpleNamespace(Redis=FakeRedis))
    limiter = RenderLimiter(max_concurrent=2)
    with limiter.acquire():
        with limiter.acquire():
            with pytest.raises(RenderError) as exc:
                with limiter.acquire():
                    pass
            assert exc.value.code == RENDER_BUSY
    assert counters["evolutyz:render:slots"] == 0                          # every slot was released


def test_limiter_without_redis_is_renderer_unavailable(monkeypatch):
    from app.brain.crawler.renderer import RenderLimiter
    with pytest.raises(RenderError) as exc:
        with RenderLimiter(redis_url="redis://127.0.0.1:1/0").acquire():
            pass
    assert exc.value.code == RENDERER_UNAVAILABLE


# ====================================================================== 5. static guarantees (code and configuration)
def _source(path: Path) -> str:
    return path.read_text()


FORBIDDEN_IN_RENDER_CODE = [
    (r"expose_?network", "exposeNetwork would hand the browser the worker's network"),
    (r"no[-_]sandbox", "the Chromium sandbox must stay enabled"),
    (r"chromiumSandbox\s*:\s*false", "the Chromium sandbox must stay enabled"),
    (r"disable[-_]web[-_]security", "web security must stay enabled"),
    (r"ignore_https_errors\s*=\s*True|ignoreHTTPSErrors\s*:\s*true", "TLS errors must not be ignored"),
    (r"\.continue_\(|\.fallback\(", "route.continue would let the browser reach the network directly"),
    (r"--proxy-server", "the browser must not be given a proxy"),
]


def render_code_files():
    files = [BACKEND_ROOT / "app/brain/crawler/renderer.py", BACKEND_ROOT / "app/brain/crawler/engine.py",
             BACKEND_ROOT / "scripts/verify_renderer.py"]
    renderer_dir = REPO_ROOT / "renderer"
    if renderer_dir.exists():
        files += [p for p in renderer_dir.rglob("*") if p.is_file() and p.suffix in {".js", ".json", ".py", ".sh"}
                  and "node_modules" not in p.parts] + [p for p in renderer_dir.glob("Dockerfile")]
    return files


def code_only(path: Path) -> str:
    """Source with comments and docstrings removed, so prose that explains a forbidden option never trips the scan but
    real code and configuration always do."""
    text = path.read_text()
    if path.suffix == ".py":
        import ast, io, tokenize
        lines = text.splitlines()
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                body = node.body
                if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
                        and isinstance(body[0].value.value, str):
                    for n in range(body[0].lineno - 1, body[0].end_lineno):
                        lines[n] = ""
        kept = []
        for tok in tokenize.generate_tokens(io.StringIO("\n".join(lines) + "\n").readline):
            if tok.type != tokenize.COMMENT:
                kept.append(tok.string)
        return " ".join(kept)
    if path.suffix == ".js":
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        return re.sub(r"(^|\s)//[^\n]*", "", text)
    return "\n".join(re.sub(r"\s#.*$", "", l) for l in text.splitlines() if not l.lstrip().startswith("#"))


@pytest.mark.parametrize("pattern,why", FORBIDDEN_IN_RENDER_CODE)
def test_render_code_never_uses_dangerous_browser_options(pattern, why):
    for path in render_code_files():
        hits = re.findall(pattern, code_only(path), re.IGNORECASE)
        assert not hits, f"{path.relative_to(REPO_ROOT)} uses a forbidden option ({why}): {hits[:2]}"


def test_the_static_scan_really_detects_forbidden_code(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text('"""never use expose_network"""\nx = browser.connect(ws, expose_network="*")\n')
    assert re.search(r"expose_?network", code_only(bad)), "real code must be caught"
    ok = tmp_path / "ok.py"
    ok.write_text('"""We never use expose_network or --no-sandbox."""\n# no-sandbox is forbidden\nx = 1\n')
    assert not re.search(r"expose_?network|no[-_]sandbox", code_only(ok)), "prose must not be flagged"


def test_websocket_routing_is_registered_before_any_page_is_created():
    source = _source(BACKEND_ROOT / "app/brain/crawler/renderer.py")
    body = source[source.index("class PlaywrightRenderer"):]
    assert "route_web_socket" in body and "new_page()" in body
    assert body.index("route_web_socket") < body.index("new_page()"), "WebSocket routing must exist before the first page"
    assert body.index("context.route(") < body.index("new_page()"), "request routing must exist before the first page"
    assert "service_workers=\"block\"" in body and "accept_downloads=False" in body


def test_compose_isolates_the_renderer_when_it_is_defined():
    import yaml
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    if "renderer" not in compose["services"]:
        pytest.skip("renderer service not defined yet")
    renderer, networks = compose["services"]["renderer"], compose["networks"]
    assert renderer.get("networks") == ["render-net"] or list(renderer.get("networks", {})) == ["render-net"]
    assert networks["render-net"].get("internal") is True
    assert "ports" not in renderer and "expose_network" not in str(renderer)
    assert "evolutyz-network" not in (renderer.get("networks") or [])
    worker_nets = compose["services"]["celery_worker"]["networks"]
    assert set(worker_nets) == {"evolutyz-network", "render-net"}
    for name in ("backend", "celery_beat", "postgres", "redis", "db_provision", "migrate", "frontend"):
        assert "render-net" not in (compose["services"][name].get("networks") or []), name
    assert not any(k in str(renderer) for k in ("DATABASE_URL", "PASSWORD", "SECRET", "API_KEY", "REDIS_URL", "MIGRATION"))
    # the dual-homed worker must never route between its networks (a forwarding worker would be a bridge into the internal network)
    assert "net.ipv4.ip_forward=0" in compose["services"]["celery_worker"]["sysctls"]
    assert "net.ipv4.ip_forward=0" in renderer["sysctls"]
    assert renderer.get("read_only") is True and renderer.get("cap_drop") == ["ALL"]
    assert renderer["cap_add"] == ["SYS_CHROOT"] and "no-new-privileges:true" in renderer["security_opt"]
    assert any(o.startswith("seccomp:./renderer/seccomp-chromium.json") for o in renderer["security_opt"])
    assert "privileged" not in renderer and renderer.get("user") not in (None, "root", "0")


# ====================================================================== 6. the renderer image: pinned, minimal, sandboxed
SECCOMP_SHA256 = "cc3e61cabda6bbc1e53e54d27ba4d55a9d3be829b6dd1a596f4a7b31b1cc7849"   # Playwright v1.60.0 utils/docker/seccomp_profile.json
PLAYWRIGHT_VERSION = "1.60.0"


def test_playwright_client_and_server_versions_are_pinned_identically():
    import json
    req = (BACKEND_ROOT / "requirements.txt").read_text()
    assert re.search(rf"^playwright=={re.escape(PLAYWRIGHT_VERSION)}\s*$", req, re.MULTILINE), "worker client must be pinned exactly"
    pkg = json.loads((REPO_ROOT / "renderer/package.json").read_text())
    assert pkg["dependencies"] == {"playwright": PLAYWRIGHT_VERSION}
    lock = json.loads((REPO_ROOT / "renderer/package-lock.json").read_text())["packages"]
    assert lock["node_modules/playwright"]["version"] == lock["node_modules/playwright-core"]["version"] == PLAYWRIGHT_VERSION
    dockerfile = (REPO_ROOT / "renderer/Dockerfile").read_text()
    assert f"playwright:v{PLAYWRIGHT_VERSION}-noble@sha256:" in dockerfile, "the browser image must be pinned by version AND digest"
    assert re.search(r"@sha256:[0-9a-f]{64}", dockerfile)
    assert f"'{PLAYWRIGHT_VERSION}'" in dockerfile                      # the build fails if npm resolved another version


def test_the_vendored_seccomp_profile_is_unmodified_and_narrow():
    import hashlib, json
    raw = (REPO_ROOT / "renderer/seccomp-chromium.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == SECCOMP_SHA256, "the profile must stay byte-identical to Playwright's official one"
    profile = json.loads(raw)
    assert profile["defaultAction"] == "SCMP_ACT_ERRNO"                  # deny by default
    allowed = {n for r in profile["syscalls"] if r["action"] == "SCMP_ACT_ALLOW" and not r.get("includes", {}).get("caps")
               for n in r["names"]}
    assert {"clone", "unshare", "setns"} <= allowed                      # what the Chromium sandbox needs
    for dangerous in ("mount", "umount2", "reboot", "kexec_load", "init_module", "delete_module", "swapon", "pivot_root",
                      "open_by_handle_at", "perf_event_open", "bpf", "keyctl", "add_key", "request_key"):
        unconditional = [r for r in profile["syscalls"] if dangerous in r["names"] and r["action"] == "SCMP_ACT_ALLOW"
                         and not r.get("includes", {}).get("caps") and not r.get("args")]
        assert not unconditional, f"{dangerous} must not be allowed unconditionally"


def test_renderer_server_keeps_the_sandbox_on_and_pins_launch_options():
    js = code_only(REPO_ROOT / "renderer/server.js")
    assert re.search(r"chromiumSandbox\s*:\s*true", js)
    assert "--host-resolver-rules=MAP * ~NOTFOUND" in js
    assert "headless: true" in js and "wsPath: WS_PATH" in js


def test_renderer_dockerfile_runs_as_non_root_without_secrets_or_exposed_ports():
    dockerfile = code_only(REPO_ROOT / "renderer/Dockerfile")
    assert re.search(r"^USER pwuser$", dockerfile, re.MULTILINE)
    assert "EXPOSE" not in dockerfile and "ENV" in dockerfile
    assert not re.search(r"(PASSWORD|SECRET|TOKEN|API_KEY)", dockerfile, re.IGNORECASE)


def test_worker_dockerfile_installs_no_browser():
    dockerfile = (BACKEND_ROOT / "Dockerfile").read_text()
    assert "playwright install" not in dockerfile and "chromium" not in dockerfile.lower()
