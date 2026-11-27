"""Blog draft workflow beyond generation: editing, regeneration with feedback, export, image generation, citation titles.
Scripted fake model / image client; placeholder content only."""
import base64
from typing import List

import pytest
from httpx import AsyncClient

from app.llm.client import get_llm_client
from app.llm.images import get_image_client
from app.main import app
from tests.governance_helpers import make_doc
from tests.test_blog_agent import (
    BLOG, FACT, JUDGE, OK, REQUEST, WRITER, WRITER2, FakeLLM, approved_constitution, default_article, default_outline, draft, good_doc, use_llm,  # noqa: F401
)

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")


class FakeImages:
    model = "fake/image"

    def __init__(self, data: bytes = PNG) -> None:
        self.data, self.prompts = data, []

    async def generate(self, prompt: str) -> bytes:
        self.prompts.append(prompt)
        return self.data


@pytest.fixture
def use_images():
    def _use(client):
        app.dependency_overrides[get_image_client] = lambda: client
        return client
    yield _use
    app.dependency_overrides.pop(get_image_client, None)


async def make_draft(client, use_llm_fn, **art):
    await approved_constitution(client, banned_phrases=[{"phrase": "game-changing", "severity": "block"}])
    good_doc()
    llm = use_llm_fn(FakeLLM(article=default_article(**art)) if art else FakeLLM())
    r = await draft(client)
    assert r.status_code == 201, r.text
    return r.json(), llm


# ------------------------------------------------------------------ citation titles
async def test_citations_get_a_readable_title_even_when_all_documents_share_one_generic_title(async_client: AsyncClient, use_llm):
    await approved_constitution(async_client)
    make_doc(texts=[FACT], permission=OK, title="Evolutyz | AI & Product Engineering Partner", provenance="PUBLIC_CRAWLED")
    use_llm(FakeLLM())
    d = (await draft(async_client)).json()
    c = d["citations"][0]
    assert c["display_title"] == "H0" and c["excerpt"].startswith("The Zorbex") and c["title"].startswith("Evolutyz |")


# ------------------------------------------------------------------ editing
async def test_editing_updates_the_text_records_it_and_rechecks_brand_rules(async_client: AsyncClient, use_llm):
    d, _ = await make_draft(async_client, use_llm)
    url = f"{BLOG}/drafts/{d['id']}"
    r = await async_client.put(url, json={"title": "A better title", "body_markdown": "# A better title\n\nNew prose written by a person."}, headers=WRITER)
    assert r.status_code == 200, r.text
    e = r.json()
    assert e["title"] == "A better title" and e["body_markdown"].endswith("by a person.") and e["status"] == "DRAFT"
    assert any(w["type"] == "EDITED_AFTER_GENERATION" and w["by"] == "wanda" for w in e["warnings"])
    assert e["generation_meta"]["edits"][0]["by"] == "wanda"
    assert e["citations"] == d["citations"]                                   # citations still describe the generated version
    bad = await async_client.put(url, json={"body_markdown": "A game-changing result for everyone here."}, headers=WRITER)
    assert bad.status_code == 422 and bad.json()["code"] == "DRAFT_VIOLATES_BRAND_RULES"
    assert (await async_client.get(url, headers=JUDGE)).json()["body_markdown"].endswith("by a person.")     # refused edit not saved


async def test_only_editors_can_edit_and_only_open_drafts(async_client: AsyncClient, use_llm):
    d, _ = await make_draft(async_client, use_llm)
    url = f"{BLOG}/drafts/{d['id']}"
    assert (await async_client.put(url, json={"title": "Nope nope"}, headers=JUDGE)).status_code == 403
    assert (await async_client.put(url, json={}, headers=WRITER)).status_code == 200          # empty edit is a harmless no-op
    await async_client.post(f"{url}/review", json={"decision": "REJECT", "comment": "no good"}, headers=JUDGE)
    assert (await async_client.put(url, json={"title": "Too late"}, headers=WRITER)).status_code == 409


# ------------------------------------------------------------------ regeneration
async def test_regeneration_applies_feedback_keeps_history_and_re_governs_evidence(async_client: AsyncClient, use_llm):
    d, llm = await make_draft(async_client, use_llm)
    new = default_article(title="Shorter and sharper", conclusion="The end.")
    llm2 = use_llm(FakeLLM(outputs=[new]))
    r = await async_client.post(f"{BLOG}/drafts/{d['id']}/regenerate", json={"feedback": "Make it shorter and punchier."}, headers=JUDGE)
    assert r.status_code == 200, r.text
    g = r.json()
    assert g["title"] == "Shorter and sharper" and g["id"] == d["id"] and g["created_by"] == "wanda"
    hist = g["generation_meta"]["history"]
    assert hist[0]["feedback"] == "Make it shorter and punchier." and hist[0]["by"] == "jules" and hist[0]["previous_title"] == d["title"]
    assert "Make it shorter" in llm2.calls[0]["user"] and "PREVIOUS DRAFT" in llm2.calls[0]["user"] and "<evidence" in llm2.calls[0]["user"]


