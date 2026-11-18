"""Sitemap, sitemap-index, gzip and RSS/Atom discovery (including hostile/malformed XML)."""
import gzip

import httpx
import pytest

from app.brain.crawler.discovery import discover_feeds, discover_sitemaps, parse_feed, parse_sitemap
from app.core.config import settings
from tests.crawl_helpers import HOST, FakeSite, make_fetcher

NS = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'


def urlset(*urls, lastmod=None):
    items = "".join(f"<url><loc>{u}</loc>" + (f"<lastmod>{lastmod}</lastmod>" if lastmod else "") + "</url>" for u in urls)
    return f'<?xml version="1.0"?><urlset {NS}>{items}</urlset>'


def index(*sitemaps):
    return f'<?xml version="1.0"?><sitemapindex {NS}>' + "".join(f"<sitemap><loc>{s}</loc></sitemap>" for s in sitemaps) + "</sitemapindex>"


def test_parse_urlset_and_index():
    kind, items = parse_sitemap(urlset(f"https://{HOST}/a", f"https://{HOST}/b", lastmod="2024-01-02").encode())
    assert kind == "urlset" and items == [(f"https://{HOST}/a", "2024-01-02"), (f"https://{HOST}/b", "2024-01-02")]
    kind, items = parse_sitemap(index(f"https://{HOST}/s1.xml").encode())
    assert kind == "index" and items[0][0].endswith("/s1.xml")


def test_sitemap_index_is_followed_recursively_and_gzip_is_supported():
    site = FakeSite()
    site.add("/sitemap_index.xml", index(f"https://{HOST}/posts.xml", f"https://{HOST}/pages.xml.gz"), ctype="application/xml")
    site.add("/posts.xml", urlset(f"https://{HOST}/blog/1", f"https://{HOST}/blog/2"), ctype="application/xml")
    site.add("/pages.xml.gz", gzip.compress(urlset(f"https://{HOST}/about", f"https://{HOST}/our-work").encode()),
             ctype="application/gzip")
    res = discover_sitemaps(make_fetcher(site), [f"https://{HOST}/sitemap_index.xml"], [HOST])
    assert [d.url for d in res.urls] == [f"https://{HOST}/blog/1", f"https://{HOST}/blog/2", f"https://{HOST}/about", f"https://{HOST}/our-work"]
    assert res.sitemaps_fetched == 3 and res.errors == [] and all(d.via == "SITEMAP" for d in res.urls)


def test_broken_sitemaps_are_isolated():
    site = FakeSite()
    site.add("/index.xml", index(f"https://{HOST}/bad.xml", f"https://{HOST}/missing.xml",
                                 f"https://{HOST}/garbage.xml", f"https://{HOST}/good.xml"))
    site.add("/bad.xml", f"<urlset><url><loc>https://{HOST}/salvaged</loc></url><url><loc>https://x", ctype="application/xml")
    site.add("/garbage.xml", "this is not xml at all", ctype="application/xml")
    site.add("/good.xml", urlset(f"https://{HOST}/ok"))
    res = discover_sitemaps(make_fetcher(site), [f"https://{HOST}/index.xml"], [HOST])
    urls = [d.url for d in res.urls]
    assert f"https://{HOST}/ok" in urls                                  # a good sitemap still contributes
    assert f"https://{HOST}/salvaged" in urls                            # truncated XML is salvaged, not fatal
    assert any("missing.xml" in e for e in res.errors) and any("garbage.xml" in e for e in res.errors)


def test_sitemap_cannot_point_the_crawler_off_domain():
    site = FakeSite().host("evil.example").add("/s.xml", urlset("https://evil.example/x"), host="evil.example")
    site.add("/index.xml", index("https://evil.example/s.xml"))
    res = discover_sitemaps(make_fetcher(site), [f"https://{HOST}/index.xml"], [HOST])
    assert res.urls == [] and any("REDIRECT_OFF_DOMAIN" in e for e in res.errors)
    assert all(r["host"] != "evil.example" for r in site.requests)


