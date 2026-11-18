"""URL validation, SSRF protection, normalisation and exclusion rules (pure unit tests)."""
import ipaddress

import pytest

from app.brain.crawler.url_policy import (
    UrlNotAllowed, excluded_reason, host_matches_domain, is_public_ip, is_restricted_domain,
    is_search_engine_results, normalize_url, resolve_public, same_site, validate_url_syntax,
)


# ------------------------------------------------------------------ public URL validation
@pytest.mark.parametrize("url", [
    "https://www.evolutyz.com/", "http://blogs.example.org/post/1", "https://example.com/a?b=1",
    "https://sub.domain.example.co.uk/path/", "https://93.184.216.34/",
])
def test_public_urls_pass_syntax_validation(url):
    assert validate_url_syntax(url).host


@pytest.mark.parametrize("url,code", [
    ("file:///etc/passwd", "UNSUPPORTED_SCHEME"), ("ftp://example.com/x", "UNSUPPORTED_SCHEME"),
    ("javascript:alert(1)", "UNSUPPORTED_SCHEME"), ("data:text/html,<b>x</b>", "UNSUPPORTED_SCHEME"),
    ("gopher://example.com/", "UNSUPPORTED_SCHEME"), ("//example.com/x", "UNSUPPORTED_SCHEME"),
    ("/etc/passwd", "UNSUPPORTED_SCHEME"), ("C:\\Windows\\system32", "UNSUPPORTED_SCHEME"),
    ("https://user:pw@example.com/", "CREDENTIALS_IN_URL"), ("https://example.com@evil.com/", "CREDENTIALS_IN_URL"),
    ("https://example.com:8443/", "PORT_NOT_ALLOWED"), ("http://example.com:22/", "PORT_NOT_ALLOWED"),
    ("", "INVALID_URL"), ("   ", "INVALID_URL"), ("http://", "INVALID_URL"), ("https://exa mple.com/", "INVALID_URL"),
    ("https://example.com/\x00", "INVALID_URL"), ("https://example.com/" + "a" * 3000, "INVALID_URL"),
])
def test_invalid_urls_rejected(url, code):
    with pytest.raises(UrlNotAllowed) as exc:
        validate_url_syntax(url)
    assert exc.value.code == code


# ------------------------------------------------------------------ SSRF: literals and hostnames
@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://127.1.2.3/", "http://localhost/", "http://LOCALHOST./", "http://foo.localhost/",
    "http://[::1]/", "http://0.0.0.0/", "http://10.0.0.1/", "http://172.16.5.5/", "http://192.168.1.1/",
    "http://169.254.169.254/latest/meta-data/", "http://[fe80::1]/", "http://[fc00::1]/", "http://100.64.0.1/",
    "http://224.0.0.1/", "http://[ff02::1]/", "http://192.0.2.1/", "http://255.255.255.255/",
    "http://[::ffff:127.0.0.1]/", "http://[::ffff:10.0.0.1]/", "http://metadata.google.internal/",
    "http://db.internal/", "http://printer.local/", "http://router.lan/", "http://x.corp/", "http://x.home/",
    "http://2130706433/", "http://0x7f000001/", "http://0x7f.0.0.1/", "http://017700000001/", "http://127.1/",
    "https://[2002:7f00:1::]/",   # 6to4 wrapping 127.0.0.1
])
def test_ssrf_targets_blocked(url):
    with pytest.raises(UrlNotAllowed) as exc:
        validate_url_syntax(url)
    assert exc.value.code == "SSRF_BLOCKED"


@pytest.mark.parametrize("addr,public", [
    ("93.184.216.34", True), ("8.8.8.8", True), ("2606:2800:220:1:248:1893:25c8:1946", True),
    ("10.0.0.1", False), ("127.0.0.1", False), ("169.254.169.254", False), ("100.64.0.1", False),
    ("224.0.0.1", False),            # multicast: ipaddress.is_global is True here, so it must be blocked explicitly
    ("0.0.0.0", False), ("192.0.2.1", False), ("::1", False), ("fe80::1", False), ("fc00::1", False),
    ("::ffff:127.0.0.1", False), ("::ffff:8.8.8.8", True), ("ff02::1", False), ("::", False),
])
def test_is_public_ip(addr, public):
    assert is_public_ip(ipaddress.ip_address(addr)) is public


def test_resolution_requires_every_address_to_be_public():
    ok = lambda h, p: ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]  # noqa: E731
    assert resolve_public("example.com", 443, ok) == ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]
    for bad in (["10.0.0.5"], ["93.184.216.34", "10.0.0.5"], ["127.0.0.1"], ["169.254.169.254"], ["::1"], []):
        with pytest.raises(UrlNotAllowed):          # a single private answer in a mixed response is hostile
            resolve_public("evil.example", 443, lambda h, p, b=bad: b)


def test_dns_failure_is_reported():
    def boom(host, port):
        raise UrlNotAllowed("DNS_FAILURE", "nope")

    with pytest.raises(UrlNotAllowed) as exc:
        resolve_public("nonexistent.example", 443, boom)
    assert exc.value.code == "DNS_FAILURE"


def test_ip_literals_skip_the_resolver():
    def must_not_be_called(host, port):
        raise AssertionError("resolver used for an IP literal")

    assert resolve_public("93.184.216.34", 443, must_not_be_called) == ["93.184.216.34"]
    with pytest.raises(UrlNotAllowed):
        resolve_public("10.1.1.1", 443, must_not_be_called)


