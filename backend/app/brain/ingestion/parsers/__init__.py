"""Independent format parsers. Each takes raw bytes and returns an ``ExtractedDocument``."""
from typing import Callable

from app.brain.ingestion.parsers.docx import parse_docx
from app.brain.ingestion.parsers.markdown import parse_markdown
from app.brain.ingestion.parsers.pdf import parse_pdf
from app.brain.ingestion.parsers.text import parse_text
from app.brain.ingestion.types import ExtractedDocument, ExtractionError, FileKind

PARSERS = {
    FileKind.PDF: parse_pdf,
    FileKind.DOCX: parse_docx,
    FileKind.TXT: parse_text,
    FileKind.MARKDOWN: parse_markdown,
}


def get_parser(kind: FileKind) -> Callable[[bytes], ExtractedDocument]:
    try:
        return PARSERS[kind]
    except KeyError:
        raise ExtractionError("UNSUPPORTED_FORMAT", f"No parser for {kind}.")


__all__ = ["get_parser", "parse_pdf", "parse_docx", "parse_text", "parse_markdown", "PARSERS"]
