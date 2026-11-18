"""SafeFetcher (SSRF-safe, pinned, size-capped, retrying, rate-limited) and robots.txt handling."""
import gzip

import httpx
import pytest

from app.brain.crawler.fetcher import FetchError, SafeFetcher, load_robots, parse_retry_after
from app.core.config import settings
from tests.crawl_helpers import HOST, PUBLIC_IP, FakeClock, FakeSite, make_fetcher


def site_with_page(path="/p", body="<html><body>hello</body></html>"):
    return FakeSite().add(path, body)


# ------------------------------------------------------------------ basics
def test_fetch_pins_connection_to_validated_ip_and_identifies_itself():
    site = site_with_page()
    res = make_fetcher(site).fetch(f"https://{HOST}/p")
    assert res.status_code == 200 and res.content_type == "text/html" and b"hello" in res.body
    req = site.requests[0]
    assert req["ip"] == PUBLIC_IP and req["host"] == HOST          # connects to the IP we validated, Host = real name
    assert req["headers"]["user-agent"] == settings.CRAWL_USER_AGENT
    assert "EvolutyzBrainBot" in req["headers"]["user-agent"] and "@" not in req["headers"]["user-agent"]


def test_explicit_port_is_kept_in_host_header(monkeypatch):
    monkeypatch.setattr(settings, "CRAWL_ALLOWED_PORTS", [80, 443, 8080])
    site = FakeSite().add("/p", "x")
    make_fetcher(site).fetch(f"http://{HOST}:8080/p")
    assert site.requests[0]["host"] == f"{HOST}:8080"


def test_cookies_are_never_persisted_between_requests():
    site = FakeSite().add("/a", httpx.Response(200, text="x", headers={"set-cookie": "sid=secret", "content-type": "text/html"}))
    site.add("/b", "y")
    f = make_fetcher(site)
    f.fetch(f"https://{HOST}/a")
    f.fetch(f"https://{HOST}/b")
    assert "cookie" not in site.requests[1]["headers"]


# ------------------------------------------------------------------ SSRF at fetch time
@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://localhost/", "http://[::1]/", "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.5/", "http://2130706433/", "file:///etc/passwd", "ftp://example.com/", "http://user:pw@example.com/",
])
def test_blocked_targets_never_reach_the_network(url):
    site = FakeSite()
    with pytest.raises(FetchError):
        make_fetcher(site).fetch(url)
    assert site.requests == []


def test_hostname_resolving_to_private_address_is_blocked():
    site = FakeSite().add("/", "secret", host="intranet.example")
    site.dns["intranet.example"] = ["10.0.0.7"]
    with pytest.raises(FetchError) as exc:
        make_fetcher(site).fetch("https://intranet.example/")
    assert exc.value.code == "SSRF_BLOCKED" and site.requests == []


def test_mixed_dns_answer_is_blocked():
    site = FakeSite().add("/", "x", host="mixed.example")
    site.dns["mixed.example"] = [PUBLIC_IP, "127.0.0.1"]
    with pytest.raises(FetchError) as exc:
        make_fetcher(site).fetch("https://mixed.example/")
    assert exc.value.code == "SSRF_BLOCKED"


def test_dns_rebinding_cannot_swap_the_address_after_validation():
    """The second DNS answer is private, but we only ever resolve once per hop and connect to the validated IP."""
    answers = iter([[PUBLIC_IP], ["127.0.0.1"]])
    site = FakeSite().add("/", "ok")
    site.dns[HOST] = [PUBLIC_IP]
    site.resolver = lambda host, port: next(answers)
    f = SafeFetcher(transport=site.transport, resolver=site.resolver, sleep=lambda s: None, default_interval=0)
    f.fetch(f"https://{HOST}/")
    assert site.requests[0]["ip"] == PUBLIC_IP


def test_redirect_to_internal_address_is_blocked():
    site = FakeSite().add("/go", httpx.Response(302, headers={"location": "http://169.254.169.254/latest"}))
    with pytest.raises(FetchError) as exc:
        make_fetcher(site).fetch(f"http://{HOST}/go")
    assert exc.value.code == "SSRF_BLOCKED" and len(site.requests) == 1


def test_redirect_to_hostname_that_resolves_privately_is_blocked():
    site = FakeSite().add("/go", httpx.Response(301, headers={"location": "https://evil.example/x"}))
    site.dns["evil.example"] = ["192.168.0.10"]
    with pytest.raises(FetchError) as exc:
        make_fetcher(site).fetch(f"https://{HOST}/go")
    assert exc.value.code == "SSRF_BLOCKED"


