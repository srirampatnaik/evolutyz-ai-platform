"""Re-extract already-crawled web pages from their STORED rendered-HTML snapshots and ingest the result through the
existing versioning pipeline. No network access, no crawl, no rendering: it reads ``web_page_revisions.raw_storage_key``.

For each page with a current revision: extract with the current extractor (prefer_h1: the snapshots are rendered
pages), then ``ingest_extracted_page``. Changed text => a NEW revision and a NEW document that starts PENDING /
UNDETERMINED / PUBLIC_CRAWLED (approval and usage permission are never copied); when the new document is processed the
existing hook supersedes the old one (kept as history). Identical text => UNCHANGED, duplicate text => skipped.
Nothing here approves anything or changes a usage permission."""
import uuid
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.brain.crawler.extractor import extract_page
from app.brain.crawler.pipeline import ingest_extracted_page
from app.brain.ingestion.storage import FileStorage, StorageError
from app.models.crawl import WebPage, WebPageRevision
from app.models.knowledge import KnowledgeSource


@dataclass
class SnapshotResult:
    url: str
    outcome: str
    detail: str = ""


@dataclass
class SnapshotReport:
    results: List[SnapshotResult] = field(default_factory=list)

    def counts(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for r in self.results:
            out[r.outcome] = out.get(r.outcome, 0) + 1
        return out


def reingest_source_from_snapshots(session: Session, source_id: uuid.UUID, storage: FileStorage,
                                   enqueue: Callable[[uuid.UUID], str], *, created_by: str = "system:snapshot-reingest",
                                   only_urls: Optional[List[str]] = None) -> SnapshotReport:
    source = session.get(KnowledgeSource, source_id)
    if source is None:
        raise ValueError("unknown source")
    report = SnapshotReport()
    pages = session.execute(select(WebPage).where(WebPage.source_id == source_id).order_by(WebPage.url)).scalars().all()
    for page in pages:
        if only_urls and page.url not in only_urls:
            continue
        rev = session.execute(select(WebPageRevision).where(WebPageRevision.page_id == page.id, WebPageRevision.is_current.is_(True))
                              ).scalar_one_or_none()
        if rev is None or not rev.raw_storage_key:
            report.results.append(SnapshotResult(page.url, "NO_SNAPSHOT"))
            continue
        try:
            html = storage.get(rev.raw_storage_key)
            extracted = extract_page(html, page.url, prefer_h1=True)
            extracted.method = "playwright"
            if not extracted.markdown.strip():
                report.results.append(SnapshotResult(page.url, "EMPTY", "no usable text in the snapshot"))
                continue
            outcome = ingest_extracted_page(
                session, page=page, source=source, extracted=extracted, raw_html=html,
                final_url=(page.page_metadata or {}).get("final_url") or page.url,
                redirects=list((page.page_metadata or {}).get("redirects") or []), fetched_at=rev.fetched_at,
                created_by=created_by, storage=storage, enqueue=enqueue, force=False)
            report.results.append(SnapshotResult(page.url, outcome.status, str(outcome.document_id or "")))
        except StorageError as exc:
            session.rollback()
            report.results.append(SnapshotResult(page.url, "SNAPSHOT_UNREADABLE", str(exc)[:120]))
        except Exception as exc:     # one page never stops the others
            session.rollback()
            report.results.append(SnapshotResult(page.url, "FAILED", f"{type(exc).__name__}"))
    return report
