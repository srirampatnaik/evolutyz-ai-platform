"""Crawl orchestration (runs inside the Celery worker; synchronous).

Seed URL -> domain validation -> robots.txt -> URL discovery (sitemaps, feeds, links) -> fetch ->
extract -> metadata -> dedupe/version -> EXISTING ingestion pipeline.

Failure isolation: every URL is processed in its own try/except and its own DB transaction; a failing
page is recorded on its ``web_pages`` row and never aborts the crawl. Only a rate-limit storm, the
time budget, or a missing permission stops a crawl early (recorded on the job).
"""
import hashlib
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Deque, Dict, List, Optional, Set, Tuple
from urllib.parse import urlsplit

from sqlalchemy import and_, case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging import logger
from app.brain.crawler.discovery import discover_feeds, discover_sitemaps
from app.brain.crawler.extractor import ExtractedPage, extract_page
from app.brain.crawler.fetcher import FetchError, FetchResult, RobotsPolicy, SafeFetcher, load_robots
from app.brain.crawler.pipeline import IngestOutcome, apply_page_metadata, ingest_extracted_page
from app.brain.crawler import recovery
from app.brain.crawler.renderer import (
    JsRenderer, PlaywrightRenderer, RENDER_BLOCKED, RENDER_BUDGET_EXCEEDED, RENDER_DISABLED, RENDER_FAILED,
    RENDERER_UNAVAILABLE, RenderBudget, RenderError, RenderPolicy, RenderRequest, RequestBroker,
)
from app.brain.crawler.url_policy import (
    UrlNotAllowed, builtin_exclusion, exclusion_reason, is_restricted_domain, normalize_host, normalize_url,
    same_site, validate_url_syntax,
)
from app.brain.ingestion.queue import enqueue_ingestion_job
from app.brain.ingestion.storage import FileStorage, get_storage
from app.database.session import SyncSessionLocal
from app.models.crawl import CrawlJob, CrawlJobStatus, PageStatus, WebPage
from app.models.knowledge import (
    ApprovalStatus, CrawlPolicy, CrawlStatus, Document, KnowledgeSource,
)

POLICY_BLOCK_CODES = {
    "SSRF_BLOCKED", "REDIRECT_OFF_DOMAIN", "REDIRECT_DOWNGRADE", "UNSUPPORTED_SCHEME", "PORT_NOT_ALLOWED",
    "APPROVED_ACCESS_ONLY", "SEARCH_ENGINE_RESULTS", "INVALID_URL", "CREDENTIALS_IN_URL",
}
HTML_TYPES = {"text/html", "application/xhtml+xml"}
MAX_CONSECUTIVE_RATE_LIMITS = 3


def _now() -> datetime:
    return datetime.now(timezone.utc)


def dedupe_key(url: str) -> str:
    p = urlsplit(url)
    return f"{normalize_host(p.hostname or '')}{p.path or '/'}?{p.query}"


def url_hash(url: str) -> str:
    return hashlib.sha256(dedupe_key(url).encode()).hexdigest()


@dataclass
class CrawlOptions:
    seed_urls: List[str] = field(default_factory=list)
    max_depth: int = 2
    max_pages: int = 50
    allowed_paths: List[str] = field(default_factory=list)
    excluded_paths: List[str] = field(default_factory=list)
    request_delay_seconds: float = 1.0
    follow_sitemaps: bool = True
    use_feeds: bool = True
    feed_urls: List[str] = field(default_factory=list)
    render_js: bool = False
    render_allowed_hosts: List[str] = field(default_factory=list)   # exact hosts the browser may load from
    max_duration_seconds: int = 1800

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "CrawlOptions":
        known = {k: v for k, v in (d or {}).items() if k in cls.__dataclass_fields__}
        opts = cls(**known)
        opts.max_depth = max(0, min(int(opts.max_depth), settings.CRAWL_HARD_MAX_DEPTH))
        opts.max_pages = max(1, min(int(opts.max_pages), settings.CRAWL_HARD_MAX_PAGES))
        opts.max_duration_seconds = min(int(opts.max_duration_seconds), settings.CRAWL_MAX_DURATION_SECONDS)
        return opts


@dataclass
class CrawlOutcome:
    job_id: uuid.UUID
    status: str            # a CrawlJobStatus value or SKIPPED
    stats: Dict[str, Any] = field(default_factory=dict)
    error_code: Optional[str] = None