def test_redirect_off_approved_domain_is_blocked_when_hosts_are_restricted():
    site = FakeSite().add("/go", httpx.Response(302, headers={"location": "https://other.example/x"}))
    site.host("other.example").add("/x", "elsewhere", host="other.example")
    with pytest.raises(FetchError) as exc:
        make_fetcher(site).fetch(f"https://{HOST}/go", allowed_hosts=[HOST])
    assert exc.value.code == "REDIRECT_OFF_DOMAIN"
    assert all(r["host"] != "other.example" for r in site.requests)


def test_same_domain_redirects_are_followed_and_recorded():
    site = FakeSite().add("/old", httpx.Response(301, headers={"location": "/new"})).add("/new", "final")
    res = make_fetcher(site).fetch(f"https://{HOST}/old", allowed_hosts=[HOST])
    assert res.final_url == f"https://{HOST}/new" and res.redirects == [f"https://{HOST}/new"] and b"final" in res.body


def test_redirect_limit_loops_and_downgrade():
    site = FakeSite().add("/a", httpx.Response(302, headers={"location": "/b"})).add("/b", httpx.Response(302, headers={"location": "/a"}))
    with pytest.raises(FetchError) as exc:
        make_fetcher(site).fetch(f"https://{HOST}/a")
    assert exc.value.code == "TOO_MANY_REDIRECTS"
    site.add("/dn", httpx.Response(302, headers={"location": f"http://{HOST}/x"}))
    with pytest.raises(FetchError) as exc:
        make_fetcher(site).fetch(f"https://{HOST}/dn")
    assert exc.value.code == "REDIRECT_DOWNGRADE"
    site.add("/nolocation", httpx.Response(302))
    with pytest.raises(FetchError) as exc:
        make_fetcher(site).fetch(f"https://{HOST}/nolocation")
    assert exc.value.code == "BAD_REDIRECT"


def test_restricted_platforms_and_search_engines_are_never_fetched():
    site = FakeSite()
    site.host("www.linkedin.com").add("/company/evolutyz-corp/", "x", host="www.linkedin.com")
    site.host("www.google.com").add("/search", "x", host="www.google.com")
    for url, code in (("https://www.linkedin.com/company/evolutyz-corp/", "APPROVED_ACCESS_ONLY"),
                      ("https://www.google.com/search?q=evolutyz", "SEARCH_ENGINE_RESULTS")):
        with pytest.raises(FetchError) as exc:
            make_fetcher(site).fetch(url)
        assert exc.value.code == code
    assert site.requests == []


# ------------------------------------------------------------------ response size / content
def test_oversized_responses_are_rejected_by_header_and_while_streaming():
    big = b"x" * 5000
    site = FakeSite().add("/declared", httpx.Response(200, content=big, headers={"content-length": "5000", "content-type": "text/html"}))
    with pytest.raises(FetchError) as exc:
        make_fetcher(site, max_bytes=1000).fetch(f"https://{HOST}/declared")
    assert exc.value.code == "RESPONSE_TOO_LARGE"

    def streaming(request):   # no content-length: must be cut off while reading
        return httpx.Response(200, content=iter([b"y" * 400] * 20), headers={"content-type": "text/html"})

    site.add("/stream", streaming)
    with pytest.raises(FetchError) as exc:
        make_fetcher(site, max_bytes=1000).fetch(f"https://{HOST}/stream")
    assert exc.value.code == "RESPONSE_TOO_LARGE"


def test_compression_bomb_is_bounded_by_decoded_size():
    bomb = gzip.compress(b"a" * 2_000_000)       # tiny on the wire, huge when decoded
    site = FakeSite().add("/bomb", httpx.Response(200, content=bomb, headers={"content-encoding": "gzip", "content-type": "text/html"}))
    with pytest.raises(FetchError) as exc:
        make_fetcher(site, max_bytes=100_000).fetch(f"https://{HOST}/bomb")
    assert exc.value.code == "RESPONSE_TOO_LARGE"


# ------------------------------------------------------------------ timeouts / retries / backoff
def test_timeouts_are_retried_with_exponential_backoff_then_reported():
    calls = []

    def slow(request):
        calls.append(1)
        raise httpx.ReadTimeout("slow", request=request)

    clock = FakeClock()
    site = FakeSite().add("/slow", slow)
    with pytest.raises(FetchError) as exc:
        make_fetcher(site, clock, max_retries=2, backoff_base=1.0).fetch(f"https://{HOST}/slow")
    assert exc.value.code == "TIMEOUT" and len(calls) == 3
    assert clock.sleeps == [1.0, 2.0]                                   # 1s then 2s


