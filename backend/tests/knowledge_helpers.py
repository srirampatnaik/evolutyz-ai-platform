"""Shared helpers for knowledge-ingestion tests: tiny file builders (no extra dependencies)."""
import io
from typing import List, Optional, Sequence

EDITOR = {"X-Dev-User-Id": "erin", "X-Dev-Roles": "knowledge_editor"}
EDITOR2 = {"X-Dev-User-Id": "evan", "X-Dev-Roles": "knowledge_editor"}
REVIEWER = {"X-Dev-User-Id": "rhea", "X-Dev-Roles": "knowledge_reviewer"}
BASE = "/api/v1/knowledge"

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(pages: Sequence[Sequence[str]], outline: Optional[Sequence[tuple]] = None,
             password: Optional[str] = None) -> bytes:
    """Build a small valid text PDF. ``pages`` is a list of pages, each a list of text lines.

    ``outline`` is an optional list of (title, page_index) bookmarks.
    """
    n = len(pages)
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(n))
    objs: List[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, lines in enumerate(pages):
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {5 + 2 * i} 0 R "
            f"/Resources << /Font << /F1 3 0 R >> >> >>".encode()
        )
        ops = ["BT", "/F1 12 Tf", "16 TL", "72 740 Td"] + [f"({_esc(ln)}) Tj T*" for ln in lines] + ["ET"]
        stream = "\n".join(ops).encode()
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    data = bytes(out)

    if outline or password:
        from pypdf import PdfReader, PdfWriter

        writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
        for title, page_idx in outline or []:
            writer.add_outline_item(title, page_idx)
        if password:
            writer.encrypt(password)
        buf = io.BytesIO()
        writer.write(buf)
        data = buf.getvalue()
    return data


def make_docx(items: Sequence[tuple]) -> bytes:
    """items: ("h1"|"h2"|"p"|"title", text) or ("table", [[cell, ...], ...])."""
    from docx import Document

    doc = Document()
    for kind, value in items:
        if kind == "title":
            doc.add_heading(value, level=0)
        elif kind in ("h1", "h2", "h3"):
            doc.add_heading(value, level=int(kind[1]))
        elif kind == "p":
            doc.add_paragraph(value)
        elif kind == "table":
            table = doc.add_table(rows=len(value), cols=len(value[0]))
            for r, row in enumerate(value):
                for c, cell in enumerate(row):
                    table.cell(r, c).text = cell
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


SAMPLE_TEXT = (
    "Evolutyz builds placeholder platforms for testing purposes. This is the first sentence. "
    "Here is a second sentence about the placeholder platform.\n\n"
    "A second paragraph follows with more placeholder words to ensure there is enough text."
)


def sample_txt(extra: str = "") -> bytes:
    return (SAMPLE_TEXT + extra).encode()


def upload_files(content: bytes, name: str = "doc.txt", ctype: str = "text/plain"):
    return {"file": (name, content, ctype)}
