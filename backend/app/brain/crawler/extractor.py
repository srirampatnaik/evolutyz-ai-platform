"""HTML -> structured Markdown + metadata.

* Main content: Trafilatura (Markdown output keeps headings/lists); BeautifulSoup fallback when it
  finds nothing. Navigation, footers, forms, scripts and HIDDEN elements are removed first, so
  boilerplate and hidden "instructions" never become knowledge.
* Metadata: title, description, canonical URL, author, publication/modified dates, images (+alt),
  links and feed links.
* The Markdown is handed to the EXISTING pipeline (Markdown parser -> cleaning -> chunking). No text
  cleaning or chunking is implemented here.
* All page text is untrusted data. Nothing in it is executed or interpreted.
"""
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional
from urllib.parse import urlsplit, urljoin

from bs4 import BeautifulSoup, Comment

from app.core.config import settings
from app.brain.crawler.url_policy import UrlNotAllowed, normalize_url, validate_url_syntax

_STRIP_TAGS = ["script", "style", "noscript", "template", "iframe", "object", "embed", "svg", "canvas", "form",
               "button", "select", "input", "textarea", "dialog"]
_BOILERPLATE_TAGS = ["nav", "header", "footer", "aside", "menu"]
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?:px|pt|em|rem)?\s*(?:;|$)|opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)", re.I)
_REVEAL_ANIMATION = re.compile(r"transform\s*:|transition\s*:", re.I)


def _hidden_by_style(style: str) -> bool:
    """display:none / visibility:hidden / font-size:0 / opacity:0 hide text from people, so it is dropped (hidden-text
    injection defence). EXCEPT opacity:0 together with a transform/transition: that is a scroll-reveal animation's
    starting state (framer-motion style) and the text is real, visible-after-scroll content."""
    for m in _HIDDEN_STYLE.finditer(style or ""):
        if m.group(0).lower().lstrip().startswith("opacity") and _REVEAL_ANIMATION.search(style):
            continue
        return True
    return False


_CHALLENGE_MARKERS = ("g-recaptcha", "h-captcha", "cf-challenge", "cf-browser-verification", "captcha-container",
                      "just a moment...", "attention required! | cloudflare", "verify you are human", "are you a robot")
_BOILERPLATE_ROLES = {"navigation", "banner", "contentinfo", "complementary", "search"}
_MAX_LINKS, _MAX_IMAGES = 500, 20


@dataclass
class ExtractedPage:
    title: Optional[str] = None
    description: Optional[str] = None
    canonical_url: Optional[str] = None
    author: Optional[str] = None
    published_at: Optional[datetime] = None
    modified_at: Optional[datetime] = None
    language: Optional[str] = None
    markdown: str = ""
    images: List[Dict[str, str]] = field(default_factory=list)
    links: List[str] = field(default_factory=list)          # absolute, normalised, http(s) only
    feed_urls: List[str] = field(default_factory=list)
    noindex: bool = False
    nofollow: bool = False
    login_wall: bool = False
    bot_challenge: bool = False
    method: str = "trafilatura"

    @property
    def text_length(self) -> int:
        return len(re.sub(r"[#*_`>\-\s]+", "", self.markdown))


def parse_datetime(value) -> Optional[datetime]:
    if not value:
        return None
    s = str(value).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            import email.utils

            dt = email.utils.parsedate_to_datetime(s)
        except (TypeError, ValueError):
            try:
                from dateutil import parser as dparser

                dt = dparser.parse(s)
            except (ValueError, OverflowError, TypeError):
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if not (1990 <= dt.year <= datetime.now(timezone.utc).year + 1):
        return None
    return dt.astimezone(timezone.utc)


def _meta(soup, *names) -> Optional[str]:
    for n in names:
        el = soup.find("meta", attrs={"property": n}) or soup.find("meta", attrs={"name": n}) \
             or soup.find("meta", attrs={"itemprop": n})
        if el and el.get("content", "").strip():
            return el["content"].strip()
    return None


def _jsonld(soup) -> List[dict]:
    out = []
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except (ValueError, TypeError):
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                out.append(node)
                stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
            elif isinstance(node, list):
                stack.extend(node)
    return out


def _author_from_jsonld(nodes) -> Optional[str]:
    for n in nodes:
        a = n.get("author")
        if isinstance(a, list) and a:
            a = a[0]
        if isinstance(a, dict) and a.get("name"):
            return str(a["name"]).strip()
        if isinstance(a, str) and a.strip():
            return a.strip()
    return None


