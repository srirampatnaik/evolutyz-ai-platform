"""JavaScript rendering for crawled pages (fallback only; disabled by default).

Rendering is used ONLY when ALL hold: ``CRAWL_JS_RENDERING_ENABLED`` is true, the source's ``crawl_config.render_js``
is true (set by a reviewer through the audited endpoint), plain HTTP fetching + extraction already produced
(almost) no text, and robots.txt allowed the page. It never logs in, fills forms or solves challenges.

Security model (the browser is untrusted):

* Chromium runs in a SEPARATE container on an ``internal`` Docker network: it has no route to the internet, to the
  database, Redis or any secret. This module is the worker side of that boundary.
* EVERY request the browser makes is intercepted (Playwright routing) and answered by ``RequestBroker``, which
  applies the same rules as the crawler: public hosts only (SSRF checks, IP pinning), exact-host allow-list
  (the source's own host + the reviewer-approved ``render_allowed_hosts``), per-origin robots.txt (fail closed),
  GET only, redirects validated before the browser sees them, hard budgets (requests, bytes, redirects, time).
  The actual network fetch is ``SafeFetcher.fetch_once`` in the worker. The browser never talks to the network.
* WebSockets: an init script makes them fail visibly in every frame; Playwright's WebSocket routing, registered BEFORE
  any page exists, answers any that get past it WITHOUT ever connecting to a server (page and iframe sockets). Playwright
  does not route sockets opened from Web Workers: those are stopped by the browser having no name resolution
  (--host-resolver-rules) and by the container having no egress (the approved fallback layer). ``exposeNetwork`` (which would hand the browser the worker's network) is
  never used (a static test enforces it).
* Blocked optional assets (fonts, images, trackers) are recorded without failing the page. A blocked main
  document, or blocked scripts/XHR that leave the page empty, is a render failure (``RENDER_BLOCKED``).

``RequestBroker`` and ``RenderBudget`` contain all decisions and have no browser dependency, so they are unit-tested
without Chromium; ``PlaywrightRenderer`` is a thin adapter.
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterator, List, Optional, Protocol, Tuple, Union
from urllib.parse import urljoin, urlsplit

from app.brain.crawler.fetcher import FetchError, FetchResult, RobotsPolicy, SafeFetcher
from app.brain.crawler.url_policy import (
    UrlNotAllowed, host_matches_domain, is_restricted_domain, normalize_url, validate_url_syntax,
)
from app.core.config import settings
from app.core.logging import logger

# ---------------------------------------------------------------------------------------------- error codes
RENDER_DISABLED = "RENDER_DISABLED"                  # the source asked for rendering but it is switched off globally
RENDERER_UNAVAILABLE = "RENDERER_UNAVAILABLE"        # no renderer container / client library / limiter backend
RENDER_BUSY = "RENDER_BUSY"                          # too many concurrent renders
RENDER_TIMEOUT = "RENDER_TIMEOUT"
RENDER_CRASHED = "RENDER_CRASHED"
RENDER_BLOCKED = "RENDER_BLOCKED"                    # main document or essential resources were refused by policy
RENDER_BUDGET_EXCEEDED = "RENDER_BUDGET_EXCEEDED"    # per-page budget or the per-job rendered-page cap
RENDER_FAILED = "RENDER_FAILED"
RENDER_ERROR_CODES = frozenset({RENDER_DISABLED, RENDERER_UNAVAILABLE, RENDER_BUSY, RENDER_TIMEOUT, RENDER_CRASHED,
                                RENDER_BLOCKED, RENDER_BUDGET_EXCEEDED, RENDER_FAILED})

# Resource types whose loss can leave a page empty. Everything else (images, fonts, media, CSS, beacons ...) is optional.
ESSENTIAL_TYPES = frozenset({"document", "script", "xhr", "fetch"})
_REDIRECT_STATUS = (301, 302, 303, 307, 308)
# Hop-by-hop / transport headers are meaningless (or harmful) once the body has been decoded by httpx; cookies are never
# handed to the browser; HSTS / Alt-Svc must not leak into the browser's own network state.
_DROP_RESPONSE_HEADERS = frozenset({
    "set-cookie", "set-cookie2", "content-encoding", "content-length", "transfer-encoding", "connection", "keep-alive",
    "strict-transport-security", "alt-svc", "public-key-pins", "proxy-authenticate", "trailer", "upgrade",
})
_FORWARD_REQUEST_HEADERS = ("accept", "origin", "referer")     # never cookies, authorization or custom headers


class RenderError(Exception):
    """A render failed for ``code`` (one of RENDER_ERROR_CODES). The page is marked FAILED; the crawl continues."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


