"""Image associations across article versions, image management, and image-inclusive exports. Scripted fakes only."""
import base64
import io
import re
import zipfile
from html.parser import HTMLParser

import pytest
from httpx import AsyncClient

from app.brain.ingestion.storage import get_storage
from app.llm.client import get_llm_client
from tests.test_blog_agent import BLOG, JUDGE, WRITER, FakeLLM, approved_constitution, default_outline, good_doc, use_llm  # noqa: F401
from tests.test_blog_jobs import SECTIONS, PromptImages, finish, get_draft, rich_article, run_job
from tests.test_blog_workflow import PNG, use_images  # noqa: F401
from app.blog.jobs.runner import get_job_runner


async def full_draft(client, use_llm_fn, use_images_fn, more_outputs=()):
    await approved_constitution(client)
    good_doc()
    llm = use_llm_fn(FakeLLM(outputs=[default_outline(), rich_article(), *more_outputs]))
    imgs = use_images_fn(PromptImages())
    job = await finish(client, (await run_job(client)).json()["id"])
    assert job["status"] == "SUCCEEDED"
    return job["draft_id"], llm, imgs


async def regenerate(client, did, feedback="Tighten the second section please."):
    r = await client.post(f"{BLOG}/drafts/{did}/regenerate", json={"feedback": feedback}, headers=WRITER)
    assert r.status_code == 200, r.text
    return r.json()


# ================================================================== images survive rewrites
async def test_regeneration_keeps_generated_images_attached_to_their_sections(async_client: AsyncClient, use_llm, use_images):
    did, llm, imgs = await full_draft(async_client, use_llm, use_images, [rich_article(title="Sharper title")])
    before = (await get_draft(async_client, did))["image_suggestions"]
    after = (await regenerate(async_client, did))["image_suggestions"]
    assert [s["id"] for s in after] == [s["id"] for s in before]                       # same slots across versions
    assert [s["asset"]["key"] for s in after] == [s["asset"]["key"] for s in before]   # same files, nothing regenerated
    assert all(s["state"] == "ready" and s["placement_status"] == "ok" and s["carried_over"] for s in after)
    assert len(imgs.prompts) == 3                                                      # a rewrite never spends on images
    assert "Images already exist for these section headings" in llm.calls[-1]["user"]


async def test_a_removed_section_keeps_its_image_flagged_as_not_matching_and_it_can_be_reassigned(async_client: AsyncClient, use_llm, use_images):
    new = rich_article(sections=[SECTIONS[0], "A brand new section"],
                       suggestions=[{"prompt": "a clean dashboard", "role": "hero", "alt_text": "d"},
                                    {"prompt": "something for the new section", "role": "section", "after_heading": "A brand new section", "alt_text": "n"}])
    did, _, _ = await full_draft(async_client, use_llm, use_images, [new])
    after = (await regenerate(async_client, did))["image_suggestions"]
    stale = [s for s in after if s["placement_status"] == "stale"]
    assert len(stale) == 1 and stale[0]["after_heading"] == SECTIONS[1] and stale[0].get("asset") and stale[0]["stale_reason"]   # kept, never dropped
    kept = [s for s in after if s["placement_status"] == "ok" and s.get("asset")]
    assert [s["role"] for s in kept] == ["hero", "section"] and kept[1]["after_heading"] == SECTIONS[0]   # sections that still exist keep theirs
    idx = after.index(stale[0])
    r = await async_client.patch(f"{BLOG}/drafts/{did}/images/{idx}", json={"after_heading": "A brand new section"}, headers=WRITER)
    assert r.status_code == 200 and r.json()["image_suggestions"][idx]["placement_status"] == "ok"
    bad = await async_client.patch(f"{BLOG}/drafts/{did}/images/{idx}", json={"after_heading": "Not a heading"}, headers=WRITER)
    assert bad.status_code == 404


async def test_a_human_edit_that_renames_a_heading_flags_the_image_instead_of_losing_it(async_client: AsyncClient, use_llm, use_images):
    did, _, _ = await full_draft(async_client, use_llm, use_images)
    d = await get_draft(async_client, did)
    body = d["body_markdown"].replace(f"## {SECTIONS[1]}", "## Quicker decisions")
    r = await async_client.put(f"{BLOG}/drafts/{did}", json={"body_markdown": body}, headers=WRITER)
    assert r.status_code == 200
    s = r.json()["image_suggestions"][2]
    assert s["placement_status"] == "stale" and s["asset"]["key"]