def _remove_hidden_and_boilerplate(soup) -> None:
    for c in soup.find_all(string=lambda t: isinstance(t, Comment)):
        c.extract()
    for tag in soup.find_all(_STRIP_TAGS):
        tag.decompose()
    for el in soup.find_all(True):
        if el.decomposed if hasattr(el, "decomposed") else False:
            continue
        attrs = el.attrs or {}
        style = attrs.get("style", "") or ""
        if ("hidden" in attrs or str(attrs.get("aria-hidden", "")).lower() == "true"
                or _hidden_by_style(style)
                or str(attrs.get("type", "")).lower() == "hidden"):
            el.decompose()


def _remove_boilerplate(soup) -> None:
    for tag in soup.find_all(_BOILERPLATE_TAGS):
        tag.decompose()
    for el in soup.find_all(attrs={"role": True}):
        if el.get("role") in _BOILERPLATE_ROLES:
            el.decompose()


_DEDUPE_MIN_CHARS = 25
_LOW_RECALL_MIN_VISIBLE = 1500     # only judge recall on pages with a meaningful amount of visible text
_LOW_RECALL_RATIO = 0.35           # extracted text below this share of the visible text means the extractor kept only a fragment


def _fallback_markdown(soup) -> str:
    """Minimal structural conversion used only when Trafilatura finds nothing."""
    _remove_boilerplate(soup)
    root = soup.find("main") or soup.find("article") or soup.find(attrs={"role": "main"}) or soup.body or soup
    lines: List[str] = []
    seen: set = set()
    for el in root.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "blockquote", "pre"]):
        text = " ".join(el.get_text(" ", strip=True).split())
        if not text:
            continue
        if len(text) >= _DEDUPE_MIN_CHARS:       # carousels / responsive duplicates repeat the same block; keep the first
            if text in seen:
                continue
            seen.add(text)
        if el.name[0] == "h" and len(el.name) == 2:
            lines.append(f"{'#' * int(el.name[1])} {text}")
        elif el.name == "li":
            lines.append(f"- {text}")
        else:
            lines.append(text)
    return "\n\n".join(lines)


def _rendered_page_title(soup, url: str, meta_title: Optional[str]) -> Optional[str]:
    """Title for a JavaScript-rendered page whose <title>/og:title is the app's static one. Use the visible <h1> only
    when it is unambiguous (exactly one distinct, reasonably sized h1: carousels have several). Otherwise the site's
    root keeps its meta title and every other page gets a deterministic, unique title from its URL slug."""
    h1s = []
    for h in soup.find_all("h1"):
        text = " ".join(h.get_text(" ", strip=True).split())
        if text and text not in h1s:
            h1s.append(text)
    if len(h1s) == 1 and 5 <= len(h1s[0]) <= 200:
        return h1s[0]
    segment = [x for x in urlsplit(url).path.split("/") if x]
    if segment:
        slug = re.sub(r"[-_]+", " ", segment[-1]).strip()
        if slug:
            return slug.title()
    return meta_title