class _Stop(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class CrawlEngine:
    def __init__(
        self, *, session_factory: Callable[[], Session] = SyncSessionLocal, fetcher: Optional[SafeFetcher] = None,
        storage: Optional[FileStorage] = None, enqueue: Optional[Callable[[uuid.UUID], str]] = None,
        renderer: Optional[JsRenderer] = None, clock: Callable[[], float] = time.monotonic,
        heartbeat_interval: Optional[float] = None,
    ) -> None:
        self.session_factory = session_factory
        self.fetcher = fetcher
        self.storage = storage
        self._enqueue_fn = enqueue
        self.renderer = renderer
        self.clock = clock
        self.heartbeat_interval = (settings.CRAWL_HEARTBEAT_INTERVAL_SECONDS
                                   if heartbeat_interval is None else heartbeat_interval)

    def enqueue(self, job_id: uuid.UUID) -> str:
        """Queue the EXISTING ingestion job (resolved lazily so tests/ops can swap the dispatcher)."""
        return (self._enqueue_fn or enqueue_ingestion_job)(job_id)

    # ================================================================== crawl job
    def run(self, job_id: uuid.UUID) -> CrawlOutcome:
        fetcher = self.fetcher or SafeFetcher()
        own_fetcher = self.fetcher is None
        try:
            with self.session_factory() as session:
                claim = self._claim(session, job_id)
                if claim.kind == "EXHAUSTED":
                    return CrawlOutcome(job_id, CrawlJobStatus.FAILED.value, {}, "MAX_ATTEMPTS_EXCEEDED")
                if claim.kind != "CLAIMED":
                    logger.info(f"[crawler] job {job_id} not claimable; skipping")
                    return CrawlOutcome(job_id, "SKIPPED")
                beat = _Heartbeat(self.session_factory, job_id, claim.token, self.heartbeat_interval)
                beat.start()
                try:
                    return self._crawl(session, job_id, claim.source_id, claim.options, fetcher, claim.token, beat)
                finally:
                    beat.stop()
        finally:
            if own_fetcher:
                fetcher.close()

    def _claim(self, session: Session, job_id: uuid.UUID) -> "_Claim":
        """Atomically take the job (QUEUED, or RUNNING-but-stale) and obtain a fresh lease token.

        Stale detection uses the heartbeat, so a live long-running crawl is never taken over. Taking over a
        stale job fences the previous worker out (its lease token no longer matches)."""
        token = uuid.uuid4().hex
        takeover = recovery.make_event("TAKEN_OVER", "worker", reason="previous worker stopped heart-beating")
        row = session.execute(
            update(CrawlJob).where(
                CrawlJob.id == job_id, CrawlJob.attempts < CrawlJob.max_attempts,
                (CrawlJob.status == CrawlJobStatus.QUEUED.value) | recovery.running_stale_clause())
            .values(status=CrawlJobStatus.RUNNING.value, attempts=CrawlJob.attempts + 1, started_at=func.now(),
                    heartbeat_at=func.now(), lease_token=token, finished_at=None, updated_at=func.now(),
                    events=case((CrawlJob.status == CrawlJobStatus.RUNNING.value, recovery.append_event(takeover)),
                                else_=CrawlJob.events))
            .returning(CrawlJob.source_id, CrawlJob.options)).first()
        if row is None:
            failed = session.execute(recovery.fail_statement(
                job_id, and_(CrawlJob.status == CrawlJobStatus.QUEUED.value, CrawlJob.attempts >= CrawlJob.max_attempts),
                "MAX_ATTEMPTS_EXCEEDED", "Maximum crawl attempts exceeded.",
                recovery.make_event("MAX_ATTEMPTS_EXCEEDED", "worker", reason="claim refused: attempts exhausted"))).first()
            if failed:
                session.execute(recovery.set_source_status(failed[1], CrawlStatus.FAILED, "Maximum crawl attempts exceeded."))
            session.commit()
            return _Claim("EXHAUSTED" if failed else "SKIPPED")
        session.execute(recovery.set_source_status(row[0], CrawlStatus.RUNNING))
        session.commit()
        return _Claim("CLAIMED", row[0], CrawlOptions.from_dict(row[1]), token)

    def _finish_job(self, session: Session, job_id: uuid.UUID, source_id: uuid.UUID, status: CrawlJobStatus,
                    stats: Dict[str, Any], token: str, code: Optional[str] = None,
                    message: Optional[str] = None) -> bool:
        """Write the final state, but ONLY while we still hold the lease. Returns False if the lease was lost
        (another worker recovered the job): then nothing is written and the new owner's state stands."""
        session.rollback()
        src_status = {CrawlJobStatus.COMPLETED: CrawlStatus.COMPLETED,
                      CrawlJobStatus.COMPLETED_WITH_ERRORS: CrawlStatus.COMPLETED_WITH_ERRORS,
                      CrawlJobStatus.FAILED: CrawlStatus.FAILED}[status]
        done = session.execute(update(CrawlJob).where(CrawlJob.id == job_id, CrawlJob.lease_token == token)
                               .values(status=status.value, stats=stats, error_code=code,
                                       last_error=(message or "")[:2000] or None, finished_at=func.now(),
                                       lease_token=None, updated_at=func.now()).returning(CrawlJob.id)).first()
        if done is None:
            session.rollback()
            logger.warning(f"[crawler] job {job_id} lease lost before completion; leaving state to the new owner")
            return False
        session.execute(update(KnowledgeSource).where(KnowledgeSource.id == source_id).values(
            crawl_status=src_status.value, crawl_error=(message or "")[:2000] or None, last_crawled_at=func.now()))
        session.commit()
        return True

    def _crawl(self, session: Session, job_id: uuid.UUID, source_id: uuid.UUID, opts: CrawlOptions,
               fetcher: SafeFetcher, token: str, beat: "_Heartbeat") -> CrawlOutcome:
        stats: Dict[str, Any] = {k: 0 for k in (
            "pages_discovered", "pages_fetched", "pages_new_or_changed", "pages_unchanged", "pages_skipped",
            "pages_blocked", "pages_failed", "urls_excluded", "external_links_skipped",
            "external_pages_registered", "sitemap_urls", "feed_urls", "sitemaps_fetched",
        "pages_rendered", "render_blocked_assets")}
        stats["notes"] = []
        source = session.get(KnowledgeSource, source_id)
        try:
            self._check_permitted(source)
        except _Stop as stop:
            self._finish_job(session, job_id, source_id, CrawlJobStatus.FAILED, stats, token, stop.code, stop.message)
            return CrawlOutcome(job_id, CrawlJobStatus.FAILED.value, stats, stop.code)

        storage = self.storage or get_storage()
        host, scheme = source.domain, urlsplit(source.source_url).scheme or "https"
        ctx = _Ctx(source=source, opts=opts, host=host, scheme=scheme, allowed_hosts=[host],
                   created_by=self._job_creator(session, job_id), storage=storage, fetcher=fetcher,
                   started=self.clock(), external_hosts=self._approved_hosts(session, source))
        fetcher.default_interval = max(fetcher.default_interval, opts.request_delay_seconds)
        error_code: Optional[str] = None
        message: Optional[str] = None
        try:
            ctx.robots = load_robots(fetcher, scheme, host, ctx.allowed_hosts)
            stats["notes"].append(ctx.robots.note)
            if ctx.robots.crawl_delay:
                fetcher.host_interval[host] = min(ctx.robots.crawl_delay, 30.0)
            frontier = self._seed_frontier(ctx, stats)
            self._save_progress(session, job_id, stats, token, beat)
            while frontier and stats["pages_fetched"] + stats["pages_blocked"] < opts.max_pages:
                if self.clock() - ctx.started > opts.max_duration_seconds:
                    raise _Stop("TIME_LIMIT", "Crawl time budget exhausted; remaining URLs were not visited.")
                url, depth, via = frontier.popleft()
                self._process_url(session, ctx, stats, frontier, url, depth, via)
                self._save_progress(session, job_id, stats, token, beat)
        except _Stop as stop:
            if stop.code == "LEASE_LOST":   # another worker took the job over: stop WITHOUT touching its state
                logger.warning(f"[crawler] job {job_id}: {stop.message}")
                return CrawlOutcome(job_id, "ABANDONED", stats, "LEASE_LOST")
            error_code, message = stop.code, stop.message
        except Exception as exc:   # defensive: a bug must not leave the job RUNNING forever
            logger.exception(f"[crawler] job {job_id} aborted")
            error_code, message = "CRAWL_ABORTED", f"{exc.__class__.__name__}: {str(exc)[:300]}"
            stats["notes"].append(message)

        errors = stats["pages_failed"]
        if error_code and error_code != "CRAWL_ABORTED":
            status = CrawlJobStatus.COMPLETED_WITH_ERRORS
        elif error_code:
            status = CrawlJobStatus.FAILED
        elif stats["pages_fetched"] == 0 and stats["pages_blocked"] == 0 and errors > 0:
            status, error_code, message = CrawlJobStatus.FAILED, "NO_PAGES_FETCHED", "No page could be fetched."
        elif errors:
            status = CrawlJobStatus.COMPLETED_WITH_ERRORS
            message = f"{errors} page(s) failed; see /sources/{{id}}/pages?status=FAILED"
        else:
            status = CrawlJobStatus.COMPLETED
        if not self._finish_job(session, job_id, source_id, status, stats, token, error_code, message):
            return CrawlOutcome(job_id, "ABANDONED", stats, "LEASE_LOST")
        return CrawlOutcome(job_id, status.value, stats, error_code)

    # ================================================================== helpers
    @staticmethod
    def _check_permitted(source: Optional[KnowledgeSource]) -> None:
        if source is None:
            raise _Stop("SOURCE_NOT_FOUND", "Source no longer exists.")
        if source.approval_status != ApprovalStatus.APPROVED.value:
            raise _Stop("CRAWL_NOT_PERMITTED", "Only explicitly approved sources can be crawled.")
        if source.crawl_policy != CrawlPolicy.AUTO.value or not source.domain or is_restricted_domain(source.domain):
            raise _Stop("APPROVED_ACCESS_ONLY", "This source is approved-access-only and is never fetched automatically.")
        if not source.source_url:
            raise _Stop("CRAWL_NOT_PERMITTED", "Source has no URL.")

    @staticmethod
    def _job_creator(session: Session, job_id: uuid.UUID) -> str:
        return session.execute(select(CrawlJob.created_by).where(CrawlJob.id == job_id)).scalar_one()

    @staticmethod
    def _approved_hosts(session: Session, source: KnowledgeSource) -> Dict[str, uuid.UUID]:
        """Other APPROVED sources in the same brand scope: the only external domains a link may be registered for."""
        rows = session.execute(select(KnowledgeSource.id, KnowledgeSource.domain).where(
            KnowledgeSource.scope_key == source.scope_key, KnowledgeSource.id != source.id,
            KnowledgeSource.approval_status == ApprovalStatus.APPROVED.value,
            KnowledgeSource.crawl_policy == CrawlPolicy.AUTO.value, KnowledgeSource.domain.is_not(None))).all()
        return {normalize_host(d): sid for sid, d in rows if d and not is_restricted_domain(d)}

    def _save_progress(self, session: Session, job_id: uuid.UUID, stats: Dict[str, Any], token: str,
                       beat: "_Heartbeat") -> None:
        """Persist counters + beat the heart, conditional on the lease. 0 rows => the lease was lost."""
        done = session.execute(update(CrawlJob).where(
            CrawlJob.id == job_id, CrawlJob.lease_token == token, CrawlJob.status == CrawlJobStatus.RUNNING.value)
            .values(stats=dict(stats), heartbeat_at=func.now(), updated_at=func.now()).returning(CrawlJob.id)).first()
        session.commit()
        if done is None or beat.lost.is_set():
            raise _Stop("LEASE_LOST", "The crawl lease was taken over by another worker; stopping this worker.")

    def _seed_frontier(self, ctx: "_Ctx", stats: Dict[str, Any]) -> Deque[Tuple[str, int, str]]:
        frontier: Deque[Tuple[str, int, str]] = deque()
        seen = ctx.seen

        def add(url: str, depth: int, via: str, is_seed: bool = False) -> None:
            """The one place every candidate URL (seed, sitemap, feed, link, canonical) enters the frontier."""
            try:
                norm = normalize_url(url)
            except ValueError:
                return
            key = dedupe_key(norm)
            if key in seen or key in ctx.excluded_seen:
                return
            reason = self._exclusion(ctx, norm, is_seed or key in ctx.seed_keys)
            if reason:
                ctx.excluded_seen.add(key)
                stats["urls_excluded"] += 1
                if is_seed:
                    stats["notes"].append(f"seed excluded ({reason}): {norm}")
                return
            if is_seed:
                ctx.seed_keys.add(key)
            seen.add(key)
            frontier.append((norm, depth, via))

        ctx.add = add   # (set before seeding so every discovery path uses the same filter)
        for seed in (ctx.opts.seed_urls or [ctx.source.source_url]):
            add(seed, 0, "SEED", is_seed=True)

        robots = ctx.robots
        if ctx.opts.follow_sitemaps and not robots.deny_all:
            sitemap_urls = [u for u in robots.sitemaps if same_site(u, ctx.host)] or \
                           [f"{ctx.scheme}://{ctx.host}/sitemap.xml"]
            found = discover_sitemaps(ctx.fetcher, sitemap_urls, ctx.allowed_hosts)
            stats["sitemaps_fetched"] = found.sitemaps_fetched
            stats["sitemap_urls"] = len(found.urls)
            if found.errors:
                stats["notes"].append(f"sitemap issues: {found.errors[:3]}")
            for d in found.urls:
                add(d.url, 1, "SITEMAP")
        if ctx.opts.use_feeds and ctx.opts.feed_urls and not robots.deny_all:
            feeds = discover_feeds(ctx.fetcher, [u for u in ctx.opts.feed_urls if same_site(u, ctx.host)], ctx.allowed_hosts)
            stats["feed_urls"] = len(feeds.urls)
            for d in feeds.urls:
                add(d.url, 1, "FEED")
        stats["pages_discovered"] = len(seen)
        return frontier

    @staticmethod
    def _exclusion(ctx: "_Ctx", url: str, is_seed: bool) -> Optional[str]:
        return exclusion_reason(url, ctx.opts.excluded_paths, ctx.opts.allowed_paths, is_seed=is_seed)

    # ------------------------------------------------------------------ one URL
    def _process_url(self, session: Session, ctx: "_Ctx", stats: Dict[str, Any], frontier, url: str, depth: int,
                     via: str) -> None:
        is_seed = dedupe_key(url) in ctx.seed_keys
        # Policy checks that never need the network.
        try:
            validate_url_syntax(url)
        except UrlNotAllowed as exc:
            stats["urls_excluded"] += 1
            return   # syntactically invalid / non-public URLs are dropped without creating rows
        if not same_site(url, ctx.host):
            stats["external_links_skipped"] += 1
            return
        if self._exclusion(ctx, url, is_seed):   # same rule as discovery (defence in depth)
            stats["urls_excluded"] += 1
            return
        if not ctx.robots.allowed(url):
            page = self._upsert_page(session, ctx, url, depth, via)
            self._mark(page, PageStatus.BLOCKED, "ROBOTS_DISALLOWED",
                       "Disallowed by robots.txt." if not ctx.robots.deny_all else ctx.robots.note)
            session.commit()
            stats["pages_blocked"] += 1
            return

        page = self._upsert_page(session, ctx, url, depth, via)
        try:
            self._fetch_and_ingest(session, ctx, stats, frontier, page, url, depth)
        except _Stop:
            raise
        except Exception as exc:   # isolate: one bad page never kills the crawl
            logger.exception(f"[crawler] unexpected error on {url}")
            session.rollback()
            page = session.get(WebPage, page.id)
            self._mark(page, PageStatus.FAILED, "UNEXPECTED_ERROR", f"{exc.__class__.__name__}: {str(exc)[:300]}")
            session.commit()
            stats["pages_failed"] += 1

    def _fetch_and_ingest(self, session, ctx, stats, frontier, page: WebPage, url: str, depth: int,
                          force: bool = False, harvest_links: bool = True) -> Optional[IngestOutcome]:
        headers = {}
        rendering_active = ctx.opts.render_js and settings.CRAWL_JS_RENDERING_ENABLED
        if not rendering_active:   # render sources never use conditional GET: a 304 on the shell proves nothing
            if page.etag and page.status in (PageStatus.INGESTED.value, PageStatus.UNCHANGED.value):
                headers["If-None-Match"] = page.etag
            if page.last_modified_header and page.status in (PageStatus.INGESTED.value, PageStatus.UNCHANGED.value):
                headers["If-Modified-Since"] = page.last_modified_header
        page.fetch_attempts += 1
        page.last_fetched_at = _now()
        try:
            res = ctx.fetcher.fetch(url, allowed_hosts=ctx.allowed_hosts, headers=headers)
        except FetchError as exc:
            status = PageStatus.BLOCKED if exc.code in POLICY_BLOCK_CODES else PageStatus.FAILED
            self._mark(page, status, exc.code, exc.message, http_status=exc.status_code)
            session.commit()
            stats["pages_blocked" if status == PageStatus.BLOCKED else "pages_failed"] += 1
            if exc.code == "RATE_LIMITED":
                ctx.rate_limited += 1
                if ctx.rate_limited >= MAX_CONSECUTIVE_RATE_LIMITS:
                    raise _Stop("RATE_LIMITED_ABORT", "Stopped: the server kept rate limiting (HTTP 429). Retry later.")
            return None
        ctx.rate_limited = 0
        stats["pages_fetched"] += 1
        page.http_status = res.status_code

        if res.status_code == 304:
            self._mark(page, PageStatus.UNCHANGED, None, None)
            session.commit()
            stats["pages_unchanged"] += 1
            return IngestOutcome("UNCHANGED")
        if res.status_code in (401, 403):
            self._mark(page, PageStatus.BLOCKED, f"ACCESS_DENIED_{res.status_code}",
                       f"HTTP {res.status_code}: access restricted (never bypassed).", http_status=res.status_code)
            session.commit(); stats["pages_blocked"] += 1; stats["pages_fetched"] -= 1   # no content received
            return None
        if res.status_code >= 400:
            self._mark(page, PageStatus.FAILED, f"HTTP_{res.status_code}", f"HTTP {res.status_code}.",
                       http_status=res.status_code)
            session.commit(); stats["pages_failed"] += 1
            return None
        ctype = res.content_type or ("text/html" if res.body.lstrip()[:1] == b"<" else "")
        if ctype not in HTML_TYPES:
            self._mark(page, PageStatus.SKIPPED, "UNSUPPORTED_CONTENT_TYPE", f"Content type '{res.content_type}' is not HTML.")
            session.commit(); stats["pages_skipped"] += 1
            return None
        if "noindex" in res.headers.get("x-robots-tag", "").lower():
            self._mark(page, PageStatus.SKIPPED, "NOINDEX", "X-Robots-Tag: noindex.")
            session.commit(); stats["pages_skipped"] += 1
            return None

        page.etag = (res.headers.get("etag") or "")[:300] or None
        page.last_modified_header = (res.headers.get("last-modified") or "")[:100] or None
        extracted = extract_page(res.body, res.final_url, res.headers.get("last-modified"))
        if extracted.text_length < settings.CRAWL_MIN_CONTENT_CHARS and ctx.opts.render_js:
            rendered = self._render_page(session, ctx, stats, page, url, res)
            if rendered is None:
                return None                      # the page was marked (disabled / failed) by _render_page
            extracted, res = rendered

        refusal = self._refusal(extracted)
        if refusal:
            code, message, status = refusal
            self._mark(page, status, code, message)
            session.commit()
            stats["pages_blocked" if status == PageStatus.BLOCKED else "pages_skipped"] += 1
            return None

        outcome = self._ingest(session, ctx, stats, frontier, page, extracted, res, depth, force=force)
        if harvest_links and outcome is not None and not extracted.nofollow:
            self._harvest_links(session, ctx, stats, frontier, extracted, depth)
        return outcome

    # ------------------------------------------------------------------ JavaScript rendering (fallback only)
    def _get_renderer(self) -> Optional[JsRenderer]:
        if self.renderer is None and settings.CRAWL_JS_RENDERING_ENABLED and settings.CRAWL_RENDERER_WS_ENDPOINT:
            self.renderer = PlaywrightRenderer()
        return self.renderer

    @staticmethod
    def _robots_for_origin(ctx: "_Ctx", scheme: str, host: str) -> RobotsPolicy:
        """Per-origin robots.txt for the browser's requests. The source's own host reuses the crawl's policy; every
        extra host is fetched once per job and FAILS CLOSED (unreachable / 401 / 403 / 5xx => deny all)."""
        if same_site(f"{scheme}://{host}/", ctx.host):
            return ctx.robots
        key = f"{scheme}://{host}"
        if key not in ctx.render_robots:
            ctx.render_robots[key] = load_robots(ctx.fetcher, scheme, host, [host])
        return ctx.render_robots[key]

    def _render_failed(self, session: Session, stats: Dict[str, Any], page: WebPage, url: str, code: str,
                       message: str, http_status: Optional[int] = None) -> None:
        self._mark(page, PageStatus.FAILED, code, message, http_status=http_status)
        session.commit()
        stats["pages_failed"] += 1
        stats["notes"].append(f"render failed ({code}) for {url}")
        return None

    def _render_page(self, session: Session, ctx: "_Ctx", stats: Dict[str, Any], page: WebPage, url: str,
                     res: FetchResult) -> Optional[Tuple[ExtractedPage, FetchResult]]:
        """Plain HTTP gave (almost) no text and the source asked for rendering. Returns the rendered extraction and
        a FetchResult carrying the rendered HTML, or None after marking the page. Every failure counts into
        ``pages_failed`` (=> COMPLETED_WITH_ERRORS) except RENDER_DISABLED, which is a deliberate skip."""
        if not settings.CRAWL_JS_RENDERING_ENABLED:
            self._mark(page, PageStatus.SKIPPED, RENDER_DISABLED,
                       "The page needs JavaScript rendering, but rendering is disabled.")
            session.commit()
            stats["pages_skipped"] += 1
            return None
        if ctx.rendered_pages >= settings.CRAWL_RENDER_MAX_PAGES_PER_JOB:     # runtime cap, enforced per job
            return self._render_failed(session, stats, page, url, RENDER_BUDGET_EXCEEDED,
                                       f"Rendered-page cap reached ({settings.CRAWL_RENDER_MAX_PAGES_PER_JOB} per crawl).",
                                       res.status_code)
        renderer = self._get_renderer()
        if renderer is None:
            return self._render_failed(session, stats, page, url, RENDERER_UNAVAILABLE,
                                       "No renderer is configured.", res.status_code)
        ctx.rendered_pages += 1
        extra = tuple(sorted({h.strip().lower().rstrip(".") for h in (ctx.opts.render_allowed_hosts or [])
                              if isinstance(h, str) and h.strip()}))
        broker = RequestBroker(
            fetcher=ctx.fetcher, policy=RenderPolicy(primary_host=ctx.host, extra_hosts=extra),
            robots_for=lambda scheme, host: self._robots_for_origin(ctx, scheme, host),
            budget=RenderBudget.from_settings(), document=res)
        try:
            result = renderer.render(RenderRequest(url=res.final_url, broker=broker, user_agent=ctx.fetcher.user_agent,
                                                   settle_seconds=settings.CRAWL_RENDER_SETTLE_SECONDS))
        except RenderError as exc:
            return self._render_failed(session, stats, page, url, exc.code, exc.message, res.status_code)
        except Exception as exc:   # a renderer bug fails this page only
            logger.exception(f"[crawler] renderer error on {url}")
            return self._render_failed(session, stats, page, url, RENDER_FAILED,
                                       f"Renderer error ({exc.__class__.__name__}).", res.status_code)
        stats["pages_rendered"] += 1
        stats["render_blocked_assets"] += len(result.blocked)
        final_url = result.final_url if same_site(result.final_url, ctx.host) else res.final_url
        extracted = extract_page(result.html, final_url, res.headers.get("last-modified"), prefer_h1=True)
        extracted.method = "playwright"
        essential = broker.essential_blocked()
        if extracted.text_length < settings.CRAWL_MIN_CONTENT_CHARS and essential:
            codes = sorted({b.code for b in essential})
            return self._render_failed(session, stats, page, url, RENDER_BLOCKED,
                                       f"Essential resources were blocked ({', '.join(codes)}) and the page stayed empty.",
                                       res.status_code)
        rendered = FetchResult(url=res.url, final_url=final_url, status_code=res.status_code, headers=res.headers,
                               body=result.html, redirects=res.redirects)
        return extracted, rendered

    @staticmethod
    def _refusal(ex: ExtractedPage):
        """Pages we must not (or cannot usefully) ingest. Login walls and bot checks are NEVER bypassed."""
        if ex.bot_challenge and ex.text_length < 800:
            return "BOT_CHECK", "Bot/CAPTCHA challenge detected; not bypassed.", PageStatus.BLOCKED
        if ex.login_wall and ex.text_length < 400:
            return "LOGIN_REQUIRED", "Login wall detected; not bypassed.", PageStatus.BLOCKED
        if ex.noindex:
            return "NOINDEX", "Page asks not to be indexed (meta robots noindex).", PageStatus.SKIPPED
        if ex.text_length < settings.CRAWL_MIN_CONTENT_CHARS:
            return "EMPTY_PAGE", "No usable main content could be extracted.", PageStatus.SKIPPED
        return None

    def _ingest(self, session, ctx, stats, frontier, page: WebPage, ex: ExtractedPage, res: FetchResult,
                depth: int, force: bool = False) -> Optional[IngestOutcome]:
        page.canonical_url = ex.canonical_url
        # canonical pointing at a DIFFERENT same-site URL: that URL is the preferred page; skip this duplicate
        if ex.canonical_url and dedupe_key(ex.canonical_url) != dedupe_key(res.final_url) \
                and dedupe_key(ex.canonical_url) != dedupe_key(page.url) and same_site(ex.canonical_url, ctx.host):
            apply_page_metadata(page, ex, res.final_url, res.redirects)
            self._mark(page, PageStatus.SKIPPED, "DUPLICATE_CANONICAL",
                       f"Canonical URL points elsewhere: {ex.canonical_url}")
            session.commit()
            stats["pages_skipped"] += 1
            if ctx.add is not None:   # make sure the preferred URL gets crawled (no-op if already known)
                ctx.add(ex.canonical_url, page.depth, "CANONICAL")
            return IngestOutcome("DUPLICATE_CANONICAL")
        outcome = ingest_extracted_page(
            session, page=page, source=ctx.source, extracted=ex, raw_html=res.body, final_url=res.final_url,
            redirects=res.redirects, fetched_at=page.last_fetched_at or _now(), created_by=ctx.created_by,
            storage=ctx.storage, enqueue=self.enqueue, force=force)
        key = {"NEW_REVISION": "pages_new_or_changed", "RESTORED": "pages_new_or_changed",
               "RETRIED": "pages_new_or_changed", "UNCHANGED": "pages_unchanged",
               "DUPLICATE_CONTENT": "pages_skipped"}[outcome.status]
        stats[key] += 1
        return outcome

    def _harvest_links(self, session, ctx, stats, frontier, ex: ExtractedPage, depth: int) -> None:
        for link in ex.links:
            host = urlsplit(link).hostname or ""
            if same_site(link, ctx.host):
                if depth < ctx.opts.max_depth and len(ctx.seen) < ctx.opts.max_pages * 20:
                    before = len(ctx.seen)
                    ctx.add(link, depth + 1, "LINK")   # exclusions (built-in + custom + allowed) applied inside
                    stats["pages_discovered"] += len(ctx.seen) - before
                continue
            # external: NEVER fetched here. Registered only if another APPROVED source in this scope owns the host.
            owner = ctx.external_hosts.get(normalize_host(host))
            if owner is None:
                stats["external_links_skipped"] += 1
                continue
            if builtin_exclusion(link) is None:
                self._register_external(session, ctx, stats, owner, link)

    def _register_external(self, session, ctx, stats, owner_source_id: uuid.UUID, link: str) -> None:
        owner = session.get(KnowledgeSource, owner_source_id)
        if owner is None or owner.scope_key != ctx.source.scope_key:
            return
        h = url_hash(link)
        exists = session.execute(select(WebPage.id).where(WebPage.source_id == owner.id, WebPage.url_hash == h)).first()
        if exists:
            return
        session.add(WebPage(source_id=owner.id, scope_key=owner.scope_key, url=link, url_hash=h,
                            domain=normalize_host(urlsplit(link).hostname or ""), depth=1, discovered_via="LINK",
                            status=PageStatus.DISCOVERED.value, page_metadata={"discovered_from_source": str(ctx.source.id)}))
        session.commit()
        stats["external_pages_registered"] += 1

    # ------------------------------------------------------------------ page rows
    def _upsert_page(self, session: Session, ctx: "_Ctx", url: str, depth: int, via: str) -> WebPage:
        h = url_hash(url)
        page = session.execute(select(WebPage).where(WebPage.source_id == ctx.source.id, WebPage.url_hash == h)).scalar_one_or_none()
        if page is None:
            try:
                with session.begin_nested():   # SAVEPOINT: a lost insert race must not poison the transaction
                    page = WebPage(source_id=ctx.source.id, scope_key=ctx.source.scope_key, url=url, url_hash=h,
                                   domain=normalize_host(urlsplit(url).hostname or ""), depth=depth, discovered_via=via,
                                   status=PageStatus.DISCOVERED.value, page_metadata={})
                    session.add(page)
            except IntegrityError:   # a concurrent reingest/crawl created the same page: use it
                page = session.execute(select(WebPage).where(
                    WebPage.source_id == ctx.source.id, WebPage.url_hash == h)).scalar_one()
        return page

    @staticmethod
    def _mark(page: WebPage, status: PageStatus, code: Optional[str], message: Optional[str],
              http_status: Optional[int] = None) -> None:
        page.status, page.error_code = status.value, code
        page.error_message = (message or "")[:2000] or None
        if http_status is not None:
            page.http_status = http_status

    # ================================================================== single page (reingest)
    def reingest_page(self, page_id: uuid.UUID, force: bool = False) -> Dict[str, Any]:
        fetcher = self.fetcher or SafeFetcher()
        own = self.fetcher is None
        try:
            with self.session_factory() as session:
                page = session.get(WebPage, page_id)
                if page is None:
                    return {"status": "NOT_FOUND"}
                source = session.get(KnowledgeSource, page.source_id)
                try:
                    self._check_permitted(source)
                except _Stop as stop:
                    self._mark(page, PageStatus.BLOCKED, stop.code, stop.message)
                    session.commit()
                    return {"status": "BLOCKED", "error_code": stop.code}
                stats: Dict[str, Any] = {k: 0 for k in ("pages_fetched", "pages_new_or_changed", "pages_unchanged",
                                                        "pages_skipped", "pages_blocked", "pages_failed", "urls_excluded",
                                                        "external_links_skipped", "pages_rendered",
                                                        "render_blocked_assets")}
                stats["notes"] = []
                scheme = urlsplit(source.source_url).scheme or "https"
                ctx = _Ctx(source=source, opts=CrawlOptions.from_dict(source.crawl_config or {}), host=source.domain,
                           scheme=scheme, allowed_hosts=[source.domain],
                           created_by=source.created_by, storage=self.storage or get_storage(), fetcher=fetcher,
                           started=self.clock(), external_hosts={})
                ctx.robots = load_robots(fetcher, scheme, source.domain, ctx.allowed_hosts)
                if ctx.robots.crawl_delay:
                    fetcher.host_interval[source.domain] = min(ctx.robots.crawl_delay, 30.0)
                reason = self._exclusion(ctx, page.url, page.discovered_via == "SEED")
                if reason:   # the source's CURRENT exclusions apply to reingest exactly as they do to crawling
                    self._mark(page, PageStatus.SKIPPED, reason, "Excluded by the source's crawl rules.")
                    session.commit()
                    return {"status": "SKIPPED", "error_code": reason}
                if not ctx.robots.allowed(page.url):
                    self._mark(page, PageStatus.BLOCKED, "ROBOTS_DISALLOWED", "Disallowed by robots.txt.")
                    session.commit()
                    return {"status": "BLOCKED", "error_code": "ROBOTS_DISALLOWED"}
                try:
                    outcome = self._fetch_and_ingest(session, ctx, stats, deque(), page, page.url, page.depth,
                                                     force=force, harvest_links=False)
                except _Stop as stop:
                    return {"status": "FAILED", "error_code": stop.code}
                session.refresh(page)
                return {"status": page.status, "error_code": page.error_code,
                        "outcome": outcome.status if outcome else None}
        finally:
            if own:
                fetcher.close()


@dataclass
class _Ctx:
    source: KnowledgeSource
    opts: CrawlOptions
    host: str
    scheme: str
    allowed_hosts: List[str]
    created_by: str
    storage: FileStorage
    fetcher: SafeFetcher
    started: float
    external_hosts: Dict[str, uuid.UUID]
    robots: RobotsPolicy = field(default_factory=RobotsPolicy)
    seen: Set[str] = field(default_factory=set)
    seed_keys: Set[str] = field(default_factory=set)
    excluded_seen: Set[str] = field(default_factory=set)
    rate_limited: int = 0
    add: Optional[Callable] = None
    rendered_pages: int = 0                                         # runtime cap: CRAWL_RENDER_MAX_PAGES_PER_JOB
    render_robots: Dict[str, RobotsPolicy] = field(default_factory=dict)   # per-origin, fail-closed, cached per job


@dataclass
class _Claim:
    kind: str                                   # CLAIMED | EXHAUSTED | SKIPPED
    source_id: Optional[uuid.UUID] = None
    options: Optional[CrawlOptions] = None
    token: Optional[str] = None


class _Heartbeat:
    """Background liveness beat for a RUNNING crawl job, fenced by the lease token.

    It keeps beating during long single operations (slow fetches, backoff sleeps), so a legitimately long
    crawl is never considered stale, while a dead worker (process gone => thread gone) stops beating.
    If an update touches 0 rows the lease was taken over: ``lost`` is set and the crawl stops."""

    def __init__(self, session_factory: Callable[[], Session], job_id: uuid.UUID, token: str, interval: float) -> None:
        self.session_factory, self.job_id, self.token, self.interval = session_factory, job_id, token, interval
        self.lost = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"crawl-heartbeat-{job_id}", daemon=True)

    def start(self) -> None:
        if self.interval > 0:
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                with self.session_factory() as session:
                    rows = session.execute(update(CrawlJob).where(
                        CrawlJob.id == self.job_id, CrawlJob.lease_token == self.token,
                        CrawlJob.status == CrawlJobStatus.RUNNING.value).values(heartbeat_at=func.now())).rowcount
                    session.commit()
                if rows == 0:
                    self.lost.set()
                    return
            except Exception as exc:   # transient DB error: keep trying; the timeout leaves plenty of slack
                logger.warning(f"[crawler] heartbeat for {self.job_id} failed: {exc.__class__.__name__}")
