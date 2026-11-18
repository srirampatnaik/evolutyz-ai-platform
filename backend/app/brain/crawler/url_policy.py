"""URL policy: SSRF protection, normalisation, exclusion rules and domain rules.

Security first: nothing here trusts a URL, a redirect target or a DNS answer. Every fetch is checked
for (1) scheme/credentials/port, (2) hostname form, (3) that EVERY resolved address is public.
"""
import fnmatch
import ipaddress
import re
import socket
from dataclasses import dataclass
from typing import Callable, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from app.core.config import settings


class UrlNotAllowed(Exception):
    """A URL violates crawl policy. ``code`` is machine readable and recorded on the page."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


MAX_URL_LENGTH = 2048
_BLOCKED_HOSTNAMES = {"localhost", "ip6-localhost", "metadata.google.internal"}
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".intranet", ".lan", ".home", ".corp", ".arpa")
_NUMERIC_HOST = re.compile(r"^(0x[0-9a-f]+|\d+)(\.(0x[0-9a-f]+|\d+)){0,3}$", re.I)

TRACKING_PARAMS = {
    "gclid", "fbclid", "msclkid", "dclid", "yclid", "mc_cid", "mc_eid", "igshid", "ref", "ref_src",
    "_ga", "_gl", "mkt_tok", "vero_id", "spm", "campaign_id", "hsctatracking",
}
SEARCH_PAGINATION_PARAMS = {"s", "q", "query", "search", "keyword", "keywords", "page", "paged", "pg", "p", "start", "offset"}
EXCLUDED_EXTENSIONS = (
    ".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".ico", ".bmp", ".css", ".js", ".json", ".map",
    ".woff", ".woff2", ".ttf", ".eot", ".mp3", ".mp4", ".avi", ".mov", ".webm", ".zip", ".gz", ".tar",
    ".rar", ".7z", ".exe", ".dmg", ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".xml", ".rss",
    ".atom", ".txt",
)
# Path segments that indicate non-content pages (matched on whole segments, case-insensitive).
EXCLUDED_SEGMENTS = {
    "login", "log-in", "signin", "sign-in", "signup", "sign-up", "register", "logout", "log-out",
    "account", "accounts", "my-account", "profile", "admin", "wp-admin", "wp-login.php", "wp-json",
    "cart", "checkout", "basket", "search", "feed", "xmlrpc.php", "cgi-bin", "oauth", "sso", "auth",
    "password", "reset-password", "forgot-password", "unsubscribe", "preferences", "dashboard",
}
_PAGINATION_PATH = re.compile(r"/(page|paged)/\d+/?$", re.I)


def normalize_host(host: str) -> str:
    host = (host or "").strip().lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def host_matches_domain(host: str, domain: str) -> bool:
    """Exact host match (www. is ignored). Subdomains are DIFFERENT sites (blogs.x.com != www.x.com)."""
    return normalize_host(host) == normalize_host(domain)


def is_restricted_domain(host: str) -> bool:
    h = normalize_host(host)
    return any(h == d or h.endswith("." + d) for d in (normalize_host(x) for x in settings.CRAWL_RESTRICTED_DOMAINS))


def is_search_engine_results(url: str) -> bool:
    parts = urlsplit(url)
    host = normalize_host(parts.hostname or "")
    is_engine = bool(re.match(r"^(google|bing|duckduckgo|yahoo|baidu|yandex)\.[a-z.]+$", host)) or host.startswith("google.")
    return is_engine and parts.path.startswith(("/search", "/url", "/imgres")) or (is_engine and "q=" in parts.query)


def validate_url_syntax(url: str, require_public_literal: bool = True) -> "ParsedUrl":
    """Scheme/credential/port/hostname checks that need no network. Raises UrlNotAllowed."""
    if not isinstance(url, str) or not url.strip():
        raise UrlNotAllowed("INVALID_URL", "URL is empty.")
    url = url.strip()
    if len(url) > MAX_URL_LENGTH:
        raise UrlNotAllowed("INVALID_URL", "URL is too long.")
    if any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in url):
        raise UrlNotAllowed("INVALID_URL", "URL contains whitespace or control characters.")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise UrlNotAllowed("INVALID_URL", "URL is malformed.")
    if parts.scheme.lower() not in ("http", "https"):
        raise UrlNotAllowed("UNSUPPORTED_SCHEME", f"Only http and https URLs are allowed (got '{parts.scheme or 'none'}').")
    if parts.username or parts.password or "@" in (parts.netloc or ""):
        raise UrlNotAllowed("CREDENTIALS_IN_URL", "URLs with embedded credentials are not allowed.")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise UrlNotAllowed("INVALID_URL", "URL has no host.")
    effective_port = port or (443 if parts.scheme.lower() == "https" else 80)
    if effective_port not in settings.CRAWL_ALLOWED_PORTS:
        raise UrlNotAllowed("PORT_NOT_ALLOWED", f"Port {effective_port} is not allowed.")
    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_SUFFIXES):
        raise UrlNotAllowed("SSRF_BLOCKED", f"Host '{host}' is not a public hostname.")
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        ip = None
    if ip is not None:
        if require_public_literal and not is_public_ip(ip):
            raise UrlNotAllowed("SSRF_BLOCKED", "URL points at a non-public IP address.")
    elif _NUMERIC_HOST.match(host):  # 2130706433, 0x7f.1, 017700000001 ... legacy IPv4 encodings
        raise UrlNotAllowed("SSRF_BLOCKED", "Numeric host encodings are not allowed.")
    return ParsedUrl(scheme=parts.scheme.lower(), host=host, port=effective_port, parts=parts, is_ip_literal=ip is not None)


@dataclass(frozen=True)
class ParsedUrl:
    scheme: str
    host: str
    port: int
    parts: object
    is_ip_literal: bool


def is_public_ip(ip) -> bool:
    """Public unicast only. NOTE: ``is_global`` alone is not enough (e.g. multicast reports global)."""
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
            or ip.is_unspecified or not ip.is_global):
        return False
    if ip.version == 6 and getattr(ip, "sixtofour", None) is not None:   # 2002::/16 embeds an IPv4
        return is_public_ip(ip.sixtofour)
    return True


Resolver = Callable[[str, int], List[str]]


def system_resolver(host: str, port: int) -> List[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UrlNotAllowed("DNS_FAILURE", f"Could not resolve host '{host}'.") from exc
    return sorted({i[4][0] for i in infos})


def resolve_public(host: str, port: int, resolver: Optional[Resolver] = None) -> List[str]:
    """Resolve and require EVERY address to be public (a mixed answer is treated as hostile)."""
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
        addrs = [str(literal)]
    except ValueError:
        addrs = (resolver or system_resolver)(host, port)
    if not addrs:
        raise UrlNotAllowed("DNS_FAILURE", f"Host '{host}' did not resolve.")
    for a in addrs:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            raise UrlNotAllowed("SSRF_BLOCKED", "Host resolved to an invalid address.")
        if not is_public_ip(ip):
            raise UrlNotAllowed("SSRF_BLOCKED", f"Host '{host}' resolves to a non-public address.")
    return addrs


# ------------------------------------------------------------------ normalisation / exclusion
def normalize_url(url: str, base: Optional[str] = None) -> str:
    """Canonical form used for de-duplication: absolute, lowercase host, no fragment/default port/tracking params."""
    absolute = urljoin(base, url.strip()) if base else url.strip()
    parts = urlsplit(absolute)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower().rstrip(".")
    port = parts.port
    netloc = host if port in (None, 80, 443) or (port == 80 and scheme == "http") else f"{host}:{port}"
    if ":" in host and not host.startswith("["):  # IPv6 literal
        netloc = f"[{host}]" + (f":{port}" if port not in (None, 80, 443) else "")
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    query_pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                   if k.lower() not in TRACKING_PARAMS and not k.lower().startswith(("utm_", "pk_", "mtm_", "hsa_"))]
    query = urlencode(sorted(query_pairs))
    return urlunsplit((scheme, netloc, path, query, ""))


def _path_matches(path: str, pattern: str) -> bool:
    pattern = pattern.strip()
    if not pattern:
        return False
    if any(ch in pattern for ch in "*?["):
        return fnmatch.fnmatchcase(path, pattern)
    return path == pattern.rstrip("/") or path.startswith(pattern if pattern.endswith("/") else pattern + "/") or path == pattern


def builtin_exclusion(url: str) -> Optional[str]:
    """Built-in heuristics for URLs that are not useful knowledge (static files, login/account/admin/search,
    pagination, search/pagination query strings)."""
    parts = urlsplit(url)
    low = (parts.path or "/").lower()
    if low.endswith(EXCLUDED_EXTENSIONS):
        return "EXCLUDED_FILE_TYPE"
    if any(seg in EXCLUDED_SEGMENTS for seg in (s for s in low.split("/") if s)):
        return "EXCLUDED_PATH"
    if _PAGINATION_PATH.search(low):
        return "PAGINATION"
    if {k.lower() for k, _ in parse_qsl(parts.query, keep_blank_values=True)} & SEARCH_PAGINATION_PARAMS:
        return "SEARCH_OR_PAGINATION_QUERY"
    return None


def custom_exclusion(url: str, excluded_paths: Sequence[str] = ()) -> Optional[str]:
    """Source-specific EXPLICIT restrictions (``excluded_paths``)."""
    path = urlsplit(url).path or "/"
    return "EXCLUDED_BY_CONFIG" if any(_path_matches(path, p) for p in excluded_paths) else None


def not_allowed(url: str, allowed_paths: Sequence[str] = ()) -> Optional[str]:
    """``allowed_paths`` is a positive filter for DISCOVERED URLs: when set, a URL must match one of them."""
    path = urlsplit(url).path or "/"
    if allowed_paths and not any(_path_matches(path, p) for p in allowed_paths):
        return "NOT_IN_ALLOWED_PATHS"
    return None


def excluded_reason(url: str, excluded_paths: Sequence[str] = (), allowed_paths: Sequence[str] = ()) -> Optional[str]:
    """Return a reason code if a DISCOVERED URL should NOT be crawled (None = fine).
    Built-in heuristics and the source's custom exclusions are always applied TOGETHER."""
    return builtin_exclusion(url) or custom_exclusion(url, excluded_paths) or not_allowed(url, allowed_paths)


def exclusion_reason(url: str, excluded_paths: Sequence[str] = (), allowed_paths: Sequence[str] = (),
                     *, is_seed: bool = False) -> Optional[str]:
    """THE single exclusion rule used for seed validation, sitemap/feed/link discovery, fetching and reingest.

    * Source-specific ``excluded_paths`` are explicit restrictions: they apply to EVERY URL, seeds included.
    * An explicitly named SEED is exempt from the built-in heuristics and from the ``allowed_paths`` filter,
      so a page the owner asked for is never dropped by a heuristic. This does not depend on whether the
      source also defines custom exclusions.
    * Everything else (links, sitemap and feed entries, canonicals) gets built-in + custom + allowed rules.
    robots.txt, domain, SSRF and scheme checks are separate hard rules that nothing here can override."""
    if is_seed:
        return custom_exclusion(url, excluded_paths)
    return excluded_reason(url, excluded_paths, allowed_paths)


def same_site(url: str, domain: str) -> bool:
    return host_matches_domain(urlsplit(url).hostname or "", domain)
