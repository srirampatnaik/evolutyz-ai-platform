"""Test doubles for JavaScript rendering: a scripted 'browser' that sends its requests through the REAL RequestBroker
(and therefore the real SafeFetcher against the fake site), so policy decisions and 'what reached the network' are
asserted for real without Chromium."""
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from app.brain.crawler.fetcher import FetchResult
from app.brain.crawler.renderer import (
    Abort, Fulfill, RenderBudget, RenderError, RenderPolicy, RenderRequest, RenderResult, RequestBroker,
)
from app.brain.crawler.robots import parse_robots
from app.brain.crawler.fetcher import RobotsPolicy

SHELL = "<html><head><title>App</title></head><body><div id='app'></div><script src='/app.js'></script></body></html>"


def rendered_html(title: str = "Rendered Page", paragraphs: Optional[Sequence[str]] = None, links: Sequence[str] = ()) -> bytes:
    from tests.crawl_helpers import LONG, article

    return article(title, list(paragraphs or [LONG * 2]), links=list(links) or None).encode()


class FakeBrowser:
    """Simulates what a browser does on a page: request the document, then each scripted sub-request, then produce
    the DOM. Every request goes through ``request.broker.handle`` exactly like the Playwright route handler does."""

    def __init__(self, html: Optional[bytes] = None, subrequests: Sequence[Tuple[str, str]] = (), raises: Optional[Exception] = None,
                 on_render: Optional[Callable[["FakeBrowser", RenderRequest], None]] = None) -> None:
        self.html, self.subrequests, self.raises, self.on_render = html, list(subrequests), raises, on_render
        self.calls: List[str] = []
        self.decisions: List[object] = []

    def render(self, request: RenderRequest) -> RenderResult:
        self.calls.append(request.url)
        if self.raises is not None:
            raise self.raises
        broker = request.broker
        doc = broker.handle(request.url, resource_type="document", is_main_document=True)
        self.decisions.append(doc)
        if isinstance(doc, Abort):
            raise RenderError("RENDER_BLOCKED", f"The main document was blocked ({doc.code}).")
        for url, rtype in self.subrequests:
            self.decisions.append(broker.handle(url, resource_type=rtype))
        if self.on_render:
            self.on_render(self, request)
        return RenderResult(html=self.html if self.html is not None else rendered_html(), final_url=request.url,
                            requests=broker.budget.requests, bytes=broker.budget.bytes, blocked=list(broker.blocked))


def make_broker(site, *, primary: str, extra: Sequence[str] = (), document: Optional[FetchResult] = None,
                robots: Optional[Dict[str, str]] = None, budget: Optional[RenderBudget] = None, clock=None,
                subrequest_delay: float = 0.0, max_requests: int = 60, max_bytes: int = 15 * 1024 * 1024,
                max_redirects: int = 10) -> RequestBroker:
    """A broker wired to the fake site. ``robots`` maps host -> robots.txt body (missing host = no robots.txt rules)."""
    from tests.crawl_helpers import make_fetcher

    fetcher = make_fetcher(site)
    robots = robots or {}

    def robots_for(scheme: str, host: str) -> RobotsPolicy:
        body = robots.get(host)
        return RobotsPolicy(allow_all=True) if body is None else RobotsPolicy(parser=parse_robots(body))

    now = clock or (lambda: 0.0)
    budget = budget or RenderBudget(max_requests=max_requests, max_bytes=max_bytes, max_redirects=max_redirects,
                                    deadline=now() + 30.0, clock=now)
    return RequestBroker(fetcher=fetcher, policy=RenderPolicy(primary_host=primary, extra_hosts=tuple(extra)),
                         robots_for=robots_for, budget=budget, document=document, subrequest_delay=subrequest_delay)


def plain_page(title: str, paragraphs: Optional[Sequence[str]] = None, links: Sequence[str] = ()) -> str:
    """A page WITHOUT the shared nav bar (whose /about link 404s on the fake site) so failure counts are exact."""
    from tests.crawl_helpers import LONG, html_page

    body = "".join(f"<p>{x}</p>" for x in (paragraphs or [LONG * 2]))
    if links:
        body += "<p>" + " ".join(f'<a href="{l}">link {i}</a>' for i, l in enumerate(links)) + "</p>"
    return html_page(title, body, nav=False)
