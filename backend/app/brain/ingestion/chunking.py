"""Configurable, heading-aware chunking.

* A new chunk always starts at a heading boundary; each chunk records its heading path.
* Chunks are filled sentence by sentence up to ``chunk_size`` characters (soft target) so sentences
  are only split when a single sentence is longer than the limit.
* ``overlap`` characters (whole trailing sentences) are repeated at the start of the next chunk
  within the same section.
* Page numbers are carried through (``page_start`` .. ``page_end``) when the format has pages.
"""
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings
from app.brain.ingestion.types import Block, ChunkDraft, ExtractedDocument

_ABBREVIATIONS = {
    "e.g", "i.e", "etc", "vs", "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "inc", "ltd", "co", "corp",
    "no", "fig", "approx", "dept", "est", "u.s", "u.k", "st", "vol", "cf",
}
_BOUNDARY = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9])")
_TRUST = {"trust": "untrusted_source_data"}


@dataclass(frozen=True)
class ChunkingConfig:
    chunk_size: int = 1200
    overlap: int = 150

    def __post_init__(self) -> None:
        if self.chunk_size < 100:
            raise ValueError("chunk_size must be at least 100 characters")
        if not 0 <= self.overlap < self.chunk_size // 2:
            raise ValueError("overlap must be >= 0 and less than half of chunk_size")

    @classmethod
    def from_settings(cls) -> "ChunkingConfig":
        return cls(settings.INGESTION_CHUNK_SIZE, settings.INGESTION_CHUNK_OVERLAP)


@dataclass
class _Piece:
    text: str
    page: Optional[int]
    para_start: bool  # first piece of a paragraph -> separated by a blank line


def split_sentences(text: str) -> List[str]:
    """Sentence splitter that avoids breaking after common abbreviations and initials."""
    parts, start = [], 0
    for m in _BOUNDARY.finditer(text):
        head = text[start:m.start() + 1]
        last = re.split(r"\s+", head.strip())[-1].rstrip(".!?\"')]").lower()
        if (head.rstrip().endswith(".") and (last in _ABBREVIATIONS or (len(last) == 1 and last.isalpha()))):
            continue
        parts.append(text[start:m.end()].strip())
        start = m.end()
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return [p for p in parts if p]


def _hard_split(text: str, limit: int) -> List[str]:
    """Split an over-long sentence at whitespace (falls back to a hard cut)."""
    out = []
    while len(text) > limit:
        cut = text.rfind(" ", 0, limit + 1)
        if cut < limit // 2:
            cut = limit
        out.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        out.append(text)
    return out


def _pieces(paragraphs: List[Tuple[str, Optional[int]]], limit: int) -> List[_Piece]:
    pieces: List[_Piece] = []
    for text, page in paragraphs:
        first = True
        for sentence in split_sentences(text) or [text]:
            for part in (_hard_split(sentence, limit) if len(sentence) > limit else [sentence]):
                pieces.append(_Piece(part, page, first))
                first = False
    return pieces


def _join(pieces: List[_Piece]) -> str:
    out = ""
    for i, p in enumerate(pieces):
        out += p.text if i == 0 else (("\n\n" if p.para_start else " ") + p.text)
    return out


def _section_chunks(paragraphs, heading_path, cfg: ChunkingConfig, first_index: int) -> List[ChunkDraft]:
    pieces = _pieces(paragraphs, cfg.chunk_size)
    chunks: List[ChunkDraft] = []
    current: List[_Piece] = []
    carried = 0  # number of leading pieces in `current` that are overlap from the previous chunk

    def emit() -> None:
        content = _join(current).strip()
        if not re.search(r"\w", content):
            return
        pages = [p.page for p in current if p.page is not None]
        chunks.append(
            ChunkDraft(
                index=first_index + len(chunks), content=content, heading_path=list(heading_path),
                page_start=min(pages) if pages else None, page_end=max(pages) if pages else None,
                metadata=dict(_TRUST),
            )
        )

    for piece in pieces:
        if current and len(_join(current + [piece])) > cfg.chunk_size and len(current) > carried:
            emit()
            overlap: List[_Piece] = []
            size = 0
            for p in reversed(current):  # whole trailing sentences up to `overlap` characters
                if size + len(p.text) > cfg.overlap:
                    break
                overlap.insert(0, p)
                size += len(p.text) + 1
            while overlap and len(_join(overlap + [piece])) > cfg.chunk_size:
                overlap.pop(0)
            current, carried = overlap, len(overlap)
        current.append(piece)
    if len(current) > carried or (current and not chunks):
        emit()
    return chunks


def chunk_document(doc: ExtractedDocument, cfg: Optional[ChunkingConfig] = None) -> List[ChunkDraft]:
    cfg = cfg or ChunkingConfig.from_settings()
    chunks: List[ChunkDraft] = []
    stack: List[Tuple[int, str]] = []
    paragraphs: List[Tuple[str, Optional[int]]] = []

    def flush() -> None:
        nonlocal paragraphs
        if paragraphs:
            chunks.extend(_section_chunks(paragraphs, [h for _, h in stack], cfg, len(chunks)))
        paragraphs = []

    for b in doc.blocks:
        if b.kind == "heading":
            flush()
            level = b.level  # 0 (e.g. DOCX Title) sits above level 1
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, b.text))
        elif b.kind == "paragraph" and b.text.strip():
            paragraphs.append((b.text, b.page))
    flush()
    return chunks
