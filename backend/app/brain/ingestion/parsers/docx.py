"""DOCX parser (python-docx): headings from paragraph styles, tables flattened to rows."""
import io
import re
from typing import Optional

from app.core.config import settings
from app.brain.ingestion.types import Block, ExtractedDocument, ExtractionError

_HEADING_STYLE = re.compile(r"^heading\s*(\d)$", re.I)


def _heading_level(style_name: str) -> Optional[int]:
    """None = not a heading. "Title" is level 0 so it stays ABOVE Heading 1 in the heading path."""
    name = (style_name or "").strip()
    if name.lower() == "title":
        return 0
    m = _HEADING_STYLE.match(name)
    return min(int(m.group(1)), 6) if m else None


def parse_docx(data: bytes) -> ExtractedDocument:
    try:
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        doc = Document(io.BytesIO(data))
        blocks, total = [], 0
        for child in doc.element.body.iterchildren():
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "p":
                para = Paragraph(child, doc)
                text = para.text.strip()
                if not text:
                    continue
                style = para.style.name if para.style is not None else ""
                level = _heading_level(style)
                blocks.append(Block("heading", text, level=level) if level is not None else Block("paragraph", text))
                total += len(text)
            elif tag == "tbl":
                table = Table(child, doc)
                for row in table.rows:
                    cells, seen = [], set()
                    for cell in row.cells:
                        if id(cell._tc) in seen:  # merged cells repeat the same element
                            continue
                        seen.add(id(cell._tc))
                        if cell.text.strip():
                            cells.append(cell.text.strip())
                    if cells:
                        row_text = " | ".join(cells)
                        blocks.append(Block("paragraph", row_text))
                        total += len(row_text)
            if total > settings.INGESTION_MAX_EXTRACTED_CHARS:
                raise ExtractionError("TEXT_TOO_LARGE", "Extracted text exceeds the allowed size.")
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError("DOCX_UNREADABLE", f"The DOCX could not be read ({exc.__class__.__name__}).") from exc
    return ExtractedDocument(blocks=blocks, page_count=None, metadata={"parser": "python-docx", "format": "docx"})
