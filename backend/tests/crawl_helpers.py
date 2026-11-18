"""Helpers for crawler tests: a fake website (httpx.MockTransport), fake DNS/clock, source + job builders.

No test touches the real network. Hostnames resolve through an injected resolver; fictional brand
"TestCo" is used for content so no real Evolutyz facts are invented.
"""
import uuid
from typing import Callable, Dict, List, Optional, Union

import httpx

from app.brain.crawler.engine import CrawlEngine
from app.brain.crawler.fetcher import SafeFetcher
from app.brain.crawler.url_policy import UrlNotAllowed
from app.brain.ingestion.chunking import ChunkingConfig
from app.brain.ingestion.processor import process_ingestion_job
from app.core.config import settings
from app.database.session import SyncSessionLocal
from app.models.crawl import CrawlJob
from app.models.knowledge import KnowledgeSource

PUBLIC_IP = "93.184.216.34"
HOST = "www.testco.example"
BASE_URL = f"https://{HOST}/"
SMALL = ChunkingConfig(chunk_size=400, overlap=60)

LONG = ("TestCo builds reliable placeholder data platforms for enterprise customers across several industries. "
        "Our engineers focus on quality, security and measurable outcomes for every engagement. ")


def html_page(title: str, body: str, head: str = "", nav: bool = True, lang: str = "en") -> str:
    nav_html = ('<nav><a href="/">Home</a> <a href="/login">Login</a> <a href="/about">About</a></nav>' if nav else "")
    return (f'<html lang="{lang}"><head><title>{title}</title>{head}</head><body>{nav_html}'
            f'<main><h1>{title}</h1>{body}</main><footer>Copyright TestCo footer text</footer></body></html>')


def article(title: str, paragraphs: List[str], links: Optional[List[str]] = None, head: str = "") -> str:
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    if links:
        body += "<p>" + " ".join(f'<a href="{l}">link {i}</a>' for i, l in enumerate(links)) + "</p>"
    return html_page(title, body, head)


Route = Union[str, bytes, httpx.Response, Callable[[httpx.Request], httpx.Response]]


class FakeSite:
    """Serves canned responses keyed by (host, path[?query]); records every request that reaches 'the network'."""

    def __init__(self) -> None:
        self.routes: Dict[tuple, Route] = {}
        self.requests: List[dict] = []
        self.dns: Dict[str, List[str]] = {}
        self.transport = httpx.MockTransport(self._handle)

    def host(self, name: str, ip: str = PUBLIC_IP) -> "FakeSite":
        self.dns[name] = [ip]
        return self

    def add(self, path: str, body: Route = "", *, host: str = HOST, status: int = 200,
            ctype: str = "text/html; charset=utf-8", headers: Optional[dict] = None) -> "FakeSite":
        self.dns.setdefault(host, [PUBLIC_IP])
        if isinstance(body, (str, bytes)) or body is None:
            data = body.encode() if isinstance(body, str) else body
            body = httpx.Response(status, content=data, headers={"content-type": ctype, **(headers or {})})
        self.routes[(host, path)] = body
        return self

    def resolver(self, host: str, port: int) -> List[str]:
        if host not in self.dns:
            raise UrlNotAllowed("DNS_FAILURE", f"unknown host {host}")
        return self.dns[host]

    def _handle(self, request: httpx.Request) -> httpx.Response:
        host = request.headers.get("host", request.url.host)
        target = request.url.raw_path.decode()
        self.requests.append({"host": host, "target": target, "ip": request.url.host, "headers": dict(request.headers)})
        route = self.routes.get((host, target)) or self.routes.get((host, request.url.path))
        if route is None:
            return httpx.Response(404, text="not found", headers={"content-type": "text/plain"})
        return route(request) if callable(route) else route

    def hits(self, path: str, host: str = HOST) -> int:
        return sum(1 for r in self.requests if r["host"] == host and r["target"].split("?")[0] == path)


class FakeClock:
    def __init__(self) -> None:
        self.now, self.sleeps = 0.0, []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_fetcher(site: FakeSite, clock: Optional[FakeClock] = None, **kw) -> SafeFetcher:
    clock = clock or FakeClock()
    kw.setdefault("default_interval", 0.0)
    return SafeFetcher(transport=site.transport, resolver=site.resolver, sleep=clock.sleep, clock=clock, **kw)


