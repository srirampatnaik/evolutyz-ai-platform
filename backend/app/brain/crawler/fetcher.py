"""SSRF-safe HTTP fetching, rate limiting and robots.txt handling.

* Every hop (initial URL and each redirect) is validated: scheme, port, credentials, hostname form,
  DNS resolution (all addresses must be public) and, optionally, an allowed-host set.
* The TCP connection is PINNED to the validated IP (TLS server name / Host header keep the real
  hostname), so DNS rebinding between "check" and "connect" cannot redirect us to an internal host.
* Redirects are followed manually (never by httpx), cookies are discarded, env proxies are ignored.
* Response bodies are size-capped while streaming (decoded bytes, so compression bombs are bounded).
* Retries with exponential backoff for timeouts / connection errors / 5xx; HTTP 429 honours Retry-After.
"""
import email.utils
import ipaddress
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Dict, FrozenSet, Iterable, List, Optional
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from app.brain.crawler.robots import RobotsRules, parse_robots
from app.core.config import settings
from app.core.logging import logger
from app.brain.crawler.url_policy import (
    Resolver, UrlNotAllowed, host_matches_domain, is_restricted_domain, is_search_engine_results,
    resolve_public, validate_url_syntax,
)

_RETRY_STATUS = {500, 502, 503, 504}


