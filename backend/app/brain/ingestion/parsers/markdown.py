"""Markdown parser: ATX/setext headings, fenced code, front matter and rules handled; no rendering.

Raw text is kept as written (links, emphasis markers etc. are not interpreted or executed).
"""
import re
from typing import List

from app.brain.ingestion.parsers.text import decode_text
from app.brain.ingestion.types import Block, ExtractedDocument

_ATX = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(```|~~~)")
_SETEXT_H1 = re.compile(r"^ {0,3}=+[ \t]*$")
_SETEXT_H2 = re.compile(r"^ {0,3}-+[ \t]*$")
_HRULE = re.compile(r"^ {0,3}([-*_])([ \t]*\1){2,}[ \t]*$")


def parse_markdown(data: bytes) -> ExtractedDocument:
    lines = decode_text(data).split("\n")
    meta = {"parser": "markdown", "format": "markdown"}

    # YAML front matter (--- ... ---) is metadata, not content
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() in ("---", "..."):
                lines = lines[i + 1:]
                meta["front_matter_removed"] = True
                break

    blocks: List[Block] = []
    buf: List[str] = []
    in_fence = False

    def flush() -> None:
        if buf:
            text = "\n".join(buf).strip("\n")
            if text.strip():
                blocks.append(Block("paragraph", text))
            buf.clear()

    for line in lines:
        if _FENCE.match(line):
            if in_fence:
                buf.append(line)
                flush()
                in_fence = False
            else:
                flush()
                buf.append(line)
                in_fence = True
            continue
        if in_fence:
            buf.append(line)
            continue
        if not line.strip():
            flush()
            continue
        m = _ATX.match(line)
        if m:
            flush()
            if m.group(2).strip():
                blocks.append(Block("heading", m.group(2).strip(), level=len(m.group(1))))
            continue
        if len(buf) == 1 and (_SETEXT_H1.match(line) or _SETEXT_H2.match(line)):
            level = 1 if _SETEXT_H1.match(line) else 2
            blocks.append(Block("heading", buf[0].strip(), level=level))
            buf.clear()
            continue
        if _HRULE.match(line):
            flush()
            continue
        buf.append(line)
    flush()
    return ExtractedDocument(blocks=blocks, page_count=None, metadata=meta)
