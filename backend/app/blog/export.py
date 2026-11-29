"""Markdown / HTML / ZIP export of a blog draft. Export is a download for a human to use elsewhere: nothing is published.

Generated images are part of the deliverable and are NEVER omitted silently:
  * HTML is one self-contained file (images embedded as data: URIs, so no localhost URL can break outside the app);
  * Markdown references ``images/<file>`` relative paths and is meant to travel with its ``images/`` folder: the ZIP bundle
    contains ``article.md``, ``article.html`` and ``images/``;
  * an image whose file is missing from storage, or one that no longer belongs to any section, is reported in the export
    itself (and in ``export_warnings``), never dropped without a word.

The HTML renderer is deliberately tiny and safe: ALL text is HTML-escaped first, then only a fixed set of structures
(headings, paragraphs, lists, bold, italic, and figures for OUR OWN stored images) is produced. Raw HTML and links in
the markdown stay inert text."""
import base64
import html
import io
import re
import zipfile
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from app.blog import image_slots
from app.brain.ingestion.storage import StorageError, get_storage
from app.llm.images import sniff_image
from app.brain.evaluation import DRAFT_NOTICE, is_evaluation_scope
from app.models.blog import BlogDraft, DraftStatus

_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)")
_IMG_LINE = re.compile(r'^!\[([^\]]*)\]\((images/[A-Za-z0-9._-]+)(?:\s+"([^"]*)")?\)$')


@dataclass
class ExportImage:
    filename: str
    data: bytes
    content_type: str
    alt: str
    caption: str
    role: str
    after_heading: str
    placed: bool
    generated_by: str
    model: str


def _inline(text: str) -> str:
    out = html.escape(text, quote=True)
    out = _BOLD.sub(r"<strong>\1</strong>", out)
    return _ITALIC.sub(r"<em>\1</em>", out)


def markdown_to_html(md: str, images: Optional[Dict[str, ExportImage]] = None) -> str:
    """``images`` maps a known ``images/<file>`` path to its bytes; only those become <figure>s, anything else stays text."""
    images = images or {}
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
        img = _IMG_LINE.match(line.strip())
        if img and img.group(2) in images:
            flush_para(); flush_list()
            im = images[img.group(2)]
            uri = f"data:{im.content_type};base64,{base64.b64encode(im.data).decode()}"
            cap = f"<figcaption>{html.escape(img.group(3))}</figcaption>" if img.group(3) else ""
            blocks.append(f'<figure><img src="{uri}" alt="{html.escape(img.group(1), quote=True)}" loading="lazy">{cap}</figure>')
        elif heading:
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


# ------------------------------------------------------------------------------------------------ images
def collect_images(draft: BlogDraft) -> Tuple[List[ExportImage], List[str]]:
    """Every slot that holds an image, read from storage. Returns (images, warnings); warnings are shown in the export."""
    slots = image_slots.upgrade_all(list(draft.image_suggestions or []))
    headings = image_slots.article_headings(draft.body_markdown)
    slots = image_slots.refresh_placement(slots, headings)
    out: List[ExportImage] = []
    warnings: List[str] = []
    n = 0
    for s in slots:
        asset = s.get("asset")
        if not asset:
            continue
        label = s.get("placement") or s.get("alt_text") or s.get("id")
        try:
            data = get_storage().get(asset["key"])
            _, ctype = sniff_image(data)
        except (StorageError, Exception):                       # missing file or not a raster image: say so, never skip quietly
            warnings.append(f"The image for “{label}” could not be included because its file is missing from storage.")
            continue
        n += 1
        ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}.get(ctype, "png")
        placed = s.get("role") == "hero" or s.get("placement_status") == "ok"
        out.append(ExportImage(filename=f"image-{n}-{s.get('role', 'section')}.{ext}", data=data, content_type=ctype,
                               alt=(s.get("alt_text") or "Illustration").strip(), caption=(s.get("caption") or "").strip(),
                               role=s.get("role", "section"), after_heading=s.get("after_heading", ""), placed=placed,
                               generated_by=asset.get("generated_by", ""), model=asset.get("model", "")))
        if not placed:
            warnings.append(f"The image “{label}” no longer matches a section of the article; it is listed at the end of the export.")
    return out, warnings


def _img_md(im: ExportImage) -> str:
    cap = f' "{im.caption.replace(chr(34), chr(39))}"' if im.caption else ""
    return f"![{im.alt.replace(']', ')').replace(chr(10), ' ')}](images/{im.filename}{cap})"


def body_with_images(body_markdown: str, images: List[ExportImage]) -> str:
    """Insert each image where it belongs: hero after the title, section images under their heading, unplaced ones at the end."""
    lines = body_markdown.strip().split("\n")
    hero = [i for i in images if i.role == "hero" and i.placed]
    by_heading: Dict[str, List[ExportImage]] = {}
    for i in images:
        if i.role != "hero" and i.placed:
            by_heading.setdefault(image_slots.norm(i.after_heading), []).append(i)
    out: List[str] = []
    title_done = False
    for ln in lines:
        out.append(ln)
        if not title_done and re.match(r"^#\s+", ln):
            title_done = True
            for i in hero:
                out += ["", _img_md(i)]
            hero = []
        m = re.match(r"^##\s+(.+?)\s*$", ln)
        if m and image_slots.norm(m.group(1)) in by_heading:
            for i in by_heading.pop(image_slots.norm(m.group(1))):
                out += ["", _img_md(i)]
    if hero:                                                    # no H1 in the text: put the hero first
        out = [_img_md(i) for i in hero] + [""] + out
    loose = [i for i in images if not i.placed]
    if loose:
        out += ["", "## Images not placed in the article", "", "These images belong to sections that are no longer in the article."]
        for i in loose:
            out += ["", _img_md(i)]
    return "\n".join(out)


