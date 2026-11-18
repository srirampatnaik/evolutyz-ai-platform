"""Format parsers: text extraction, page info, heading structure, empty/failed extraction."""
import pytest

from app.brain.ingestion.parsers import parse_docx, parse_markdown, parse_pdf, parse_text
from app.brain.ingestion.types import ExtractionError
from tests.knowledge_helpers import make_docx, make_pdf


# ------------------------------------------------------------------ PDF
def test_pdf_text_and_page_numbers():
    doc = parse_pdf(make_pdf([["First page line one", "First page line two"], ["Second page text"]]))
    assert doc.page_count == 2
    lines = [(b.page, b.text) for b in doc.blocks if b.kind == "line" and b.text.strip()]
    assert (1, "First page line one") in lines and (2, "Second page text") in lines
    assert {b.page for b in doc.blocks} == {1, 2}


def test_pdf_outline_gives_headings():
    pdf = make_pdf([["Overview", "Body text on the first page"], ["Details", "More body text"]],
                   outline=[("Overview", 0), ("Details", 1)])
    doc = parse_pdf(pdf)
    headings = [(b.page, b.text, b.level) for b in doc.blocks if b.kind == "heading"]
    assert headings == [(1, "Overview", 1), (2, "Details", 1)]


def test_pdf_without_text_parses_but_has_no_text():
    doc = parse_pdf(make_pdf([[""]]))  # blank page; OCR is out of scope
    assert not any(b.text.strip() for b in doc.blocks)


def test_pdf_corrupt_and_truncated():
    with pytest.raises(ExtractionError) as exc:
        parse_pdf(b"%PDF-1.4 this is not really a pdf")
    assert exc.value.code == "PDF_UNREADABLE"
    good = make_pdf([["hello"]])
    with pytest.raises(ExtractionError):
        parse_pdf(good[: len(good) // 3])


def test_pdf_encrypted_rejected():
    with pytest.raises(ExtractionError) as exc:
        parse_pdf(make_pdf([["secret"]], password="pw"))
    assert exc.value.code == "PDF_ENCRYPTED"


def test_pdf_page_limit(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "INGESTION_MAX_PDF_PAGES", 2)
    with pytest.raises(ExtractionError) as exc:
        parse_pdf(make_pdf([["a"], ["b"], ["c"]]))
    assert exc.value.code == "PDF_TOO_MANY_PAGES"


# ------------------------------------------------------------------ DOCX
def test_docx_headings_paragraphs_tables():
    doc = parse_docx(make_docx([
        ("title", "Doc Title"), ("h1", "Section One"), ("p", "Paragraph one."),
        ("h2", "Sub Section"), ("p", "Paragraph two."),
        ("table", [["Service", "Description"], ["Alpha", "First service"]]),
    ]))
    kinds = [(b.kind, b.level, b.text) for b in doc.blocks]
    assert ("heading", 0, "Doc Title") in kinds and ("heading", 1, "Section One") in kinds   # Title sits above Heading 1
    assert ("heading", 2, "Sub Section") in kinds
    assert ("paragraph", 0, "Paragraph one.") in kinds
    assert ("paragraph", 0, "Service | Description") in kinds and ("paragraph", 0, "Alpha | First service") in kinds
    assert [b.text for b in doc.blocks][:3] == ["Doc Title", "Section One", "Paragraph one."]  # document order


def test_docx_empty_and_corrupt():
    assert parse_docx(make_docx([])).blocks == []
    with pytest.raises(ExtractionError) as exc:
        parse_docx(b"PK\x03\x04 not really a docx")
    assert exc.value.code == "DOCX_UNREADABLE"


# ------------------------------------------------------------------ TXT / Markdown
def test_text_paragraphs():
    doc = parse_text(b"First paragraph\nstill first.\n\n\nSecond paragraph.\r\n\r\nThird.")
    assert [b.text for b in doc.blocks] == ["First paragraph\nstill first.", "Second paragraph.", "Third."]


def test_text_bom_and_encoding_errors():
    assert parse_text("\ufeffhello".encode("utf-8")).blocks[0].text == "hello"
    with pytest.raises(ExtractionError) as exc:
        parse_text(b"caf\xe9")
    assert exc.value.code == "TEXT_ENCODING"
    assert parse_text(b"   \n\n  ").blocks == []   # whitespace-only -> no blocks (rejected later as empty)


MD = b"""---
title: front matter is metadata
---
# Main Title

Intro paragraph with **bold** and a [link](http://example.com).

## Section A

Text in A.

```python
# not a heading
print("code")
```

Setext Heading
==============

Final text.

---

Sub Setext
----------

After.
"""


def test_markdown_structure():
    doc = parse_markdown(MD)
    assert doc.metadata.get("front_matter_removed") is True
    heads = [(b.level, b.text) for b in doc.blocks if b.kind == "heading"]
    assert heads == [(1, "Main Title"), (2, "Section A"), (1, "Setext Heading"), (2, "Sub Setext")]
    texts = [b.text for b in doc.blocks if b.kind == "paragraph"]
    assert texts[0].startswith("Intro paragraph with **bold**")      # raw text kept, nothing interpreted
    assert any("# not a heading" in t and "print" in t for t in texts)  # fenced code stays content
    assert "title: front matter" not in " ".join(texts)


def test_markdown_empty():
    assert parse_markdown(b"\n\n   \n").blocks == []
