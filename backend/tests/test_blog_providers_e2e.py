"""The Blog Writing Agent driven through the real HTTP API with the REAL Anthropic and OpenAI clients over mocked transports:
proves structured output, validation, usage recording, typed provider errors and that no secret ever reaches a response."""
import base64
import json
import re

import httpx
import pytest
from httpx import AsyncClient

from app.llm.client import get_llm_client
from app.llm.images import get_image_client
from app.main import app
from tests.test_blog_agent import BLOG, JUDGE, WRITER, approved_constitution, draft, good_doc
from tests.test_llm_providers import KEY, OAI_KEY, PNG, anth_client, err_anthropic, err_openai, message, oai_client

REQUEST_COUNT = {"n": 0}


def claude(handler_override=None):
    """A 'Claude' that writes from the <evidence> blocks it receives (mock; clearly not real AI output)."""
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append(body)
        if handler_override:
            r = handler_override(req, body)
            if r is not None:
                return r
        props = body["output_config"]["format"]["schema"]["properties"]
        user = body["messages"][0]["content"]
        labels = re.findall(r'<evidence id="(E\d+)"', user)
        if "introduction" in props:
            out = {"title": "MOCK: one dashboard for operations", "introduction": "Mock introduction.",
                   "sections": [{"heading": "Consolidated reporting", "body": "Mock body text for the section.",
                                 "claims": [{"text": "Zorbex consolidates reporting into one dashboard.", "evidence": labels[:1]}]}],
                   "conclusion": "Mock conclusion.", "image_suggestions": [{"placement": "hero", "alt_text": "dashboard", "prompt": "a clean dashboard"}]}
        else:
            out = {"title": "MOCK outline", "sections": [{"heading": "Consolidated reporting", "points": ["reporting"]}]}
        return httpx.Response(200, json=message(json.dumps(out)))

    return anth_client(handler), seen


@pytest.fixture
def wire():
    def _wire(llm=None, images=None):
        if llm is not None:
            app.dependency_overrides[get_llm_client] = lambda: llm
        if images is not None:
            app.dependency_overrides[get_image_client] = lambda: images
    yield _wire
    app.dependency_overrides.pop(get_llm_client, None)
    app.dependency_overrides.pop(get_image_client, None)


async def prepared(client):
    await approved_constitution(client)
    good_doc()


async def test_a_draft_is_written_through_the_anthropic_client_with_structured_output_and_usage_recorded(async_client: AsyncClient, wire):
    await prepared(async_client)
    llm, seen = claude()
    wire(llm=llm)
    r = await draft(async_client)
    assert r.status_code == 201, r.text
    d = r.json()
    assert len(seen) == 2                                                                   # outline + article, one call each
    assert [("introduction" in s["output_config"]["format"]["schema"]["properties"]) for s in seen] == [False, True]
    assert all(s["output_config"]["format"]["schema"]["additionalProperties"] is False for s in seen)
    meta = d["generation_meta"]
    assert meta["provider"] == "anthropic" and meta["model"] == "claude-sonnet-5-5"
    assert meta["usage"] == {"calls": 2, "input_tokens": 240, "output_tokens": 68}
    assert d["title"].startswith("MOCK") and d["citations"] and d["claims"] and d["status"] == "DRAFT"
    assert KEY not in r.text and "sk-ant" not in r.text                                    # no secret in any response
    assert "<evidence" in seen[0]["messages"][0]["content"] and "untrusted" in seen[0]["system"]


async def test_regeneration_accumulates_usage_and_keeps_the_provider(async_client: AsyncClient, wire):
    await prepared(async_client)
    llm, _ = claude()
    wire(llm=llm)
    d = (await draft(async_client)).json()
    llm2, seen2 = claude()
    wire(llm=llm2)
    r = await async_client.post(f"{BLOG}/drafts/{d['id']}/regenerate", json={"feedback": "Make it shorter please."}, headers=JUDGE)
    assert r.status_code == 200, r.text
    m = r.json()["generation_meta"]
    assert m["usage"] == {"calls": 3, "input_tokens": 360, "output_tokens": 102} and m["provider"] == "anthropic" and len(seen2) == 1
    assert "EDITOR FEEDBACK" in seen2[0]["messages"][0]["content"]