async def test_regeneration_cannot_use_evidence_that_lost_its_permission(async_client: AsyncClient, use_llm):
    d, _ = await make_draft(async_client, use_llm)
    from sqlalchemy import text
    from app.database.session import SyncSessionLocal

    with SyncSessionLocal() as s:
        s.execute(text("UPDATE documents SET usage_permission = 'INTERNAL_ONLY'")); s.commit()
    llm = use_llm(FakeLLM(outputs=[default_article()]))
    r = await async_client.post(f"{BLOG}/drafts/{d['id']}/regenerate", json={"feedback": "Try again please."}, headers=WRITER)
    assert r.status_code == 422 and r.json()["code"] == "INSUFFICIENT_EVIDENCE" and llm.calls == []
    assert (await async_client.get(f"{BLOG}/drafts/{d['id']}", headers=JUDGE)).json()["title"] == d["title"]     # unchanged


async def test_regeneration_that_violates_brand_rules_is_not_saved(async_client: AsyncClient, use_llm):
    d, _ = await make_draft(async_client, use_llm)
    use_llm(FakeLLM(outputs=[default_article(introduction="A game-changing intro.")]))
    r = await async_client.post(f"{BLOG}/drafts/{d['id']}/regenerate", json={"feedback": "More energy please."}, headers=WRITER)
    assert r.status_code == 422
    assert (await async_client.get(f"{BLOG}/drafts/{d['id']}", headers=JUDGE)).json()["body_markdown"] == d["body_markdown"]


async def test_regeneration_needs_feedback_and_an_open_draft(async_client: AsyncClient, use_llm):
    d, _ = await make_draft(async_client, use_llm)
    url = f"{BLOG}/drafts/{d['id']}/regenerate"
    assert (await async_client.post(url, json={"feedback": ""}, headers=WRITER)).status_code == 422
    await async_client.post(f"{BLOG}/drafts/{d['id']}/review", json={"decision": "APPROVE", "comment": "good"}, headers=JUDGE)
    assert (await async_client.post(url, json={"feedback": "Change it anyway."}, headers=WRITER)).status_code == 409


# ------------------------------------------------------------------ export
async def test_export_markdown_and_html_carry_sources_and_a_not_approved_marker(async_client: AsyncClient, use_llm):
    d, _ = await make_draft(async_client, use_llm)
    md = await async_client.get(f"{BLOG}/drafts/{d['id']}/export?format=markdown", headers=JUDGE)
    assert md.status_code == 200 and md.headers["content-disposition"].endswith('.md"') and "STATUS: DRAFT" in md.text
    assert "## Sources" in md.text and "[E1] H0" in md.text
    html = await async_client.get(f"{BLOG}/drafts/{d['id']}/export?format=html", headers=JUDGE)
    assert html.status_code == 200 and "<h1>One dashboard for operations</h1>" in html.text and "not approved for publication" in html.text
    await async_client.post(f"{BLOG}/drafts/{d['id']}/review", json={"decision": "APPROVE", "comment": "looks good"}, headers=JUDGE)
    assert "STATUS" not in (await async_client.get(f"{BLOG}/drafts/{d['id']}/export", headers=JUDGE)).text
    assert (await async_client.get(f"{BLOG}/drafts/{d['id']}/export?format=pdf", headers=JUDGE)).status_code == 422


async def test_html_export_escapes_everything_active(async_client: AsyncClient, use_llm):
    d, _ = await make_draft(async_client, use_llm)
    await async_client.put(f"{BLOG}/drafts/{d['id']}", json={"title": "Safe title", "body_markdown":
        "# Safe title\n\n<img src=x onerror=alert(1)> **bold** and [link](javascript:alert(1)) text.\n\n- one\n- two"}, headers=WRITER)
    html = (await async_client.get(f"{BLOG}/drafts/{d['id']}/export?format=html", headers=JUDGE)).text
    assert "<img" not in html and "&lt;img src=x onerror=alert(1)&gt;" in html and "<strong>bold</strong>" in html
    assert "<a " not in html and "<ul><li>one</li><li>two</li></ul>" in html