# ---------------------------------------------------------------------------------------------- policy + budget
@dataclass(frozen=True)
class RenderPolicy:
    """Which hosts the browser may load from. The source's own host follows the crawler's site rule (``www.`` ignored);
    every extra host is an EXACT lowercase hostname (no wildcards, no subdomain or ``www.`` twin matching)."""

    primary_host: str
    extra_hosts: Tuple[str, ...] = ()

    def host_allowed(self, host: str) -> bool:
        h = (host or "").strip().lower().rstrip(".")
        return host_matches_domain(h, self.primary_host) or h in self.extra_hosts

    @property
    def allowed_hosts(self) -> List[str]:
        return [self.primary_host, *self.extra_hosts]


@dataclass
class RenderBudget:
    """Per-page limits. Exceeding one aborts the render (RENDER_BUDGET_EXCEEDED / RENDER_TIMEOUT)."""

    max_requests: int
    max_bytes: int
    max_redirects: int
    deadline: float
    clock: Callable[[], float] = time.monotonic
    requests: int = 0
    bytes: int = 0
    redirects: int = 0

    @classmethod
    def from_settings(cls, clock: Callable[[], float] = time.monotonic) -> "RenderBudget":
        return cls(max_requests=settings.CRAWL_RENDER_MAX_SUBREQUESTS, max_bytes=settings.CRAWL_RENDER_MAX_BYTES,
                   max_redirects=settings.CRAWL_RENDER_MAX_REDIRECTS,
                   deadline=clock() + settings.CRAWL_RENDER_TIMEOUT_SECONDS, clock=clock)

    def check_time(self) -> None:
        if self.clock() > self.deadline:
            raise RenderError(RENDER_TIMEOUT, "The page did not finish rendering within the time limit.")

    def remaining_seconds(self) -> float:
        return max(0.0, self.deadline - self.clock())

    def remaining_bytes(self) -> int:
        return max(0, self.max_bytes - self.bytes)

    def charge_request(self) -> None:
        self.check_time()
        self.requests += 1
        if self.requests > self.max_requests:
            raise RenderError(RENDER_BUDGET_EXCEEDED, f"More than {self.max_requests} requests while rendering one page.")

    def charge_bytes(self, n: int) -> None:
        self.bytes += n
        if self.bytes > self.max_bytes:
            raise RenderError(RENDER_BUDGET_EXCEEDED, f"More than {self.max_bytes} bytes loaded while rendering one page.")

    def charge_redirect(self) -> None:
        self.redirects += 1
        if self.redirects > self.max_redirects:
            raise RenderError(RENDER_BUDGET_EXCEEDED, f"More than {self.max_redirects} redirects while rendering one page.")


# ---------------------------------------------------------------------------------------------- broker
@dataclass
class Fulfill:
    status: int
    headers: Dict[str, str]
    body: bytes


@dataclass
class Abort:
    code: str
    message: str


@dataclass
class BlockedRequest:
    url: str                # host + path only (query strings can carry tokens)
    resource_type: str
    code: str
    essential: bool
    main_document: bool = False


@dataclass
class RenderResult:
    html: bytes
    final_url: str
    status: int = 200
    requests: int = 0
    bytes: int = 0
    blocked: List[BlockedRequest] = field(default_factory=list)
    duration_seconds: float = 0.0


RobotsFor = Callable[[str, str], RobotsPolicy]     # (scheme, host) -> RobotsPolicy; cached; fails CLOSED