def make_engine(site: FakeSite, storage_dir=None, *, inline: bool = False, clock: Optional[FakeClock] = None,
                queued: Optional[list] = None, renderer=None, heartbeat_interval: Optional[float] = None,
                **fetcher_kw) -> CrawlEngine:
    """Engine wired to the fake site. ``inline=True`` runs the EXISTING ingestion processor synchronously
    in place of Celery, so tests exercise the full existing pipeline."""
    from app.brain.ingestion.storage import LocalFileStorage

    clock = clock or FakeClock()
    storage = LocalFileStorage(str(storage_dir or settings.KNOWLEDGE_STORAGE_DIR))
    queued = queued if queued is not None else []

    def enqueue(job_id):
        queued.append(job_id)
        if inline:
            process_ingestion_job(job_id, storage=storage, chunking=SMALL)
        return f"test-task-{len(queued)}"

    return CrawlEngine(fetcher=make_fetcher(site, clock, **fetcher_kw), storage=storage, enqueue=enqueue,
                       renderer=renderer, clock=clock, heartbeat_interval=heartbeat_interval)


def make_source(*, domain: str = HOST, url: Optional[str] = None, scope: str = "corporate",
                trust: Optional[str] = "OFFICIAL_COMPANY", approved: bool = True, policy: str = "AUTO",
                stype: str = "COMPANY_WEBSITE", config: Optional[dict] = None, created_by: str = "erin",
                access: str = "PUBLIC") -> uuid.UUID:
    with SyncSessionLocal() as s:
        scope_type, _, product = scope.partition(":")
        src = KnowledgeSource(
            title=f"Source {domain}", source_type=stype, source_url=url or f"https://{domain}/", scope_key=scope,
            scope_type=scope_type, product_key=product or None, access_classification=access,
            approval_status="APPROVED" if approved else "PENDING", created_by=created_by, trust_class=trust,
            domain=domain, crawl_policy=policy, crawl_config=config)
        s.add(src)
        s.commit()
        return src.id


def make_job(source_id: uuid.UUID, created_by: str = "erin", **options) -> uuid.UUID:
    opts = {"max_depth": 2, "max_pages": 20, "request_delay_seconds": 0.0, **options}
    with SyncSessionLocal() as s:
        job = CrawlJob(source_id=source_id, status="QUEUED", options=opts, stats={}, created_by=created_by)
        s.add(job)
        s.commit()
        return job.id


def run_crawl(engine: CrawlEngine, source_id: uuid.UUID, **options):
    return engine.run(make_job(source_id, **options))


def pages(source_id: uuid.UUID) -> Dict[str, "object"]:
    from sqlalchemy import select

    from app.models.crawl import WebPage

    with SyncSessionLocal() as s:
        rows = s.execute(select(WebPage).where(WebPage.source_id == source_id)).scalars().all()
        for r in rows:
            s.expunge(r)
        return {r.url: r for r in rows}


def job_row(job_id: uuid.UUID) -> dict:
    """Plain snapshot of a crawl job (detached from any session)."""
    with SyncSessionLocal() as s:
        j = s.get(CrawlJob, job_id)
        return {c: getattr(j, c) for c in ("status", "attempts", "max_attempts", "lease_token", "heartbeat_at", "started_at",
                                           "queued_at", "finished_at", "error_code", "last_error", "events", "celery_task_id",
                                           "source_id", "stats")}


def age_job(job_id: uuid.UUID, *, status: Optional[str] = None, heartbeat_ago: Optional[int] = None,
            started_ago: Optional[int] = None, queued_ago: Optional[int] = None, attempts: Optional[int] = None,
            lease: Optional[str] = None, clear_heartbeat: bool = False) -> None:
    """Rewrite a job's liveness columns using the DATABASE clock (the same clock recovery decisions use)."""
    from sqlalchemy import text

    sets, params = [], {"id": job_id}
    for col, ago in (("heartbeat_at", heartbeat_ago), ("started_at", started_ago), ("queued_at", queued_ago)):
        if ago is not None:
            sets.append(f"{col} = now() - make_interval(secs => :{col}_s)")
            params[f"{col}_s"] = ago
    if clear_heartbeat:
        sets.append("heartbeat_at = NULL")
    if status:
        sets.append("status = :status"); params["status"] = status
    if attempts is not None:
        sets.append("attempts = :attempts"); params["attempts"] = attempts
    if lease is not None:
        sets.append("lease_token = :lease"); params["lease"] = lease
    with SyncSessionLocal() as s:
        s.execute(text(f"UPDATE crawl_jobs SET {', '.join(sets)} WHERE id = :id"), params)
        s.commit()


def plain(title: str, paragraphs: List[str], links=()) -> str:
    """A page WITHOUT the shared nav bar (whose /about link 404s) so crawl statistics are exact."""
    body = "".join(f"<p>{p}</p>" for p in paragraphs) + "".join(f'<p><a href="{l}">link</a></p>' for l in links)
    return html_page(title, body, nav=False)