# ================================================================== image management
async def test_replace_remove_reassign_and_add(async_client: AsyncClient, use_llm, use_images):
    did, _, imgs = await full_draft(async_client, use_llm, use_images)
    url = f"{BLOG}/drafts/{did}/images"
    # make slot 1 the hero: the old hero becomes a section image, there is still exactly one hero
    r = await async_client.patch(f"{url}/1", json={"role": "hero", "caption": "Our dashboard", "alt_text": "New alt"}, headers=WRITER)
    roles = [s["role"] for s in r.json()["image_suggestions"]]
    assert roles.count("hero") == 1 and roles[1] == "hero" and r.json()["image_suggestions"][1]["caption"] == "Our dashboard"
    # replace = regenerate with a new prompt (explicit, one paid call)
    r = await async_client.post(f"{url}/1/generate", json={"prompt": "A calmer blue dashboard"}, headers=WRITER)
    assert r.json()["image_suggestions"][1]["asset"]["prompt_used"] == "A calmer blue dashboard" and len(imgs.prompts) == 4
    # remove the picture only: concept stays and nothing is called
    r = await async_client.delete(f"{url}/2", headers=WRITER)
    assert r.json()["image_suggestions"][2]["state"] == "none" and "asset" not in r.json()["image_suggestions"][2] and len(imgs.prompts) == 4
    # remove the concept entirely
    r = await async_client.delete(f"{url}/2?mode=slot", headers=WRITER)
    assert len(r.json()["image_suggestions"]) == 2
    assert (await async_client.get(f"{url}/9", headers=JUDGE)).status_code == 404
    # only editors, only open drafts
    assert (await async_client.delete(f"{url}/0", headers=JUDGE)).status_code == 403
    await async_client.post(f"{BLOG}/drafts/{did}/review", json={"decision": "REJECT", "comment": "not good"}, headers=JUDGE)
    assert (await async_client.delete(f"{url}/0", headers=WRITER)).status_code == 409


# ================================================================== exports include the images
class Grab(HTMLParser):
    def __init__(self):
        super().__init__()
        self.imgs, self.captions, self._cap = [], [], False

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            self.imgs.append(dict(attrs))
        self._cap = tag == "figcaption"

    def handle_data(self, data):
        if self._cap and data.strip():
            self.captions.append(data.strip())

    def handle_endtag(self, tag):
        self._cap = False


async def test_html_export_is_self_contained_with_images_in_place_alt_caption_and_review_state(async_client: AsyncClient, use_llm, use_images):
    did, _, _ = await full_draft(async_client, use_llm, use_images)
    await async_client.patch(f"{BLOG}/drafts/{did}/images/0", json={"caption": "Release pipeline"}, headers=WRITER)
    await async_client.post(f"{BLOG}/drafts/{did}/review", json={"decision": "APPROVE", "comment": "Looks right"}, headers=JUDGE)
    r = await async_client.get(f"{BLOG}/drafts/{did}/export?format=html", headers=JUDGE)
    assert r.status_code == 200 and r.headers["x-export-images"] == "3" and r.headers["x-export-warnings"] == "0"
    page = r.text
    assert "localhost" not in page and "http://testserver" not in page and 'src="images/' not in page
    g = Grab(); g.feed(page)
    assert len(g.imgs) == 3 and all(i["src"].startswith("data:image/png;base64,") for i in g.imgs)
    assert base64.b64decode(g.imgs[0]["src"].split(",", 1)[1]) == PNG                  # the real bytes travel inside the file
    assert [i["alt"] for i in g.imgs] == ["dashboard", "reports", "decisions"] and g.captions == ["Release pipeline"]
    order = [m.start() for m in (re.search(p, page) for p in ("<h1>", "data:image", f"<h2>{SECTIONS[0]}</h2>"))]
    assert order == sorted(order)                                                      # hero right after the title, before the first section
    assert page.index(f"<h2>{SECTIONS[1]}</h2>") < page.rindex("data:image")          # last image sits under the second section
    assert "approved by jules" in page and "Looks right" in page and "AI-generated illustration" in page and "<h2>Sources</h2>" in page


async def test_markdown_export_references_images_relatively_and_the_zip_bundle_is_complete(async_client: AsyncClient, use_llm, use_images, tmp_path):
    did, _, _ = await full_draft(async_client, use_llm, use_images)
    md = (await async_client.get(f"{BLOG}/drafts/{did}/export?format=markdown", headers=JUDGE)).text
    refs = re.findall(r"!\[([^\]]*)\]\((images/[^)\s\"]+)", md)
    assert len(refs) == 3 and "STATUS: DRAFT" in md and "Images are stored next to this file" in md and "http" not in "".join(r[1] for r in refs)
    z = await async_client.get(f"{BLOG}/drafts/{did}/export?format=zip", headers=JUDGE)
    assert z.status_code == 200 and z.headers["content-type"] == "application/zip"
    zf = zipfile.ZipFile(io.BytesIO(z.content))
    zf.extractall(tmp_path)                                                           # open it "outside the application"
    assert {"article.md", "article.html"} <= set(zf.namelist()) and len([n for n in zf.namelist() if n.startswith("images/")]) == 3
    for _, ref in re.findall(r"!\[([^\]]*)\]\((images/[^)\s\"]+)", (tmp_path / "article.md").read_text()):
        assert (tmp_path / ref).read_bytes() == PNG                                    # every reference resolves to a real file
    g = Grab(); g.feed((tmp_path / "article.html").read_text())
    assert len(g.imgs) == 3