class RequestBroker:
    """Answers every request the browser makes. No Playwright types: a real adapter and a test fake share it."""

    def __init__(self, *, fetcher: SafeFetcher, policy: RenderPolicy, robots_for: RobotsFor, budget: RenderBudget,
                 document: Optional[FetchResult] = None, subrequest_delay: Optional[float] = None) -> None:
        self.fetcher, self.policy, self.robots_for, self.budget = fetcher, policy, robots_for, budget
        self.document = document                     # the page already fetched over plain HTTP: served without a 2nd request
        self.subrequest_delay = (settings.CRAWL_RENDER_SUBREQUEST_DELAY_SECONDS
                                 if subrequest_delay is None else subrequest_delay)
        self.blocked: List[BlockedRequest] = []
        self.fatal: Optional[RenderError] = None     # set by the adapter when a budget/time error aborted a request
        self.main_status: Optional[int] = None
        self._document_served = False

    # -- the one entry point ---------------------------------------------------------------------------------
    def handle(self, url: str, *, method: str = "GET", resource_type: str = "other", is_main_document: bool = False,
               request_headers: Optional[Dict[str, str]] = None) -> Union[Fulfill, Abort]:
        """Answer one browser request. Redirects are followed HERE, hop by hop, and the browser only ever receives the
        final response. A 3xx is never handed to the browser: Chromium would follow it through its own network stack,
        bypassing this broker (found by the Phase B spike; the renderer's lack of DNS/egress is what stopped it)."""
        essential = is_main_document or resource_type in ESSENTIAL_TYPES
        self.budget.charge_request()                                     # may raise RenderError (budget / time)
        if method.upper() != "GET":
            return self._block(url, resource_type, essential, is_main_document, "METHOD_NOT_ALLOWED",
                               f"{method.upper()} requests are never proxied (no forms, no POSTs).")
        current, hop = url, 0
        while True:
            refusal = self._admit(current, resource_type, essential, is_main_document, redirected=hop > 0)
            if refusal is not None:
                return refusal
            prefetched = self._prefetched(current, is_main_document) if hop == 0 else None
            if prefetched is not None:
                res = prefetched                                          # no network: we already hold this response
            else:
                try:
                    res = self.fetcher.fetch_once(
                        current, accept=(request_headers or {}).get("accept", "*/*"), allowed_hosts=self.policy.allowed_hosts,
                        headers=self._forwarded(request_headers), max_bytes=max(1, self.budget.remaining_bytes()),
                        min_interval=None if is_main_document else self.subrequest_delay)
                except FetchError as exc:
                    return self._block(url, resource_type, essential, is_main_document, exc.code, exc.message)
            self.budget.charge_bytes(len(res.body))
            if res.status_code not in _REDIRECT_STATUS:
                break
            location = res.headers.get("location")
            if not location:
                return self._block(url, resource_type, essential, is_main_document, "BAD_REDIRECT",
                                   "Redirect response without a Location header.")
            target = urljoin(current, location)
            if urlsplit(current).scheme == "https" and urlsplit(target).scheme == "http":
                return self._block(url, resource_type, essential, is_main_document, "REDIRECT_DOWNGRADE",
                                   "Redirect from https to http is not allowed.")
            self.budget.charge_redirect()                                # may raise RenderError (10 hops per page)
            current, hop = target, hop + 1
        if is_main_document:
            self.main_status = res.status_code
        headers = {k: v for k, v in res.headers.items() if k.lower() not in _DROP_RESPONSE_HEADERS | {"location"}}
        return Fulfill(res.status_code, headers, res.body)

    # -- helpers -----------------------------------------------------------------------------------------------
    def _admit(self, url: str, resource_type: str, essential: bool, is_main_document: bool,
               redirected: bool) -> Optional[Abort]:
        """Policy for ONE hop (the request itself or a redirect target): syntax/SSRF, restricted platforms, the exact-host
        allow-list and per-origin robots.txt. Returns an Abort, or None when the hop may be fetched."""
        try:
            parsed = validate_url_syntax(url)
        except UrlNotAllowed as exc:
            return self._block(url, resource_type, essential, is_main_document, exc.code, exc.message)
        if is_restricted_domain(parsed.host):
            return self._block(url, resource_type, essential, is_main_document, "APPROVED_ACCESS_ONLY",
                               f"'{parsed.host}' is an approved-access-only platform.")
        if not self.policy.host_allowed(parsed.host):
            code = "REDIRECT_OFF_DOMAIN" if redirected else "HOST_NOT_ALLOWED"
            return self._block(url, resource_type, essential, is_main_document, code,
                               f"Host '{parsed.host}' is not on this source's render allow-list.")
        robots = self.robots_for(parsed.scheme, parsed.host)
        if not robots.allowed(url):
            return self._block(url, resource_type, essential, is_main_document, "ROBOTS_DISALLOWED",
                               robots.note if robots.deny_all else "Disallowed by robots.txt.")
        return None

    def _prefetched(self, url: str, is_main_document: bool) -> Optional[FetchResult]:
        if not (is_main_document and self.document is not None and not self._document_served):
            return None
        try:
            same = normalize_url(url) == normalize_url(self.document.final_url)
        except ValueError:
            same = False
        if same:
            self._document_served = True
            return self.document
        return None

    @staticmethod
    def _forwarded(request_headers: Optional[Dict[str, str]]) -> Dict[str, str]:
        lowered = {k.lower(): v for k, v in (request_headers or {}).items()}
        return {k: lowered[k] for k in _FORWARD_REQUEST_HEADERS if k in lowered and k != "accept"}

    def _block(self, url: str, resource_type: str, essential: bool, is_main_document: bool, code: str,
               message: str) -> Abort:
        parts = urlsplit(url)
        shown = f"{parts.scheme}://{parts.netloc}{parts.path}"[:200]
        self.blocked.append(BlockedRequest(url=shown, resource_type=resource_type, code=code, essential=essential,
                                           main_document=is_main_document))
        logger.info(f"[render] blocked {resource_type} {shown} ({code})")
        return Abort(code, message)

    # -- evaluation after the browser finished ------------------------------------------------------------------
    def main_document_blocked(self) -> Optional[BlockedRequest]:
        return next((b for b in self.blocked if b.main_document), None)

    def essential_blocked(self) -> List[BlockedRequest]:
        return [b for b in self.blocked if b.essential and not b.main_document]

    def summary(self) -> Dict[str, object]:
        by_code: Dict[str, int] = {}
        for b in self.blocked:
            by_code[b.code] = by_code.get(b.code, 0) + 1
        return {"requests": self.budget.requests, "bytes": self.budget.bytes, "redirects": self.budget.redirects,
                "blocked": len(self.blocked), "blocked_by_code": by_code,
                "blocked_essential": len(self.essential_blocked())}


