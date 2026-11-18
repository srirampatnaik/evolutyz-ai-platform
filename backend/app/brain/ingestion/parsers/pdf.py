"""PDF parser (pypdf). Emits one ``line`` block per text line with its 1-based page number.

Cleaning later removes repeated headers/footers and assembles paragraphs. Headings are recovered
only where the PDF outline (bookmarks) names them. No OCR: scanned PDFs yield no text and are
rejected downstream as empty.
"""
import io
import re
from typing import Dict, Tuple

from app.core.config import settings
from app.brain.ingestion.types import Block, ExtractedDocument, ExtractionError

_WS = re.compile(r"\s+")


def _norm(s: str) -> str:
    return _WS.sub(" ", s).strip().lower()


def _outline_titles(reader) -> Dict[int, Dict[str, int]]:
    """{page_number: {normalised title: level}} from the PDF outline; best effort."""
    result: Dict[int, Dict[str, int]] = {}

    def walk(items, level: int) -> None:
        for item in items:
            if isinstance(item, list):
                walk(item, level + 1)
                continue
            try:
                page_no = reader.get_destination_page_number(item) + 1
                title = _norm(str(item.title))
            except Exception:
                continue
            if title:
                result.setdefault(page_no, {})[title] = min(level, 6)

    try:
        walk(reader.outline, 1)
    except Exception:
        return {}
    return result


def parse_pdf(data: bytes) -> ExtractedDocument:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            try:
                ok = reader.decrypt("")
            except Exception:
                ok = 0
            if not ok:
                raise ExtractionError("PDF_ENCRYPTED", "The PDF is password-protected and cannot be read.")
        page_count = len(reader.pages)
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError("PDF_UNREADABLE", f"The PDF could not be read ({exc.__class__.__name__}).") from exc

    if page_count == 0:
        raise ExtractionError("EMPTY_DOCUMENT", "The PDF has no pages.")
    if page_count > settings.INGESTION_MAX_PDF_PAGES:
        raise ExtractionError(
            "PDF_TOO_MANY_PAGES",
            f"The PDF has {page_count} pages; the limit is {settings.INGESTION_MAX_PDF_PAGES}.",
        )

    outline = _outline_titles(reader)
    blocks, failed_pages, total_chars = [], [], 0
    for idx in range(page_count):
        page_no = idx + 1
        try:
            text = reader.pages[idx].extract_text() or ""
        except Exception:
            failed_pages.append(page_no)
            continue
        total_chars += len(text)
        if total_chars > settings.INGESTION_MAX_EXTRACTED_CHARS:
            raise ExtractionError("TEXT_TOO_LARGE", "Extracted text exceeds the allowed size.")
        titles = outline.get(page_no, {})
        for line in text.splitlines():
            level = titles.get(_norm(line)) if line.strip() else None
            if level:
                blocks.append(Block("heading", line.strip(), level=level, page=page_no))
            else:
                blocks.append(Block("line", line.rstrip(), page=page_no))

    if failed_pages and len(failed_pages) == page_count:
        raise ExtractionError("PDF_UNREADABLE", "Text could not be extracted from any page.")
    meta = {"parser": "pypdf", "format": "pdf"}
    if failed_pages:
        meta["failed_pages"] = failed_pages
    return ExtractedDocument(blocks=blocks, page_count=page_count, metadata=meta)