def test_xml_entity_attacks_are_not_expanded():
    xxe = ('<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
           f'<urlset {NS}><url><loc>&x;</loc></url><url><loc>https://{HOST}/safe</loc></url></urlset>')
    kind, items = parse_sitemap(xxe.encode())
    assert all("root:" not in loc for loc, _ in items)                                # external entity not resolved
    bomb = ('<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
            '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>'
            f'<urlset {NS}><url><loc>&c;</loc></url></urlset>')
    kind, items = parse_sitemap(bomb.encode())                                        # must return quickly, bounded
    assert all(len(loc) < 1000 for loc, _ in items)


def test_gzip_bomb_sitemap_is_rejected():
    from app.brain.crawler.fetcher import FetchError

    bomb = gzip.compress(b"<urlset>" + b"<url><loc>https://x.com/a</loc></url>" * 300_000 + b"</urlset>")
    with pytest.raises(FetchError):
        old = settings.CRAWL_MAX_RESPONSE_BYTES
        settings.CRAWL_MAX_RESPONSE_BYTES = 100_000
        try:
            parse_sitemap(bomb)
        finally:
            settings.CRAWL_MAX_RESPONSE_BYTES = old


def test_sitemap_limits(monkeypatch):
    monkeypatch.setattr(settings, "CRAWL_MAX_SITEMAP_URLS", 5)
    site = FakeSite().add("/s.xml", urlset(*[f"https://{HOST}/p{i}" for i in range(50)]))
    assert len(discover_sitemaps(make_fetcher(site), [f"https://{HOST}/s.xml"], [HOST]).urls) == 5
    monkeypatch.setattr(settings, "CRAWL_MAX_SITEMAP_URLS", 5000)
    monkeypatch.setattr(settings, "CRAWL_MAX_SITEMAPS", 2)
    for i in range(10):
        site.add(f"/n{i}.xml", index(f"https://{HOST}/n{i + 1}.xml"))
    res = discover_sitemaps(make_fetcher(site), [f"https://{HOST}/n0.xml"], [HOST])
    assert res.sitemaps_fetched == 2


def test_sitemap_index_loops_do_not_hang():
    site = FakeSite().add("/a.xml", index(f"https://{HOST}/b.xml")).add("/b.xml", index(f"https://{HOST}/a.xml"))
    res = discover_sitemaps(make_fetcher(site), [f"https://{HOST}/a.xml"], [HOST])
    assert res.sitemaps_fetched == 2 and res.urls == []


# ------------------------------------------------------------------ feeds
RSS = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>Blog</title>
<item><title>One</title><link>https://{HOST}/blog/one</link><pubDate>Mon, 01 Jan 2024 10:00:00 GMT</pubDate></item>
<item><title>Two</title><link>/blog/two</link></item></channel></rss>"""
ATOM = f"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>Blog</title>
<entry><title>A</title><link rel="alternate" href="https://{HOST}/blog/a"/><link rel="edit" href="https://{HOST}/edit/a"/>
<updated>2024-02-01T00:00:00Z</updated></entry></feed>"""


def test_rss_and_atom_entries():
    assert parse_feed(RSS.encode()) == [(f"https://{HOST}/blog/one", "Mon, 01 Jan 2024 10:00:00 GMT"), ("/blog/two", None)]
    assert parse_feed(ATOM.encode()) == [(f"https://{HOST}/blog/a", "2024-02-01T00:00:00Z")]


def test_feed_discovery_resolves_relative_links_and_isolates_failures():
    site = FakeSite().add("/feed.xml", RSS, ctype="application/rss+xml").add("/atom.xml", ATOM, ctype="application/atom+xml")
    site.add("/garbage.xml", "definitely not xml", ctype="application/xml")
    res = discover_feeds(make_fetcher(site), [f"https://{HOST}/feed.xml", f"https://{HOST}/garbage.xml",
                                             f"https://{HOST}/gone.xml", f"https://{HOST}/atom.xml"], [HOST])
    assert [d.url for d in res.urls] == [f"https://{HOST}/blog/one", f"https://{HOST}/blog/two", f"https://{HOST}/blog/a"]
    assert all(d.via == "FEED" for d in res.urls) and len(res.errors) == 2   # garbage + 404, others unaffected