# ------------------------------------------------------------------------------------------------ documents
def _sources(draft: BlogDraft) -> List[Any]:
    return list(draft.citations or [])


def _review_line(draft: BlogDraft) -> str:
    if draft.status == DraftStatus.DRAFT.value:
        return ""
    when = draft.reviewed_at.strftime("%Y-%m-%d %H:%M UTC") if draft.reviewed_at else "unknown time"
    return f"Review: {draft.status.lower()} by {draft.reviewer_id} on {when}. Comment: {draft.review_comment}"


def _image_note(images: List[ExportImage]) -> str:
    if not images:
        return ""
    models = sorted({i.model for i in images if i.model})
    return f"Images: {len(images)} AI-generated illustration(s){' (' + ', '.join(models) + ')' if models else ''}. Review before use."


def to_markdown(draft: BlogDraft, images: Optional[List[ExportImage]] = None, warnings: Optional[List[str]] = None) -> str:
    images = images or []
    banner = "" if draft.status == DraftStatus.APPROVED.value else (
        f"<!-- STATUS: {draft.status}. Not approved for publication. -->\n\n")
    if is_evaluation_scope(draft.scope_key):
        banner = f"> **{DRAFT_NOTICE}**\n\n" + banner                      # visible in the rendered Markdown, not only a comment
    review = _review_line(draft)
    head = banner + (f"<!-- {review.replace('--', '- -')} -->\n\n" if review else "")
    if images:
        head += "<!-- Images are stored next to this file under images/ (use the ZIP export to get them together). -->\n\n"
    for w in warnings or []:
        head += f"<!-- EXPORT WARNING: {w.replace('--', '- -')} -->\n\n"
    lines = [head + body_with_images(draft.body_markdown, images), "", "## Sources", ""]
    for c in _sources(draft):
        url = f" <{c['source_url']}>" if c.get("source_url") else ""
        lines.append(f"- [{c.get('label', '')}] {c.get('display_title') or c.get('title') or 'Source'}{url}")
    if not _sources(draft):
        lines.append("- (no citations)")
    note = _image_note(images)
    if note:
        lines += ["", f"_{note}_"]
    return "\n".join(lines).strip() + "\n"


_CSS = ("body{font-family:Georgia,serif;max-width:46rem;margin:2rem auto;padding:0 1rem;line-height:1.7;color:#1b1d21}"
        "h1,h2,h3{font-family:system-ui,sans-serif;line-height:1.25}figure{margin:1.5rem 0}img{max-width:100%;height:auto;border-radius:6px}"
        "figcaption{font-size:.85rem;color:#555}.meta{font:.85rem system-ui,sans-serif;color:#555}")


def to_html(draft: BlogDraft, images: Optional[List[ExportImage]] = None, warnings: Optional[List[str]] = None) -> str:
    images = images or []
    note = "" if draft.status == DraftStatus.APPROVED.value else (
        f'<p class="status"><strong>{html.escape(draft.status)}</strong>: not approved for publication.</p>')
    if is_evaluation_scope(draft.scope_key):
        note = f'<p class="status" style="border:2px solid #a15c07;padding:.6rem;background:#fdf4e3"><strong>{html.escape(DRAFT_NOTICE)}</strong></p>' + note
    review = _review_line(draft)
    review_html = f'<p class="meta">{html.escape(review)}</p>' if review else ""
    warn_html = "".join(f'<p class="meta"><strong>Export warning:</strong> {html.escape(w)}</p>' for w in warnings or [])
    sources = "".join(
        f"<li>[{html.escape(str(c.get('label', '')))}] {html.escape(str(c.get('display_title') or c.get('title') or 'Source'))}"
        + (f" ({html.escape(str(c['source_url']))})" if c.get("source_url") else "") + "</li>"
        for c in _sources(draft)) or "<li>(no citations)</li>"
    img_note = _image_note(images)
    img_html = f'<p class="meta">{html.escape(img_note)}</p>' if img_note else ""
    known = {f"images/{i.filename}": i for i in images}
    return ("<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>{html.escape(draft.title)}</title><style>{_CSS}</style></head><body>\n{note}\n{review_html}\n{warn_html}\n<article>\n"
            f"{markdown_to_html(body_with_images(draft.body_markdown, images), known)}\n</article>\n"
            f"<section><h2>Sources</h2><ul>{sources}</ul></section>\n{img_html}\n</body></html>\n")


def to_zip(draft: BlogDraft) -> Tuple[bytes, List[str]]:
    images, warnings = collect_images(draft)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("article.md", to_markdown(draft, images, warnings))
        z.writestr("article.html", to_html(draft, images, warnings))
        for i in images:
            z.writestr(f"images/{i.filename}", i.data)
        if warnings:
            z.writestr("EXPORT-WARNINGS.txt", "\n".join(warnings) + "\n")
    return buf.getvalue(), warnings