def test_markdown_renderer_structures():
    from app.blog.export import markdown_to_html

    out = markdown_to_html("# T\n\npara one\nstill one\n\n1. a\n2. b\n\n## H2\n*it* and **b**")
    assert out == ("<h1>T</h1>\n<p>para one still one</p>\n<ol><li>a</li><li>b</li></ol>\n<h2>H2</h2>\n<p><em>it</em> and <strong>b</strong></p>")


# ------------------------------------------------------------------ images
async def test_image_generation_stores_a_file_and_serves_it_back(async_client: AsyncClient, use_llm, use_images):
    d, _ = await make_draft(async_client, use_llm)
    img = use_images(FakeImages())
    r = await async_client.post(f"{BLOG}/drafts/{d['id']}/images/0/generate", json={}, headers=WRITER)
    assert r.status_code == 200, r.text
    asset = r.json()["image_suggestions"][0]["asset"]
    assert asset["content_type"] == "image/png" and asset["generated_by"] == "wanda" and asset["model"] == "fake/image"
    assert img.prompts[0].endswith("a clean dashboard") and "No text, no logos" in img.prompts[0]
    got = await async_client.get(f"{BLOG}/drafts/{d['id']}/images/0", headers=JUDGE)
    assert got.status_code == 200 and got.content == PNG and got.headers["content-type"] == "image/png"
    assert got.headers["x-content-type-options"] == "nosniff"
    again = await async_client.post(f"{BLOG}/drafts/{d['id']}/images/0/generate", json={"prompt": "A custom blue chart"}, headers=WRITER)
    assert again.json()["image_suggestions"][0]["asset"]["prompt_used"] == "A custom blue chart"


async def test_image_generation_failure_modes(async_client: AsyncClient, use_llm, use_images, monkeypatch):
    d, _ = await make_draft(async_client, use_llm)
    url = f"{BLOG}/drafts/{d['id']}/images"
    from app.core.config import settings
    monkeypatch.setattr(settings, "IMAGE_GENERATION_MODEL", None)
    r = await async_client.post(f"{url}/0/generate", json={}, headers=WRITER)
    assert r.status_code == 503 and r.json()["code"] == "IMAGE_GENERATION_UNAVAILABLE"            # not configured: nothing faked
    assert (await async_client.get(f"{url}/0", headers=JUDGE)).status_code == 404                   # nothing generated yet
    use_images(FakeImages(b"<svg onload=alert(1)></svg>"))
    r = await async_client.post(f"{url}/0/generate", json={}, headers=WRITER)                           # not a raster image
    assert r.status_code == 502 and r.json()["code"] == "IMAGE_BAD_RESPONSE"
    use_images(FakeImages())
    assert (await async_client.post(f"{url}/9/generate", json={}, headers=WRITER)).status_code == 404
    assert (await async_client.post(f"{url}/0/generate", json={}, headers=JUDGE)).status_code == 403
    await async_client.post(f"{BLOG}/drafts/{d['id']}/review", json={"decision": "REJECT", "comment": "not suitable"}, headers=JUDGE)
    assert (await async_client.post(f"{url}/0/generate", json={}, headers=WRITER)).status_code == 409


# ------------------------------------------------------------------ real provider client (HTTP faked, no network)
async def test_openrouter_image_client_uses_the_dedicated_image_api(monkeypatch):
    import json
    import httpx
    from app.llm.images import OpenRouterImageClient

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["body"], seen["auth"] = str(request.url), json.loads(request.content), request.headers["authorization"]
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    out = await OpenRouterImageClient("k", "https://example.invalid/api/v1/", "google/gemini-2.5-flash-image").generate("a prompt here")
    assert out == PNG and seen["url"] == "https://example.invalid/api/v1/images" and seen["auth"] == "Bearer k"
    assert seen["body"] == {"model": "google/gemini-2.5-flash-image", "prompt": "a prompt here", "n": 1, "aspect_ratio": "16:9"}
    seen.clear()
    await OpenRouterImageClient("k", "https://example.invalid/api/v1", "m", aspect_ratio="").generate("a prompt here")
    assert "aspect_ratio" not in seen["body"]


async def test_openrouter_text_client_request_format(monkeypatch):
    import json
    import httpx
    from app.llm.client import OpenRouterClient

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["body"] = str(request.url), json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    out = await OpenRouterClient("k", "https://example.invalid/api/v1", "anthropic/claude-sonnet-5.5").complete_json("sys", "usr")
    assert out == {"ok": True} and seen["url"] == "https://example.invalid/api/v1/chat/completions"
    assert seen["body"]["model"] == "anthropic/claude-sonnet-5.5" and seen["body"]["response_format"] == {"type": "json_object"}
    assert "temperature" not in seen["body"] and [m["role"] for m in seen["body"]["messages"]] == ["system", "user"]