# ---------------------------------------------------------------------------------------------- renderer protocol
@dataclass
class RenderRequest:
    url: str                    # final URL of the already-fetched document
    broker: RequestBroker
    user_agent: str
    settle_seconds: float = 4.0


class JsRenderer(Protocol):
    def render(self, request: RenderRequest) -> RenderResult: ...


# ---------------------------------------------------------------------------------------------- concurrency limit
class RenderLimiter:
    """Cluster-wide cap on simultaneous renders (a Redis counter with a TTL so a crashed worker cannot leak slots)."""

    def __init__(self, redis_url: Optional[str] = None, max_concurrent: Optional[int] = None, ttl_seconds: int = 120,
                 key: str = "evolutyz:render:slots") -> None:
        self.redis_url = redis_url or settings.REDIS_URL
        self.max_concurrent = max_concurrent or settings.CRAWL_RENDER_MAX_CONCURRENT
        self.ttl, self.key = ttl_seconds, key

    @contextmanager
    def acquire(self) -> Iterator[None]:
        try:
            import redis

            client = redis.Redis.from_url(self.redis_url, socket_connect_timeout=3, socket_timeout=3)
            taken = int(client.incr(self.key))
            client.expire(self.key, self.ttl)
        except Exception as exc:
            raise RenderError(RENDERER_UNAVAILABLE, f"Render limiter unavailable ({exc.__class__.__name__}).") from exc
        if taken > self.max_concurrent:
            client.decr(self.key)
            raise RenderError(RENDER_BUSY, f"{self.max_concurrent} render(s) already running; try again later.")
        try:
            yield
        finally:
            try:
                client.decr(self.key)
            except Exception:                       # the TTL reclaims the slot
                pass