async def test_export_never_silently_drops_an_image_whose_file_is_missing(async_client: AsyncClient, use_llm, use_images):
    did, _, _ = await full_draft(async_client, use_llm, use_images)
    key = (await get_draft(async_client, did))["image_suggestions"][1]["asset"]["key"]
    get_storage().delete(key)
    r = await async_client.get(f"{BLOG}/drafts/{did}/export?format=markdown", headers=JUDGE)
    assert r.headers["x-export-warnings"] == "1" and r.headers["x-export-images"] == "2"
    assert "EXPORT WARNING" in r.text and "file is missing from storage" in r.text
    h = (await async_client.get(f"{BLOG}/drafts/{did}/export?format=html", headers=JUDGE)).text
    assert "Export warning" in h and "file is missing" in h
    zf = zipfile.ZipFile(io.BytesIO((await async_client.get(f"{BLOG}/drafts/{did}/export?format=zip", headers=JUDGE)).content))
    assert "EXPORT-WARNINGS.txt" in zf.namelist()


async def test_images_that_no_longer_match_the_article_are_exported_in_a_clearly_marked_appendix(async_client: AsyncClient, use_llm, use_images):
    new = rich_article(sections=[SECTIONS[0]], suggestions=[{"prompt": "a clean dashboard", "role": "hero", "alt_text": "d"}])
    did, _, _ = await full_draft(async_client, use_llm, use_images, [new])
    await regenerate(async_client, did)
    md = (await async_client.get(f"{BLOG}/drafts/{did}/export?format=markdown", headers=JUDGE)).text
    assert "## Images not placed in the article" in md and len(re.findall(r"!\[", md)) == 3
    assert "no longer matches a section" in md


async def test_exports_without_images_still_work_and_html_stays_inert(async_client: AsyncClient, use_llm, use_images):
    await approved_constitution(async_client)
    good_doc()
    use_llm(FakeLLM(outputs=[default_outline(), rich_article(body_hint="x") if False else rich_article()]))
    job = await finish(async_client, (await run_job(async_client, "TEXT_ONLY")).json()["id"])
    did = job["draft_id"]
    h = await async_client.get(f"{BLOG}/drafts/{did}/export?format=html", headers=JUDGE)
    assert h.headers["x-export-images"] == "0" and "<img" not in h.text
    await async_client.put(f"{BLOG}/drafts/{did}", json={"body_markdown": "# T title\n\n![x](images/evil.png)\n\n<script>alert(1)</script> text here"}, headers=WRITER)
    h = (await async_client.get(f"{BLOG}/drafts/{did}/export?format=html", headers=JUDGE)).text
    assert "<img" not in h and "<script>alert" not in h                                # an unknown images/ path never becomes a figure


async def test_drafts_from_before_slots_existed_get_their_section_from_the_placement_text(async_client: AsyncClient, use_llm, use_images):
    from sqlalchemy import select
    from app.database.session import AsyncSessionLocal
    from app.models.blog import BlogDraft
    did, _, _ = await full_draft(async_client, use_llm, use_images)
    key = (await get_draft(async_client, did))["image_suggestions"][1]["asset"]["key"]
    async with AsyncSessionLocal() as s:                                                # legacy shape: no id / role / after_heading / state
        d = (await s.execute(select(BlogDraft))).scalar_one()
        asset = {"key": key, "content_type": "image/png", "model": "m", "prompt_used": "x", "generated_at": "2026-01-01T00:00:00+00:00", "generated_by": "wanda"}
        d.image_suggestions = [{"placement": "Article header", "alt_text": "legacy hero", "prompt": "an old hero", "asset": asset},     # index 0 = hero
                               {"placement": f"Section: {SECTIONS[1]}", "alt_text": "legacy", "prompt": "an old concept", "asset": asset}]
        await s.commit()
    page = (await async_client.get(f"{BLOG}/drafts/{did}/export?format=html", headers=JUDGE)).text
    assert page.count("<img") == 2 and "no longer matches" not in page
    assert page.index(f"<h2>{SECTIONS[1]}</h2>") < page.rindex("data:image") < page.index(f"<h2>{SECTIONS[2]}</h2>")
