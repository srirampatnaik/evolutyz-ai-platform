"""Markdown / HTML export of a blog draft. Export is a download for a human to use elsewhere: nothing is published.

The HTML renderer is deliberately tiny and safe: ALL text is HTML-escaped first, then only a fixed set of structures
(headings, paragraphs, lists, bold, italic) is produced. Raw HTML, links and images in the markdown stay inert text."""
import html
import re
from typing import Any, List

from app.models.blog import BlogDraft, DraftStatus

_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)")


def _inline(text: str) -> str:
    out = html.escape(text, quote=True)
    out = _BOLD.sub(r"<strong>\1</strong>", out)
    return _ITALIC.sub(r"<em>\1</em>", out)


def markdown_to_html(md: str) -> str:
    blocks: List[str] = []
    para: List[str] = []
    items: List[str] = []
    list_tag = ""

    def flush_para() -> None:
        if para:
            blocks.append("<p>" + _inline(" ".join(para)) + "</p>")
            para.clear()

    def flush_list() -> None:
        nonlocal list_tag
        if items:
            blocks.append(f"<{list_tag}>" + "".join(f"<li>{_inline(i)}</li>" for i in items) + f"</{list_tag}>")
            items.clear()
        list_tag = ""

    for raw in md.splitlines():
        line = raw.rstrip()
        heading = re.match(r"^(#{1,3})\s+(.*)$", line)
        bullet = re.match(r"^\s*[-*]\s+(.*)$", line)
        number = re.match(r"^\s*\d+[.)]\s+(.*)$", line)
        if heading:
            flush_para(); flush_list()
            level = len(heading.group(1))
            blocks.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
        elif bullet or number:
            flush_para()
            tag = "ul" if bullet else "ol"
            if list_tag and list_tag != tag:
                flush_list()
            list_tag = tag
            items.append((bullet or number).group(1))
        elif not line.strip():
            flush_para(); flush_list()
        else:
            flush_list()
            para.append(line.strip())
    flush_para(); flush_list()
    return "\n".join(blocks)


def _sources(draft: BlogDraft) -> List[Any]:
    return list(draft.citations or [])


def to_markdown(draft: BlogDraft) -> str:
    banner = "" if draft.status == DraftStatus.APPROVED.value else (
        f"<!-- STATUS: {draft.status}. Not approved for publication. -->\n\n")
    lines = [banner + draft.body_markdown.strip(), "", "## Sources", ""]
    for c in _sources(draft):
        url = f" <{c['source_url']}>" if c.get("source_url") else ""
        lines.append(f"- [{c.get('label', '')}] {c.get('display_title') or c.get('title') or 'Source'}{url}")
    if not _sources(draft):
        lines.append("- (no citations)")
    return "\n".join(lines).strip() + "\n"


def to_html(draft: BlogDraft) -> str:
    note = "" if draft.status == DraftStatus.APPROVED.value else (
        f'<p class="status"><strong>{html.escape(draft.status)}</strong>: not approved for publication.</p>')
    sources = "".join(
        f"<li>[{html.escape(str(c.get('label', '')))}] {html.escape(str(c.get('display_title') or c.get('title') or 'Source'))}"
        + (f" ({html.escape(str(c['source_url']))})" if c.get("source_url") else "") + "</li>"
        for c in _sources(draft)) or "<li>(no citations)</li>"
    return ("<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<title>{html.escape(draft.title)}</title></head><body>\n{note}\n<article>\n{markdown_to_html(draft.body_markdown)}\n</article>\n"
            f"<section><h2>Sources</h2><ul>{sources}</ul></section>\n</body></html>\n")