class FetchError(Exception):
    """Transport/policy failure for one URL (never aborts the whole crawl)."""

    def __init__(self, code: str, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass
class FetchResult:
    url: str
    final_url: str
    status_code: int
    headers: Dict[str, str]
    body: bytes
    redirects: List[str] = field(default_factory=list)

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip().lower()


def parse_retry_after(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        dt = email.utils.parsedate_to_datetime(value)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


class SafeFetcher:
    def __init__(
        self, *, user_agent: Optional[str] = None, timeout: Optional[float] = None, max_bytes: Optional[int] = None,
        max_redirects: Optional[int] = None, max_retries: Optional[int] = None, backoff_base: Optional[float] = None,
        default_interval: Optional[float] = None, resolver: Optional[Resolver] = None,
        transport: Optional[httpx.BaseTransport] = None, sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.user_agent = user_agent or settings.CRAWL_USER_AGENT
        self.timeout = timeout if timeout is not None else settings.CRAWL_REQUEST_TIMEOUT_SECONDS
        self.max_bytes = max_bytes or settings.CRAWL_MAX_RESPONSE_BYTES
        self.max_redirects = settings.CRAWL_MAX_REDIRECTS if max_redirects is None else max_redirects
        self.max_retries = settings.CRAWL_MAX_RETRIES if max_retries is None else max_retries
        self.backoff_base = settings.CRAWL_BACKOFF_BASE_SECONDS if backoff_base is None else backoff_base
        self.default_interval = settings.CRAWL_REQUEST_DELAY_SECONDS if default_interval is None else default_interval
        self.resolver = resolver
        self._sleep, self._clock = sleep, clock
        self._last_request: Dict[str, float] = {}
        self.host_interval: Dict[str, float] = {}      # per-host override (e.g. robots Crawl-delay)
        # trust_env=False: ignore HTTP(S)_PROXY so validation cannot be bypassed via a proxy.
        self._client = httpx.Client(transport=transport, follow_redirects=False, trust_env=False,
                                    timeout=httpx.Timeout(self.timeout), headers={"User-Agent": self.user_agent})

    def close(self) -> None:
        self._client.close()

    # ------------------------------------------------------------------ rate limiting
    def _throttle(self, host: str, interval_override: Optional[float] = None) -> None:
        if interval_override is not None:        # page sub-resources: a short, fixed gap instead of the crawl delay
            interval = interval_override
        else:
            interval = max(self.host_interval.get(host, 0.0), self.default_interval)
        last = self._last_request.get(host)
        if last is not None:
            wait = last + interval - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last_request[host] = self._clock()

    # ------------------------------------------------------------------ public API
    def fetch(self, url: str, *, accept: str = "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
              allowed_hosts: Optional[Iterable[str]] = None, headers: Optional[Dict[str, str]] = None,
              max_bytes: Optional[int] = None) -> FetchResult:
        """GET ``url`` safely. Returns any final response with status < 500 other than 429 (callers decide
        what 4xx means); raises FetchError for policy violations, transport failures, 5xx and 429."""
        allowed = [h for h in (allowed_hosts or [])]
        current, chain = url, []
        for _ in range(self.max_redirects + 1):
            parsed = self._validate_hop(current, allowed)
            addrs = self._resolve(parsed.host, parsed.port)
            resp = self._request_with_retries(current, parsed, addrs[0], accept, headers or {}, max_bytes or self.max_bytes)
            location = resp.headers.get("location")
            if resp.status_code in (301, 302, 303, 307, 308) and location:
                target = urljoin(current, location)
                if urlsplit(current).scheme == "https" and urlsplit(target).scheme == "http":
                    raise FetchError("REDIRECT_DOWNGRADE", "Redirect from https to http is not allowed.")
                chain.append(target)
                current = target
                continue
            if resp.status_code in (301, 302, 303, 307, 308):
                raise FetchError("BAD_REDIRECT", "Redirect response without a Location header.", resp.status_code)
            return FetchResult(url=url, final_url=current, status_code=resp.status_code, headers=resp.headers,
                               body=resp.body, redirects=chain)
        raise FetchError("TOO_MANY_REDIRECTS", f"More than {self.max_redirects} redirects.")

    def fetch_once(self, url: str, *, accept: str = "*/*", allowed_hosts: Optional[Iterable[str]] = None,
                   headers: Optional[Dict[str, str]] = None, max_bytes: Optional[int] = None,
                   min_interval: Optional[float] = None) -> FetchResult:
        """Validate and fetch exactly ONE hop. Redirects are NOT followed: a 3xx response is returned as-is and the
        caller (the render broker) validates ``Location`` before handing it to the browser. Same SSRF rules, IP
        pinning, cookie clearing and size cap as ``fetch``; raises FetchError for policy violations, transport
        failures, 5xx and 429.

        ``min_interval`` overrides the per-host politeness gap (used for page sub-resources)."""
        allowed = [h for h in (allowed_hosts or [])]
        parsed = self._validate_hop(url, allowed)
        addrs = self._resolve(parsed.host, parsed.port)
        resp = self._request_with_retries(url, parsed, addrs[0], accept, headers or {}, max_bytes or self.max_bytes,
                                          interval_override=min_interval)
        return FetchResult(url=url, final_url=url, status_code=resp.status_code, headers=resp.headers, body=resp.body,
                           redirects=[])

    # ------------------------------------------------------------------ internals
    def _validate_hop(self, url: str, allowed_hosts: List[str]):
        try:
            if is_search_engine_results(url):
                raise UrlNotAllowed("SEARCH_ENGINE_RESULTS", "Search-engine result pages are never fetched.")
            parsed = validate_url_syntax(url)
            if is_restricted_domain(parsed.host):
                raise UrlNotAllowed("APPROVED_ACCESS_ONLY", f"'{parsed.host}' is an approved-access-only platform.")
        except UrlNotAllowed as exc:
            raise FetchError(exc.code, exc.message) from exc
        if allowed_hosts and not any(host_matches_domain(parsed.host, h) for h in allowed_hosts):
            raise FetchError("REDIRECT_OFF_DOMAIN", f"Host '{parsed.host}' is not an approved domain for this crawl.")
        return parsed

    def _resolve(self, host: str, port: int) -> List[str]:
        try:
            return resolve_public(host, port, self.resolver)
        except UrlNotAllowed as exc:
            raise FetchError(exc.code, exc.message) from exc

    def _request_with_retries(self, url, parsed, ip, accept, extra_headers, max_bytes,
                              interval_override: Optional[float] = None) -> "_Raw":
        attempt = 0
        while True:
            self._throttle(parsed.host, interval_override)
            try:
                raw = self._send_once(url, parsed, ip, accept, extra_headers, max_bytes)
            except FetchError as exc:
                if exc.code in ("TIMEOUT", "CONNECTION_ERROR") and attempt < self.max_retries:
                    self._backoff(attempt, url, exc.code)
                    attempt += 1
                    continue
                raise
            if raw.status_code == 429:
                wait = parse_retry_after(raw.headers.get("retry-after"))
                if wait is not None and wait > settings.CRAWL_MAX_RETRY_AFTER_SECONDS:
                    raise FetchError("RATE_LIMITED", f"Server asked us to wait {int(wait)}s; giving up on this URL.", 429)
                if attempt < self.max_retries:
                    self._sleep(wait if wait is not None else self.backoff_base * (2 ** attempt))
                    attempt += 1
                    continue
                raise FetchError("RATE_LIMITED", "HTTP 429: the server is rate limiting us.", 429)
            if raw.status_code in _RETRY_STATUS and attempt < self.max_retries:
                self._backoff(attempt, url, f"HTTP_{raw.status_code}")
                attempt += 1
                continue
            if raw.status_code >= 500:
                raise FetchError(f"HTTP_{raw.status_code}", f"Server error {raw.status_code}.", raw.status_code)
            return raw

    def _backoff(self, attempt: int, url: str, reason: str) -> None:
        delay = self.backoff_base * (2 ** attempt)
        logger.info(f"[crawler] retry {attempt + 1} for {url} ({reason}) in {delay:.1f}s")
        self._sleep(delay)

    def _send_once(self, url, parsed, ip, accept, extra_headers, max_bytes) -> "_Raw":
        target_ip = f"[{ip}]" if ":" in ip else ip
        netloc = target_ip if parsed.port in (80, 443) and not _has_explicit_port(url) else f"{target_ip}:{parsed.port}"
        parts = urlsplit(url)
        pinned = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
        host_header = parsed.host if not _has_explicit_port(url) else f"{parsed.host}:{parsed.port}"
        headers = {"Host": host_header, "Accept": accept, "Accept-Language": "en", **extra_headers}
        self._client.cookies.clear()   # never carry cookies between requests (clear BEFORE building)
        request = self._client.build_request("GET", pinned, headers=headers,
                                             extensions={"sni_hostname": parsed.host})
        try:
            response = self._client.send(request, stream=True)
        except httpx.TimeoutException as exc:
            raise FetchError("TIMEOUT", f"Request timed out ({exc.__class__.__name__}).") from exc
        except httpx.TransportError as exc:
            raise FetchError("CONNECTION_ERROR", f"Connection failed ({exc.__class__.__name__}).") from exc
        try:
            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                raise FetchError("RESPONSE_TOO_LARGE", f"Response is larger than {max_bytes} bytes.")
            body = bytearray()
            try:
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        raise FetchError("RESPONSE_TOO_LARGE", f"Response is larger than {max_bytes} bytes.")
            except httpx.TimeoutException as exc:
                raise FetchError("TIMEOUT", "Timed out while reading the response.") from exc
            except httpx.TransportError as exc:
                raise FetchError("CONNECTION_ERROR", f"Connection dropped ({exc.__class__.__name__}).") from exc
            except httpx.DecodingError as exc:
                raise FetchError("BAD_RESPONSE", "Could not decode the response body.") from exc
            return _Raw(response.status_code, {k.lower(): v for k, v in response.headers.items()}, bytes(body))
        finally:
            response.close()


@dataclass
class _Raw:
    status_code: int
    headers: Dict[str, str]
    body: bytes


def _has_explicit_port(url: str) -> bool:
    try:
        return urlsplit(url).port is not None
    except ValueError:
        return False


# ====================================================================== robots.txt
@dataclass
class RobotsPolicy:
    """Result of inspecting robots.txt for one host."""

    allow_all: bool = False
    deny_all: bool = False
    parser: Optional[RobotsRules] = None
    sitemaps: List[str] = field(default_factory=list)
    crawl_delay: Optional[float] = None
    note: str = ""

    def allowed(self, url: str) -> bool:
        if self.deny_all:
            return False
        if self.allow_all or self.parser is None:
            return True
        return self.parser.allowed(url, settings.CRAWL_ROBOTS_TOKEN)


def load_robots(fetcher: SafeFetcher, scheme: str, host: str, allowed_hosts: Iterable[str]) -> RobotsPolicy:
    """Fetch and interpret robots.txt conservatively.

    404/410 and other plain 4xx => no restrictions. 401/403 => treated as DENY ALL (an access
    restriction, never bypassed). Unreachable / 5xx => DENY ALL for this crawl (be polite, retry later).
    """
    url = f"{scheme}://{host}/robots.txt"
    try:
        res = fetcher.fetch(url, accept="text/plain,*/*;q=0.1", allowed_hosts=list(allowed_hosts))
    except FetchError as exc:
        return RobotsPolicy(deny_all=True, note=f"robots.txt unavailable ({exc.code}); crawling suspended for safety")
    if res.status_code in (401, 403):
        return RobotsPolicy(deny_all=True, note=f"robots.txt returned {res.status_code}; treated as disallow-all")
    if res.status_code >= 400:
        return RobotsPolicy(allow_all=True, note=f"no robots.txt ({res.status_code})")
    rules = parse_robots(res.body.decode("utf-8", "replace"))
    return RobotsPolicy(parser=rules, sitemaps=list(rules.sitemaps),
                        crawl_delay=rules.crawl_delay(settings.CRAWL_ROBOTS_TOKEN), note="robots.txt parsed")