def test_connection_errors_retry_and_can_recover():
    state = {"n": 0}

    def flaky(request):
        state["n"] += 1
        if state["n"] < 3:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, text="ok", headers={"content-type": "text/html"})

    site = FakeSite().add("/flaky", flaky)
    assert make_fetcher(site, max_retries=3).fetch(f"https://{HOST}/flaky").body == b"ok"
    assert state["n"] == 3


def test_server_errors_retry_then_surface_but_client_errors_do_not_retry():
    n5 = {"n": 0}

    def boom(request):
        n5["n"] += 1
        return httpx.Response(503, text="down")

    site = FakeSite().add("/down", boom).add("/missing", httpx.Response(404, text="nope"))
    with pytest.raises(FetchError) as exc:
        make_fetcher(site, max_retries=2).fetch(f"https://{HOST}/down")
    assert exc.value.code == "HTTP_503" and n5["n"] == 3
    res = make_fetcher(site).fetch(f"https://{HOST}/missing")           # 4xx is returned for the caller to interpret
    assert res.status_code == 404 and site.hits("/missing") == 1


# ------------------------------------------------------------------ HTTP 429 / rate limiting
def test_http_429_honours_retry_after_then_succeeds():
    state = {"n": 0}

    def limited(request):
        state["n"] += 1
        if state["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "7"})
        return httpx.Response(200, text="ok", headers={"content-type": "text/html"})

    clock = FakeClock()
    site = FakeSite().add("/r", limited)
    res = make_fetcher(site, clock).fetch(f"https://{HOST}/r")
    assert res.body == b"ok" and 7.0 in clock.sleeps


def test_http_429_with_excessive_retry_after_gives_up_immediately():
    site = FakeSite().add("/r", httpx.Response(429, headers={"retry-after": "3600"}))
    clock = FakeClock()
    with pytest.raises(FetchError) as exc:
        make_fetcher(site, clock).fetch(f"https://{HOST}/r")
    assert exc.value.code == "RATE_LIMITED" and exc.value.status_code == 429 and clock.sleeps == []


def test_http_429_exhausts_retries():
    site = FakeSite().add("/r", httpx.Response(429))
    with pytest.raises(FetchError) as exc:
        make_fetcher(site, max_retries=2).fetch(f"https://{HOST}/r")
    assert exc.value.code == "RATE_LIMITED" and site.hits("/r") == 3


def test_requests_to_one_host_are_rate_limited_and_hosts_are_independent():
    site = FakeSite().add("/a", "x").add("/b", "y").add("/c", "z", host="other.example")
    clock = FakeClock()
    f = make_fetcher(site, clock, default_interval=2.0)
    f.fetch(f"https://{HOST}/a")
    f.fetch(f"https://{HOST}/b")
    assert clock.sleeps == [2.0]                                        # second request waited the full interval
    f.fetch("https://other.example/c")
    assert clock.sleeps == [2.0]                                        # a different host is not throttled
    f.host_interval[HOST] = 5.0                                         # e.g. robots Crawl-delay
    f.fetch(f"https://{HOST}/a")
    assert clock.sleeps[-1] == 5.0


def test_parse_retry_after():
    assert parse_retry_after("12") == 12.0 and parse_retry_after(None) is None and parse_retry_after("garbage") is None
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 0.0


# ------------------------------------------------------------------ robots.txt
ROBOTS = """User-agent: *
Disallow: /private/
Disallow: /*.json$
Allow: /private/public-note
Crawl-delay: 3
Sitemap: https://www.testco.example/sitemap_index.xml

User-agent: EvolutyzBrainBot
Disallow: /bot-only-block/
"""


def test_robots_allow_and_disallow_rules_use_our_user_agent_group():
    site = FakeSite().add("/robots.txt", ROBOTS, ctype="text/plain")
    pol = load_robots(make_fetcher(site), "https", HOST, [HOST])
    assert pol.allowed(f"https://{HOST}/anything") is True
    assert pol.allowed(f"https://{HOST}/bot-only-block/x") is False         # our specific group applies
    assert pol.allowed(f"https://{HOST}/private/x") is True                 # the '*' group is ignored when ours exists
    assert pol.sitemaps == ["https://www.testco.example/sitemap_index.xml"]


def test_robots_wildcard_group_and_crawl_delay_and_sitemaps():
    robots = ROBOTS.split("User-agent: EvolutyzBrainBot")[0]
    site = FakeSite().add("/robots.txt", robots, ctype="text/plain")
    pol = load_robots(make_fetcher(site), "https", HOST, [HOST])
    assert pol.allowed(f"https://{HOST}/blog") is True
    assert pol.allowed(f"https://{HOST}/private/secret") is False
    assert pol.allowed(f"https://{HOST}/private/public-note") is True
    assert pol.crawl_delay == 3.0 and pol.sitemaps


def test_robots_disallow_all():
    site = FakeSite().add("/robots.txt", "User-agent: *\nDisallow: /\n", ctype="text/plain")
    pol = load_robots(make_fetcher(site), "https", HOST, [HOST])
    assert not pol.allowed(f"https://{HOST}/") and not pol.allowed(f"https://{HOST}/anything")


@pytest.mark.parametrize("status,allowed", [(404, True), (410, True), (400, True), (401, False), (403, False)])
def test_robots_status_handling(status, allowed):
    site = FakeSite().add("/robots.txt", httpx.Response(status, text="x"))
    pol = load_robots(make_fetcher(site), "https", HOST, [HOST])
    assert pol.allowed(f"https://{HOST}/page") is allowed                     # 401/403 = access restriction = deny


def test_robots_server_error_or_unreachable_means_deny_for_this_crawl():
    site = FakeSite().add("/robots.txt", httpx.Response(500, text="oops"))
    assert not load_robots(make_fetcher(site, max_retries=0), "https", HOST, [HOST]).allowed(f"https://{HOST}/")

    def timeout(request):
        raise httpx.ConnectTimeout("t", request=request)

    site2 = FakeSite().add("/robots.txt", timeout)
    pol = load_robots(make_fetcher(site2, max_retries=0), "https", HOST, [HOST])
    assert pol.deny_all and "suspended" in pol.note


def test_robots_blank_file_allows_everything():
    site = FakeSite().add("/robots.txt", "", ctype="text/plain")
    assert load_robots(make_fetcher(site), "https", HOST, [HOST]).allowed(f"https://{HOST}/x")


# ------------------------------------------------------------------ RFC 9309 matching (stdlib robotparser is not enough)
def test_robots_longest_match_wins_and_allow_wins_ties():
    from app.brain.crawler.robots import parse_robots

    r = parse_robots("User-agent: *\nDisallow: /private/\nAllow: /private/public-note\nDisallow: /a\nAllow: /a\n")
    tok = "EvolutyzBrainBot"
    assert r.allowed("https://x.com/private/secret", tok) is False
    assert r.allowed("https://x.com/private/public-note", tok) is True      # more specific Allow beats Disallow
    assert r.allowed("https://x.com/a/b", tok) is True                      # equal length: Allow wins


@pytest.mark.parametrize("path,allowed", [
    ("/data.json", False), ("/data.json?x=1", True), ("/a/b/data.json", False),     # '$' anchors the end
    ("/tmp/x", False), ("/tmpfile", False), ("/public/tmp/x", True),
    ("/search?q=1", False), ("/ok", True), ("/", True),
])
def test_robots_wildcards_and_anchors(path, allowed):
    from app.brain.crawler.robots import parse_robots

    r = parse_robots("User-agent: *\nDisallow: /*.json$\nDisallow: /tmp\nDisallow: /search?\n")
    assert r.allowed("https://x.com" + path, "EvolutyzBrainBot") is allowed


def test_robots_groups_comments_case_and_multiple_agents():
    from app.brain.crawler.robots import parse_robots

    txt = """# comment
USER-AGENT: otherbot
User-agent: evolutyzbrainbot
Disallow: /only-us   # trailing comment

User-agent: *
Disallow: /everyone
Crawl-delay: 4
"""
    r = parse_robots(txt)
    tok = "EvolutyzBrainBot"
    assert r.allowed("https://x.com/only-us", tok) is False and r.allowed("https://x.com/everyone", tok) is True
    assert r.allowed("https://x.com/everyone", "SomeoneElse") is False
    assert r.crawl_delay("SomeoneElse") == 4.0 and r.crawl_delay(tok) is None
    assert parse_robots("User-agent: *\nDisallow:\n").allowed("https://x.com/anything", tok) is True   # empty = allow all
    assert parse_robots("garbage without colons\n\x00\x01").allowed("https://x.com/x", tok) is True