# ------------------------------------------------------------------ domains
def test_domain_matching_is_exact_host_not_registrable_domain():
    assert host_matches_domain("www.evolutyz.com", "evolutyz.com")
    assert host_matches_domain("EVOLUTYZ.com", "www.evolutyz.com")
    assert not host_matches_domain("blogs.evolutyz.com", "www.evolutyz.com")   # a different site
    assert not host_matches_domain("evolutyz.com.evil.com", "evolutyz.com")
    assert not host_matches_domain("evil-evolutyz.com", "evolutyz.com")
    assert same_site("https://www.evolutyz.com/a", "evolutyz.com")
    assert not same_site("https://other.com/a", "evolutyz.com")


@pytest.mark.parametrize("host,restricted", [
    ("www.linkedin.com", True), ("linkedin.com", True), ("uk.linkedin.com", True), ("x.com", True),
    ("www.facebook.com", True), ("evolutyz.com", False), ("notlinkedin.com", False), ("linkedin.com.evil.com", False),
])
def test_restricted_platforms(host, restricted):
    assert is_restricted_domain(host) is restricted


@pytest.mark.parametrize("url,expected", [
    ("https://www.google.com/search?q=evolutyz", True), ("https://google.co.in/search?q=x", True),
    ("https://www.bing.com/search?q=x", True), ("https://duckduckgo.com/?q=x", True),
    ("https://www.google.com/maps", False), ("https://example.com/search", False), ("https://example.com/?q=x", False),
])
def test_search_engine_result_pages_detected(url, expected):
    assert is_search_engine_results(url) is expected


# ------------------------------------------------------------------ normalisation / duplicates
def test_normalisation_collapses_duplicate_urls():
    forms = [
        "https://WWW.Example.com/a/b?x=1&y=2", "https://www.example.com:443/a/b?y=2&x=1#section",
        "https://www.example.com//a///b?utm_source=news&y=2&x=1&fbclid=abc", "HTTPS://www.example.com/a/b?gclid=1&x=1&y=2",
    ]
    assert len({normalize_url(u) for u in forms}) == 1
    assert normalize_url("../x", "https://a.com/b/c/") == "https://a.com/b/x"
    assert normalize_url("/p", "https://a.com") == "https://a.com/p"
    assert normalize_url("https://a.com") == "https://a.com/"


# ------------------------------------------------------------------ exclusions
@pytest.mark.parametrize("url,reason", [
    ("https://a.com/login", "EXCLUDED_PATH"), ("https://a.com/en/sign-in", "EXCLUDED_PATH"),
    ("https://a.com/my-account/orders", "EXCLUDED_PATH"), ("https://a.com/wp-admin/post.php", "EXCLUDED_PATH"),
    ("https://a.com/admin", "EXCLUDED_PATH"), ("https://a.com/cart", "EXCLUDED_PATH"),
    ("https://a.com/search", "EXCLUDED_PATH"), ("https://a.com/feed/", "EXCLUDED_PATH"),
    ("https://a.com/blog/page/2/", "PAGINATION"), ("https://a.com/blog/page/10", "PAGINATION"),
    ("https://a.com/blog/?paged=3", "SEARCH_OR_PAGINATION_QUERY"), ("https://a.com/?s=term", "SEARCH_OR_PAGINATION_QUERY"),
    ("https://a.com/x?page=2", "SEARCH_OR_PAGINATION_QUERY"), ("https://a.com/x?q=ai&sort=1", "SEARCH_OR_PAGINATION_QUERY"),
    ("https://a.com/logo.png", "EXCLUDED_FILE_TYPE"), ("https://a.com/brochure.pdf", "EXCLUDED_FILE_TYPE"),
    ("https://a.com/app.js", "EXCLUDED_FILE_TYPE"),
])
def test_unnecessary_urls_excluded(url, reason):
    assert excluded_reason(url) == reason


@pytest.mark.parametrize("url", [
    "https://a.com/", "https://a.com/services/data-ai-engineering", "https://a.com/our-story/", "https://a.com/our-work",
    "https://a.com/blog/2024/my-post/", "https://a.com/products?id=5",
    "https://a.com/accounting-services",     # segment match is whole-segment: 'account' != 'accounting-services'
])
def test_content_urls_not_excluded(url):
    assert excluded_reason(url) is None


def test_configured_allowed_and_excluded_paths():
    assert excluded_reason("https://a.com/blog/x", allowed_paths=["/blog"]) is None
    assert excluded_reason("https://a.com/blog", allowed_paths=["/blog"]) is None
    assert excluded_reason("https://a.com/about", allowed_paths=["/blog"]) == "NOT_IN_ALLOWED_PATHS"
    assert excluded_reason("https://a.com/blogger", allowed_paths=["/blog"]) == "NOT_IN_ALLOWED_PATHS"  # not a prefix of a segment
    assert excluded_reason("https://a.com/blog/drafts/x", excluded_paths=["/blog/drafts"]) == "EXCLUDED_BY_CONFIG"
    assert excluded_reason("https://a.com/tag/ai", excluded_paths=["/tag/*"]) == "EXCLUDED_BY_CONFIG"
    assert excluded_reason("https://a.com/news/2020/x", excluded_paths=["/news/20*"]) == "EXCLUDED_BY_CONFIG"
    assert excluded_reason("https://a.com/blog/x", allowed_paths=["/blog"], excluded_paths=["/blog/x"]) == "EXCLUDED_BY_CONFIG"
