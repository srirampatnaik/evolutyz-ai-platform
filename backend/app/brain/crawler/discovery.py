"""URL discovery: sitemap.xml (+ index files, .gz) and RSS/Atom feeds.

XML is parsed with lxml hardened against entity-expansion and network access. Compressed sitemaps
are inflated with a hard size cap. Discovery only yields candidate URLs; the engine still applies
domain, exclusion, robots and SSRF checks to every one of them.
"""
import gzip
import io
import zlib
from dataclasses import dataclass, field
from typing import List, Optional, Tuple
from urllib.parse import urljoin

from lxml import etree

from app.core.config import settings
from app.core.logging import logger
from app.brain.crawler.fetcher import FetchError, SafeFetcher

_PARSER_KW = dict(resolve_entities=False, no_network=True, load_dtd=False, dtd_validation=False,
                  huge_tree=False, recover=True)


@dataclass
class Discovered:
    url: str
    lastmod: Optional[str] = None
    via: str = "SITEMAP"


@dataclass
class DiscoveryResult:
    urls: List[Discovered] = field(default_factory=list)
    sitemaps_fetched: int = 0
    errors: List[str] = field(default_factory=list)


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _inflate(data: bytes, limit: int) -> bytes:
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = d.decompress(data, limit + 1)
    if len(out) > limit:
        raise FetchError("RESPONSE_TOO_LARGE", "Compressed sitemap expands beyond the size limit.")
    return out


def parse_xml(data: bytes):
    if data[:2] == b"\x1f\x8b":
        data = _inflate(data, settings.CRAWL_MAX_RESPONSE_BYTES)
    return etree.fromstring(data, etree.XMLParser(**_PARSER_KW))


def parse_sitemap(data: bytes) -> Tuple[str, List[Tuple[str, Optional[str]]]]:
    """Return ("index"|"urlset", [(loc, lastmod)])."""
    root = parse_xml(data)
    if root is None:
        raise ValueError("empty XML")
    kind = "index" if _local(root.tag) == "sitemapindex" else "urlset"
    items = []
    for entry in root:
        loc = lastmod = None
        for child in entry:
            name = _local(child.tag)
            if name == "loc" and child.text:
                loc = child.text.strip()
            elif name == "lastmod" and child.text:
                lastmod = child.text.strip()
        if loc:
            items.append((loc, lastmod))
    return kind, items


def parse_feed(data: bytes) -> List[Tuple[str, Optional[str]]]:
    """RSS 2.0 / Atom entries -> [(link, date)]."""
    root = parse_xml(data)
    if root is None:
        raise ValueError("empty XML")
    out = []
    for el in root.iter():
        name = _local(el.tag)
        if name not in ("item", "entry"):
            continue
        link = date = None
        for child in el:
            cname = _local(child.tag)
            if cname == "link":
                href = child.get("href") or (child.text or "").strip()
                if href and (link is None or child.get("rel") in (None, "alternate")):
                    link = href
            elif cname in ("pubdate", "published", "updated", "date") and child.text and date is None:
                date = child.text.strip()
        if link:
            out.append((link, date))
    return out


def discover_sitemaps(fetcher: SafeFetcher, sitemap_urls: List[str], allowed_hosts: List[str]) -> DiscoveryResult:
    """Walk sitemap files and index files (bounded). A broken sitemap never stops discovery."""
    result = DiscoveryResult()
    queue, seen = list(sitemap_urls), set()
    while queue and result.sitemaps_fetched < settings.CRAWL_MAX_SITEMAPS \
            and len(result.urls) < settings.CRAWL_MAX_SITEMAP_URLS:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        try:
            res = fetcher.fetch(url, accept="application/xml,text/xml,application/gzip,*/*;q=0.1",
                                allowed_hosts=allowed_hosts)
            result.sitemaps_fetched += 1
            if res.status_code != 200:
                result.errors.append(f"{url}: HTTP {res.status_code}")
                continue
            kind, items = parse_sitemap(res.body)
        except FetchError as exc:
            result.errors.append(f"{url}: {exc.code}")
            continue
        except Exception as exc:  # malformed XML, bad gzip ...
            result.errors.append(f"{url}: unparsable sitemap ({exc.__class__.__name__})")
            continue
        for loc, lastmod in items:
            loc = urljoin(url, loc)
            if kind == "index":
                queue.append(loc)
            elif len(result.urls) < settings.CRAWL_MAX_SITEMAP_URLS:
                result.urls.append(Discovered(loc, lastmod, "SITEMAP"))
    if result.errors:
        logger.info(f"[crawler] sitemap discovery notes: {result.errors[:5]}")
    return result


def discover_feeds(fetcher: SafeFetcher, feed_urls: List[str], allowed_hosts: List[str]) -> DiscoveryResult:
    result = DiscoveryResult()
    for url in list(dict.fromkeys(feed_urls))[:10]:
        try:
            res = fetcher.fetch(url, accept="application/rss+xml,application/atom+xml,application/xml,text/xml,*/*;q=0.1",
                                allowed_hosts=allowed_hosts)
            if res.status_code != 200:
                result.errors.append(f"{url}: HTTP {res.status_code}")
                continue
            for link, date in parse_feed(res.body):
                result.urls.append(Discovered(urljoin(url, link), date, "FEED"))
        except FetchError as exc:
            result.errors.append(f"{url}: {exc.code}")
        except Exception as exc:
            result.errors.append(f"{url}: unparsable feed ({exc.__class__.__name__})")
    return result