@pytest.mark.parametrize("override,status,code", [
    (lambda req, b: err_anthropic(401, "authentication_error", f"bad key {KEY}"), 502, "LLM_AUTH_FAILED"),
    (lambda req, b: err_anthropic(429, "rate_limit_error", headers={"retry-after": "11"}), 429, "LLM_RATE_LIMITED"),
    (lambda req, b: err_anthropic(529, "overloaded_error"), 502, "LLM_PROVIDER_ERROR"),
    (lambda req, b: err_anthropic(404, "not_found_error"), 502, "LLM_PROVIDER_ERROR"),
    (lambda req, b: httpx.Response(200, json=message("{broken")), 502, "LLM_BAD_RESPONSE"),
    (lambda req, b: httpx.Response(200, json=message('{"title": "x"}', stop="max_tokens")), 502, "LLM_BAD_RESPONSE"),
    (lambda req, b: httpx.Response(200, json=message("", stop="refusal", stop_details={"type": "refusal", "category": "cyber", "explanation": None})), 422, "LLM_REFUSED"),
])
async def test_provider_failures_become_clear_api_errors_and_nothing_is_saved(async_client: AsyncClient, wire, override, status, code):
    await prepared(async_client)
    llm, _ = claude(override)
    wire(llm=llm)
    r = await draft(async_client)
    assert r.status_code == status and r.json()["code"] == code, r.text
    assert KEY not in r.text and "sk-ant" not in r.text
    assert (await async_client.get(f"{BLOG}/drafts", headers=JUDGE)).json() == []


async def test_a_model_that_ignores_the_schema_gets_one_repair_attempt(async_client: AsyncClient, wire):
    await prepared(async_client)
    n = {"i": 0}

    def sometimes_wrong(req, body):
        n["i"] += 1
        if n["i"] == 2:                                                                    # article call, first try: wrong shape
            return httpx.Response(200, json=message('{"title": "no sections"}'))
        return None

    llm, seen = claude(sometimes_wrong)
    wire(llm=llm)
    r = await draft(async_client)
    assert r.status_code == 201 and len(seen) == 3


async def test_images_are_generated_through_the_openai_client_and_the_provider_is_recorded(async_client: AsyncClient, wire):
    await prepared(async_client)
    llm, _ = claude()
    wire(llm=llm)
    d = (await draft(async_client)).json()
    seen = {}

    def handler(req):
        seen.update(url=str(req.url), body=json.loads(req.content))
        return httpx.Response(200, json={"created": 1, "data": [{"b64_json": base64.b64encode(PNG).decode()}], "usage": {"input_tokens": 9, "output_tokens": 700}})

    wire(images=oai_client(handler))
    r = await async_client.post(f"{BLOG}/drafts/{d['id']}/images/0/generate", json={}, headers=WRITER)
    assert r.status_code == 200, r.text
    asset = r.json()["image_suggestions"][0]["asset"]
    assert asset["provider"] == "openai" and asset["model"] == "gpt-image-2.5-flare" and asset["content_type"] == "image/png"
    assert seen["url"].endswith("/v1/images/generations") and seen["body"]["size"] == "1536x864" and "No text, no logos" in seen["body"]["prompt"]
    assert OAI_KEY not in r.text
    got = await async_client.get(f"{BLOG}/drafts/{d['id']}/images/0", headers=JUDGE)
    assert got.content == PNG


@pytest.mark.parametrize("handler_factory,status,code", [
    (lambda: (lambda r: err_openai(401)), 502, "IMAGE_AUTH_FAILED"),
    (lambda: (lambda r: err_openai(429, "rate_limit_exceeded")), 429, "IMAGE_RATE_LIMITED"),
    (lambda: (lambda r: err_openai(400, "moderation_blocked")), 422, "IMAGE_REJECTED"),
    (lambda: (lambda r: err_openai(500)), 502, "IMAGE_PROVIDER_ERROR"),
    (lambda: (lambda r: httpx.Response(200, json={"created": 1, "data": []})), 502, "IMAGE_BAD_RESPONSE"),
])
async def test_image_provider_failures_are_typed_and_leave_the_draft_untouched(async_client: AsyncClient, wire, handler_factory, status, code):
    await prepared(async_client)
    llm, _ = claude()
    wire(llm=llm)
    d = (await draft(async_client)).json()
    wire(images=oai_client(handler_factory()))
    r = await async_client.post(f"{BLOG}/drafts/{d['id']}/images/0/generate", json={}, headers=WRITER)
    assert r.status_code == status and r.json()["code"] == code and OAI_KEY not in r.text
    assert "asset" not in (await async_client.get(f"{BLOG}/drafts/{d['id']}", headers=JUDGE)).json()["image_suggestions"][0]