def extract_page(html: bytes, url: str, http_last_modified: Optional[str] = None, prefer_h1: bool = False) -> ExtractedPage:
    """``prefer_h1``: single-page apps keep one static <title>/og:title on every route, so for JavaScript-rendered pages
    the visible <h1> is the better title."""
    text_html = html.decode("utf-8", "replace") if isinstance(html, (bytes, bytearray)) else html
    soup = BeautifulSoup(text_html, "lxml")
    page = ExtractedPage()

    # --- metadata (read before boilerplate/hidden elements are removed)
    ld = _jsonld(soup)
    title_tag = soup.find("title")
    page.title = (_meta(soup, "og:title", "twitter:title")
                  or (title_tag.get_text(strip=True) if title_tag else None)
                  or (soup.find("h1").get_text(" ", strip=True) if soup.find("h1") else None))
    if prefer_h1:
        page.title = _rendered_page_title(soup, url, page.title)
    page.description = _meta(soup, "description", "og:description", "twitter:description")
    page.author = (_meta(soup, "author", "article:author", "byline")
                   or _author_from_jsonld(ld)
                   or (lambda a: a.get_text(strip=True) if a else None)(soup.find(attrs={"rel": "author"})))
    pub = (_meta(soup, "article:published_time", "datePublished", "date", "dc.date", "pubdate")
           or next((n.get("datePublished") for n in ld if n.get("datePublished")), None)
           or (lambda t: t.get("datetime") if t else None)(soup.find("time", attrs={"datetime": True})))
    mod = (_meta(soup, "article:modified_time", "og:updated_time", "dateModified", "last-modified")
           or next((n.get("dateModified") for n in ld if n.get("dateModified")), None))
    page.published_at = parse_datetime(pub)
    page.modified_at = parse_datetime(mod) or parse_datetime(http_last_modified)
    html_tag = soup.find("html")
    page.language = (html_tag.get("lang") if html_tag else None) or _meta(soup, "og:locale")

    robots_meta = (_meta(soup, "robots", "googlebot") or "").lower()
    page.noindex, page.nofollow = "noindex" in robots_meta or "none" in robots_meta.split(","), \
        "nofollow" in robots_meta or "none" in robots_meta.split(",")

    base = (soup.find("base", href=True) or {}).get("href")
    base_url = urljoin(url, base) if base else url
    canon = soup.find("link", rel=lambda r: r and "canonical" in (r if isinstance(r, list) else [r]), href=True)
    if canon:
        try:
            cu = urljoin(base_url, canon["href"].strip())
            validate_url_syntax(cu)
            page.canonical_url = normalize_url(cu)
        except UrlNotAllowed:
            page.canonical_url = None

    for link in soup.find_all("link", href=True):
        rel = link.get("rel") or []
        typ = (link.get("type") or "").lower()
        if "alternate" in rel and typ in ("application/rss+xml", "application/atom+xml"):
            page.feed_urls.append(urljoin(base_url, link["href"]))

    # --- challenge / login detection (never bypassed: recorded as blocked)
    lowered = text_html[:200_000].lower()
    page.bot_challenge = any(m in lowered for m in _CHALLENGE_MARKERS)
    page.login_wall = bool(soup.find("input", attrs={"type": "password"}))

    # --- links & images (internal link discovery happens in the engine)
    seen = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:", "sms:")):
            continue
        try:
            absolute = normalize_url(href, base_url)
            validate_url_syntax(absolute, require_public_literal=False)
        except (UrlNotAllowed, ValueError):
            continue
        if absolute not in seen and len(seen) < _MAX_LINKS:
            seen.add(absolute)
            page.links.append(absolute)

    # --- content: remove hidden/boilerplate/active elements, then extract the main content
    _remove_hidden_and_boilerplate(soup)
    for img in soup.find_all("img", src=True):
        if len(page.images) >= _MAX_IMAGES:
            break
        src = img["src"].strip()
        if src.startswith("data:"):
            continue
        page.images.append({"url": urljoin(base_url, src), "alt": (img.get("alt") or "").strip()})
    cleaned_html = str(soup)

    md = ""
    try:
        import trafilatura

        md = trafilatura.extract(cleaned_html, url=url, output_format="markdown", include_formatting=True,
                                 include_links=False, include_images=False, include_tables=True,
                                 include_comments=False, favor_recall=False) or ""
    except Exception:
        md = ""
    visible_chars = len(" ".join(soup.get_text(" ", strip=True).split()))
    low_recall = visible_chars >= _LOW_RECALL_MIN_VISIBLE and len(md.strip()) < _LOW_RECALL_RATIO * visible_chars
    if low_recall:      # precision mode kept a fragment (tabbed / div-only layouts): try recall mode, then the structural walker
        try:
            import trafilatura

            recall = trafilatura.extract(cleaned_html, url=url, output_format="markdown", include_formatting=True,
                                         include_links=False, include_images=False, include_tables=True,
                                         include_comments=False, favor_recall=True) or ""
            if len(recall.strip()) > len(md.strip()):
                md = recall
        except Exception:
            pass
    if len(md.strip()) < settings.CRAWL_MIN_CONTENT_CHARS or (low_recall and len(md.strip()) < _LOW_RECALL_RATIO * visible_chars):
        fallback = _fallback_markdown(BeautifulSoup(cleaned_html, "lxml"))
        if len(fallback.strip()) > len(md.strip()):
            md, page.method = fallback, "fallback"
    md = md.strip()
    if md and page.title and not re.match(r"^#\s", md):
        md = f"# {page.title}\n\n{md}"   # always start with a heading: gives chunks their title context
    page.markdown = md
    return page
