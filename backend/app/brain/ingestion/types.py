"""Plain data types shared by the ingestion stages (no DB or framework dependencies).

SECURITY: everything extracted from an uploaded document is UNTRUSTED DATA. It is stored and
chunked verbatim; it is never executed, templated, or treated as instructions to the platform.
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class FileKind(str, Enum):
    PDF = "PDF"
    DOCX = "DOCX"
    TXT = "TXT"
    MARKDOWN = "MARKDOWN"


@dataclass
class Block:
    """A unit of extracted text.

    kind: ``heading`` | ``paragraph`` | ``line`` (a raw visual line; only PDFs produce these and the
    cleaning stage assembles them into paragraphs after removing repeated headers/footers).
    """

    kind: str
    text: str
    level: int = 0                 # heading level (1 = top) when kind == "heading"
    page: Optional[int] = None     # 1-based page number when the format has pages


@dataclass
class ExtractedDocument:
    blocks: List[Block]
    page_count: Optional[int] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ChunkDraft:
    index: int
    content: str
    heading_path: List[str]
    page_start: Optional[int]
    page_end: Optional[int]
    metadata: Dict[str, Any] = field(default_factory=dict)


class ExtractionError(Exception):
    """Permanent, document-specific failure (corrupt, empty, encrypted, too large …).

    Retrying cannot fix it, so jobs fail immediately with ``code`` recorded.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class TransientIngestionError(Exception):
    """Infrastructure hiccup (database / storage). Safe to retry automatically."""
