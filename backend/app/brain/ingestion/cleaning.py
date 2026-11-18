"""Text cleaning: normalise whitespace, strip repeated page headers/footers, drop empty sections.

Deliberately conservative: it never rewrites wording, never strips product terminology, and never
interprets document text as instructions (content is untrusted data and is only normalised).
Hyphenation and casing are left untouched so terms like "multi-agent" survive intact.
"""
import math
import re
import unicodedata
from collections import defaultdict
from typing import Dict, List, Optional, Set

from app.brain.ingestion.types import Block, ExtractedDocument

# Zero-width / BOM / soft hyphen / bidi controls: invisible, never meaningful in marketing copy.
_INVISIBLE = dict.fromkeys(
    [0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x00AD, 0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E], None
)
_SPACES = re.compile(r"[ \t   -   　\f\v]+")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_BULLET = re.compile(r"^\s*(?:[•●▪‣⁃\-*–]|\d{1,3}[.)]|[a-z][.)])\s+", re.I)

HEADER_FOOTER_ZONE = 3       # candidate lines at the top / bottom of each page
HEADER_FOOTER_MIN_PAGES = 3  # need at least this many pages to judge repetition
HEADER_FOOTER_MIN_RATIO = 0.6
HEADER_FOOTER_MAX_LEN = 120


def normalize_text(text: str) -> str:
    """Normalise one block of text; keeps single newlines, collapses blank-line runs and spaces."""
    text = unicodedata.normalize("NFC", text).translate(_INVISIBLE)
    text = _CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    lines = [_SPACES.sub(" ", ln).strip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def _line_key(text: str) -> str:
    return re.sub(r"\d+", "#", _SPACES.sub(" ", text).strip().lower())


def _zone(non_empty: List[Block]) -> List[Block]:
    """Lines at the very top/bottom of a page. Proportional to page length so a short page's body
    is never mistaken for header/footer (zone <= 1/4 of the page at each end, max HEADER_FOOTER_ZONE)."""
    n = len(non_empty)
    if n < 2:
        return []
    z = min(HEADER_FOOTER_ZONE, max(1, n // 4))
    return non_empty[:z] + non_empty[-z:]


def _repeated_header_footer_keys(lines_by_page: Dict[int, List[Block]]) -> Set[str]:
    pages = [p for p, blocks in lines_by_page.items() if any(b.text.strip() for b in blocks)]
    if len(pages) < HEADER_FOOTER_MIN_PAGES:
        return set()
    counts: Dict[str, int] = defaultdict(int)
    for p in pages:
        zone = _zone([b for b in lines_by_page[p] if b.text.strip()])
        keys = {_line_key(b.text) for b in zone if len(b.text.strip()) <= HEADER_FOOTER_MAX_LEN}
        for k in keys:
            counts[k] += 1
    threshold = max(HEADER_FOOTER_MIN_PAGES, math.ceil(HEADER_FOOTER_MIN_RATIO * len(pages)))
    return {k for k, c in counts.items() if c >= threshold and k}


def _assemble_lines(line_blocks: List[Block], dropped: Set[int]) -> List[Block]:
    """Join consecutive text lines on one page into paragraphs (blank line or bullet = new paragraph)."""
    out: List[Block] = []
    cur: List[str] = []
    cur_page: Optional[int] = None

    def flush() -> None:
        nonlocal cur, cur_page
        if cur:
            out.append(Block("paragraph", " ".join(cur), page=cur_page))
        cur, cur_page = [], None

    for b in line_blocks:
        if id(b) in dropped:
            continue
        text = b.text.strip()
        if not text or (cur_page is not None and b.page != cur_page):
            flush()
        if not text:
            continue
        if cur and _BULLET.match(text):
            flush()
        cur_page = b.page if cur_page is None else cur_page
        cur.append(text)
    flush()
    return out


def clean_document(doc: ExtractedDocument) -> ExtractedDocument:
    # 1. normalise every block
    normalized: List[Block] = []
    for b in doc.blocks:
        text = normalize_text(b.text)
        if b.kind == "heading":
            text = " ".join(text.split())  # headings are single-line
        if text or b.kind == "line":
            normalized.append(Block(b.kind, text, b.level, b.page))

    # 2. PDF-style raw lines: remove repeated headers/footers, then assemble paragraphs
    removed = 0
    has_lines = any(b.kind == "line" for b in normalized)
    result: List[Block] = []
    if has_lines:
        by_page: Dict[int, List[Block]] = defaultdict(list)
        for b in normalized:
            if b.kind == "line":
                by_page[b.page or 0].append(b)
        repeated = _repeated_header_footer_keys(by_page)
        dropped: Set[int] = set()
        if repeated:
            for blocks in by_page.values():
                for x in _zone([x for x in blocks if x.text.strip()]):
                    if len(x.text) <= HEADER_FOOTER_MAX_LEN and _line_key(x.text) in repeated:
                        dropped.add(id(x))
        removed = len(dropped)
        run: List[Block] = []
        for b in normalized + [Block("heading", "")]:  # sentinel flushes the last run
            if b.kind == "line":
                run.append(b)
                continue
            result.extend(_assemble_lines(run, dropped))
            run = []
            if b.text:
                result.append(b)
    else:
        result = [b for b in normalized if b.text]

    # 3. drop empty sections: a heading with no body before the next same-or-higher heading / the end
    cleaned: List[Block] = []
    for i, b in enumerate(result):
        if b.kind == "heading":
            nxt = result[i + 1] if i + 1 < len(result) else None
            if nxt is None or (nxt.kind == "heading" and nxt.level <= b.level):
                continue
        cleaned.append(b)

    meta = dict(doc.metadata)
    meta["cleaning"] = {"header_footer_lines_removed": removed, "blocks_after_cleaning": len(cleaned)}
    return ExtractedDocument(blocks=cleaned, page_count=doc.page_count, metadata=meta)


def has_usable_text(doc: ExtractedDocument) -> bool:
    return any(b.kind == "paragraph" and re.search(r"\w", b.text) for b in doc.blocks)