class NoLimiter:
    @contextmanager
    def acquire(self) -> Iterator[None]:
        yield


# Makes `new WebSocket(...)` fail visibly (error + close 1006) in EVERY frame before any page script runs, so sites that
# fall back to polling do so (the polling requests are brokered). Workers do not run init scripts: for them the WebSocket
# route (below) is the barrier, and the container's lack of egress is the last one.
WEBSOCKET_BLOCK_SCRIPT = """
(() => {
  class BlockedWebSocket extends EventTarget {
    constructor(url) {
      super();
      this.url = String(url); this.readyState = 3; this.protocol = ''; this.extensions = '';
      this.bufferedAmount = 0; this.binaryType = 'blob';
      this.onopen = this.onmessage = this.onerror = this.onclose = null;
      setTimeout(() => {
        const err = new Event('error');
        this.dispatchEvent(err); if (typeof this.onerror === 'function') this.onerror(err);
        const end = new CloseEvent('close', { code: 1006, reason: 'blocked by crawler policy', wasClean: false });
        this.dispatchEvent(end); if (typeof this.onclose === 'function') this.onclose(end);
      }, 0);
    }
    send() { throw new DOMException('WebSocket connections are blocked', 'InvalidStateError'); }
    close() {}
  }
  Object.defineProperty(BlockedWebSocket, 'CONNECTING', { value: 0 });
  Object.defineProperty(BlockedWebSocket, 'OPEN', { value: 1 });
  Object.defineProperty(BlockedWebSocket, 'CLOSING', { value: 2 });
  Object.defineProperty(BlockedWebSocket, 'CLOSED', { value: 3 });
  Object.defineProperty(window, 'WebSocket', { value: BlockedWebSocket, writable: false, configurable: false });
})();
"""