async def test_openrouter_image_client_never_leaks_the_key_in_errors(monkeypatch):
    import httpx
    from app.llm.images import ImageGenerationUnavailableError, OpenRouterImageClient

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(500, json={"error": "boom"})), **kw))
    with pytest.raises(ImageGenerationUnavailableError) as exc:
        await OpenRouterImageClient("sk-secret-value", "https://example.invalid/api/v1", "m").generate("a prompt here")
    assert "sk-secret-value" not in str(exc.value.to_dict())


# ------------------------------------------------------------------ readiness (what the UI shows before anyone waits for a draft)
async def test_readiness_explains_exactly_what_is_missing_and_never_exposes_a_key(async_client: AsyncClient, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "LLM_PROVIDER", "anthropic")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", None)
    monkeypatch.setattr(settings, "IMAGE_PROVIDER", "openai")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", None)
    r = await async_client.get(f"{BLOG}/readiness", headers=WRITER)
    assert r.status_code == 200
    d = r.json()
    assert d["can_generate"] is False and d["can_generate_images"] is False
    assert {b["code"] for b in d["blockers"]} == {"NO_APPROVED_CONSTITUTION", "NO_APPROVED_KNOWLEDGE", "LLM_NOT_CONFIGURED"}
    assert d["text_model"] == {"provider": "anthropic", "model": "claude-sonnet-5-5", "configured": False}
    assert d["image_model"]["provider"] == "openai" and d["evidence"] == {"approved_documents": 0, "approved_chunks": 0}
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-secret-value-123456")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-proj-secret-value-123456")
    await approved_constitution(async_client)
    make_doc(texts=[FACT, "More company text."], permission=OK)
    make_doc(texts=["Not cleared text."], permission="UNDETERMINED")
    r2 = await async_client.get(f"{BLOG}/readiness", headers=JUDGE)
    d2 = r2.json()
    assert d2["can_generate"] is True and d2["blockers"] == [] and d2["can_generate_images"] is True
    assert d2["constitution"]["approved"] is True and d2["evidence"] == {"approved_documents": 1, "approved_chunks": 2}    # uncleared documents do not count
    assert "secret" not in r.text and "secret" not in r2.text and "sk-" not in r2.text


async def test_readiness_requires_a_content_role(async_client: AsyncClient):
    assert (await async_client.get(f"{BLOG}/readiness")).status_code == 401
    assert (await async_client.get(f"{BLOG}/readiness", headers={"X-Dev-User-Id": "x", "X-Dev-Roles": "knowledge_editor"})).status_code == 403


# ------------------------------------------------------------------ accidental duplicate generation
async def test_an_immediate_identical_request_is_refused_not_generated_twice(async_client: AsyncClient, use_llm):
    await approved_constitution(async_client)
    good_doc()
    llm = use_llm(FakeLLM(outputs=[default_outline(), default_article()] * 4))
    first = await draft(async_client)
    assert first.status_code == 201 and len(llm.calls) == 2
    again = await draft(async_client)
    assert again.status_code == 409 and again.json()["code"] == "DUPLICATE_REQUEST"
    assert again.json()["details"]["existing_draft_id"] == first.json()["id"] and len(llm.calls) == 2      # no second spend
    changed = await draft(async_client, brief=REQUEST["brief"] + " Add a section on dashboards.")
    assert changed.status_code in (201, 422)                                                                  # a different request is not a duplicate
    assert changed.json().get("code") != "DUPLICATE_REQUEST"
    other_user = await draft(async_client, headers=WRITER2)
    assert other_user.json().get("code") != "DUPLICATE_REQUEST"                                              # per person


async def test_two_simultaneous_identical_requests_generate_once(async_client: AsyncClient, use_llm):
    import asyncio

    await approved_constitution(async_client)
    good_doc()

    class SlowLLM(FakeLLM):
        async def complete_json(self, system, user, *, max_tokens=None, schema=None):
            await asyncio.sleep(0.4)
            return await super().complete_json(system, user, max_tokens=max_tokens, schema=schema)

    llm = use_llm(SlowLLM())
    a, b = await asyncio.gather(draft(async_client), draft(async_client))
    statuses = sorted([a.status_code, b.status_code])
    assert statuses == [201, 409]
    loser = a if a.status_code == 409 else b
    assert loser.json()["code"] == "GENERATION_IN_PROGRESS" and len(llm.calls) == 2
    assert (await draft(async_client)).json()["code"] == "DUPLICATE_REQUEST"           # and the in-flight marker was released
