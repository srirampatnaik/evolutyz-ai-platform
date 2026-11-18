"""Plain-text parser: strict UTF-8, paragraphs split on blank lines."""
import re

from app.core.config import settings
from app.brain.ingestion.types import Block, ExtractedDocument, ExtractionError

_PARA_SPLIT = re.compile(r"\n\s*\n")


def decode_text(data: bytes) -> str:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ExtractionError("TEXT_ENCODING", "The file is not valid UTF-8 text.") from exc
    if "\x00" in text:
        raise ExtractionError("TEXT_ENCODING", "The file contains binary data.")
    if len(text) > settings.INGESTION_MAX_EXTRACTED_CHARS:
        raise ExtractionError("TEXT_TOO_LARGE", "Extracted text exceeds the allowed size.")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def parse_text(data: bytes) -> ExtractedDocument:
    text = decode_text(data)
    blocks = [Block("paragraph", p.strip("\n")) for p in _PARA_SPLIT.split(text) if p.strip()]
    return ExtractedDocument(blocks=blocks, page_count=None, metadata={"parser": "text", "format": "txt"})