# ---------------------------------------------------------------------------------------------- Playwright adapter
class PlaywrightRenderer:  # pragma: no cover - needs the renderer container; covered by tests/renderer (real browser)
    """Thin adapter: connects to the isolated renderer container's Playwright server and routes EVERYTHING through the
    broker. It never calls ``route.continue_`` (so the browser cannot reach the network by any path) and never passes
    ``expose_network``."""

    def __init__(self, ws_endpoint: Optional[str] = None, *, limiter=None, connect_timeout_seconds: float = 10.0,
                 install_websocket_stub: bool = True) -> None:
        # ``install_websocket_stub=False`` exists ONLY so scripts/verify_renderer.py can prove the WebSocket ROUTE layer on
        # its own; production always keeps the stub (defence in depth).
        self.install_websocket_stub = install_websocket_stub
        self.ws_endpoint = ws_endpoint or settings.CRAWL_RENDERER_WS_ENDPOINT
        self.limiter = limiter if limiter is not None else RenderLimiter()
        self.connect_timeout_seconds = connect_timeout_seconds

    def render(self, request: RenderRequest) -> RenderResult:
        with self.limiter.acquire():
            return self._render(request)

    def _render(self, request: RenderRequest) -> RenderResult:
        try:
            from playwright.sync_api import Error as PwError, TimeoutError as PwTimeout, sync_playwright
        except ImportError as exc:
            raise RenderError(RENDERER_UNAVAILABLE, "The Playwright client library is not installed.") from exc
        broker, started = request.broker, time.monotonic()
        page_ref: List[object] = []

        def on_route(route, req) -> None:
            try:
                try:
                    main = bool(req.is_navigation_request() and page_ref and req.frame == page_ref[0].main_frame)
                except Exception:
                    main = False
                decision = broker.handle(req.url, method=req.method, resource_type=req.resource_type,
                                         is_main_document=main, request_headers=dict(req.headers))
            except RenderError as exc:
                broker.fatal = broker.fatal or exc
                route.abort("blockedbyclient")
                return
            except Exception as exc:                 # a bug must not open a path to the network
                broker.fatal = broker.fatal or RenderError(RENDER_FAILED, f"Request broker error ({exc.__class__.__name__}).")
                route.abort("blockedbyclient")
                return
            if isinstance(decision, Fulfill):
                route.fulfill(status=decision.status, headers=decision.headers, body=decision.body)
            else:
                route.abort("blockedbyclient")

        def block_websocket(ws) -> None:
            # NON-BLOCKING on purpose: in Playwright's sync API this handler runs on the dispatcher itself, so a blocking
            # call here (e.g. ws.close()) deadlocks. We never call connect_to_server(): the page's socket is answered by
            # this handler alone, so nothing is ever opened to a real server. Messages are dropped.
            ws.on_message(lambda _message: None)
            broker.blocked.append(BlockedRequest(url=ws.url.split("?")[0][:200], resource_type="websocket",
                                                 code="WEBSOCKET_BLOCKED", essential=False))

        try:
            with sync_playwright() as pw:
                try:
                    browser = pw.chromium.connect(self.ws_endpoint, timeout=self.connect_timeout_seconds * 1000)
                except Exception as exc:
                    raise RenderError(RENDERER_UNAVAILABLE,
                                      f"Could not reach the renderer ({exc.__class__.__name__}).") from exc
                context = None
                try:
                    context = browser.new_context(
                        user_agent=request.user_agent, java_script_enabled=True, accept_downloads=False,
                        service_workers="block", permissions=[], ignore_https_errors=False, locale="en-US",
                        viewport={"width": 1280, "height": 800})
                    if self.install_websocket_stub:
                        context.add_init_script(WEBSOCKET_BLOCK_SCRIPT)     # WebSocket fails visibly in every frame
                    context.route_web_socket("**/*", block_websocket)      # BEFORE any page exists (workers, other paths)
                    context.route("**/*", on_route)
                    page = context.new_page()
                    page_ref.append(page)
                    context.on("page", lambda p: p.close() if p is not page else None)   # popups are never allowed
                    timeout_ms = max(1, int(broker.budget.remaining_seconds() * 1000))
                    response = page.goto(request.url, wait_until="load", timeout=timeout_ms)
                    if broker.fatal is None and request.settle_seconds > 0:
                        try:
                            page.wait_for_load_state("networkidle", timeout=min(
                                int(request.settle_seconds * 1000), max(1, int(broker.budget.remaining_seconds() * 1000))))
                        except PwTimeout:
                            pass                                          # polling pages never go idle: use what we have
                    if broker.fatal is not None:
                        raise broker.fatal
                    html, final_url = page.content().encode("utf-8"), page.url
                    status = response.status if response is not None else 200
                finally:
                    try:
                        if context is not None:
                            context.close()          # kills the page's renderer process (a busy-looping page dies here)
                    finally:
                        browser.close()
        except RenderError:
            raise
        except PwTimeout as exc:
            if broker.fatal is not None:
                raise broker.fatal from exc
            raise RenderError(RENDER_TIMEOUT, "The page did not finish rendering within the time limit.") from exc
        except PwError as exc:
            if broker.fatal is not None:
                raise broker.fatal from exc
            blocked = broker.main_document_blocked()
            if blocked is not None:
                raise RenderError(RENDER_BLOCKED, f"The main document was blocked ({blocked.code}).") from exc
            text = str(exc)
            if any(k in text for k in ("crash", "Target closed", "has been closed", "disconnected")):
                raise RenderError(RENDER_CRASHED, "The browser crashed or was disconnected while rendering.") from exc
            raise RenderError(RENDER_FAILED, f"Rendering failed ({text.splitlines()[0][:120] if text else 'unknown'}).") from exc
        return RenderResult(html=html, final_url=final_url, status=status, requests=broker.budget.requests,
                            bytes=broker.budget.bytes, blocked=list(broker.blocked),
                            duration_seconds=time.monotonic() - started)
