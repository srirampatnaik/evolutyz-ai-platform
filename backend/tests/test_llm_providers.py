"""Direct Anthropic / OpenAI provider clients over MOCKED transports (no network, no real keys): request shapes, structured
output, error mapping, retries, secret hygiene and explicit provider selection (no silent fallback)."""
import base64
import json
import logging
from typing import Callable, List

import httpx
import pytest

from app.core.config import settings
from app.core.exceptions import (
    LLMAuthError, LLMBadResponseError, LLMNotConfiguredError, LLMProviderError, LLMRateLimitedError, LLMRefusedError,
    LLMTimeoutError, LLMUnavailableError,
)
from app.llm import client as llm_client
from app.llm import images as llm_images
from app.llm.client import AnthropicClient, OpenRouterClient, get_llm_client, scrub, text_provider_status
from app.llm.images import (
    ImageAuthError, ImageBadResponseError, ImageGenerationUnavailableError, ImageProviderError, ImageRateLimitedError,
    ImageRejectedError, ImageTimeoutError, OpenAIImageClient, get_image_client, image_provider_status, sniff_image,
)

KEY = "sk-ant-test-1234567890abcdef"
OAI_KEY = "sk-proj-test-abcdef1234567890"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
SCHEMA = {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]}


def message(text: str, stop: str = "end_turn", **extra) -> dict:
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5", "content": [{"type": "text", "text": text}],
            "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 120, "output_tokens": 34}, **extra}


def anth_client(handler: Callable[[httpx.Request], httpx.Response], **kw) -> AnthropicClient:
    kw.setdefault("max_retries", 0)
    return AnthropicClient(KEY, "claude-sonnet-5-5", base_url="https://api.anthropic.test",
                           http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), **kw)


def oai_client(handler, **kw) -> OpenAIImageClient:
    kw.setdefault("max_retries", 0)
    return OpenAIImageClient(OAI_KEY, "gpt-image-2.5-flare", base_url="https://api.openai.test/v1",
                             http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), **kw)


def err_anthropic(status: int, etype: str, msg: str = "problem", headers=None) -> httpx.Response:
    return httpx.Response(status, json={"type": "error", "error": {"type": etype, "message": msg}}, headers=headers or {})


def err_openai(status: int, code=None, msg: str = "problem", headers=None) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": msg, "type": "invalid_request_error", "code": code}}, headers=headers or {})


def no_secret(*things) -> None:
    for t in things:
        assert KEY not in str(t) and OAI_KEY not in str(t) and "sk-ant" not in str(t) and "sk-proj" not in str(t)


# ======================================================================================== Anthropic: request format
async def test_anthropic_request_uses_the_documented_messages_format_and_structured_output():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(url=str(req.url), headers=dict(req.headers), body=json.loads(req.content))
        return httpx.Response(200, json=message('{"title": "Hello"}'))

    c = anth_client(handler)
    out = await c.complete_json("SYSTEM RULES", "USER BRIEF", schema=SCHEMA)
    assert out == {"title": "Hello"}
    assert seen["url"] == "https://api.anthropic.test/v1/messages"
    assert seen["headers"]["x-api-key"] == KEY and seen["headers"]["anthropic-version"] and "authorization" not in seen["headers"]
    b = seen["body"]
    assert b["model"] == "claude-sonnet-5-5" and b["max_tokens"] == 8000 and b["system"] == "SYSTEM RULES"
    assert b["messages"] == [{"role": "user", "content": "USER BRIEF"}]
    assert b["output_config"]["effort"] == "medium"
    fmt = b["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["additionalProperties"] is False and fmt["schema"]["required"] == ["title"]
    for forbidden in ("temperature", "top_p", "top_k", "thinking", "tools", "tool_choice", "stream"):
        assert forbidden not in b
    assert c.usage.to_dict() == {"calls": 1, "input_tokens": 120, "output_tokens": 34}


async def test_anthropic_without_schema_or_effort_asks_for_plain_json_and_omits_unsupported_options():
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json=message('```json\n{"a": 1}\n```'))

    out = await anth_client(handler, effort="").complete_json("S", "U", max_tokens=512)
    assert out == {"a": 1} and "output_config" not in seen["body"] and seen["body"]["max_tokens"] == 512
    assert "ONLY one JSON object" in seen["body"]["system"]


async def test_the_model_name_is_configuration_not_code(monkeypatch):
    seen = {}
    c = AnthropicClient(KEY, "claude-some-future-model", base_url="https://api.anthropic.test", max_retries=0,
                        http_client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: (seen.update(b=json.loads(r.content)) or httpx.Response(200, json=message("{}"))))))
    await c.complete_json("S", "U")
    assert seen["b"]["model"] == "claude-some-future-model"


# ======================================================================================== Anthropic: bad answers
@pytest.mark.parametrize("response,exc", [
    (message('{"title": "cut off', stop="max_tokens"), LLMBadResponseError),
    (message("not json at all"), LLMBadResponseError),
    (message("[1, 2, 3]"), LLMBadResponseError),
    (message("   "), LLMBadResponseError),
    ({**message(""), "content": [], "stop_reason": "end_turn"}, LLMBadResponseError),
    (message("", stop="refusal", stop_details={"type": "refusal", "category": "cyber", "explanation": None}), LLMRefusedError),
])
async def test_anthropic_unusable_answers_are_distinct_errors(response, exc):
    with pytest.raises(exc) as e:
        await anth_client(lambda r: httpx.Response(200, json=response)).complete_json("S", "U", schema=SCHEMA)
    assert e.value.code in ("LLM_BAD_RESPONSE", "LLM_REFUSED")


async def test_a_refusal_reports_the_category_and_is_never_retried_elsewhere():
    calls: List[str] = []

    def handler(req):
        calls.append(str(req.url))
        return httpx.Response(200, json=message("", stop="refusal", stop_details={"type": "refusal", "category": "bio", "explanation": None}))

    with pytest.raises(LLMRefusedError) as e:
        await anth_client(handler).complete_json("S", "U")
    assert e.value.details["category"] == "bio" and e.value.status_code == 422 and len(calls) == 1


# ======================================================================================== Anthropic: provider errors
@pytest.mark.parametrize("status,etype,exc,code", [
    (401, "authentication_error", LLMAuthError, "LLM_AUTH_FAILED"),
    (403, "permission_error", LLMAuthError, "LLM_AUTH_FAILED"),
    (404, "not_found_error", LLMProviderError, "LLM_PROVIDER_ERROR"),
    (400, "invalid_request_error", LLMProviderError, "LLM_PROVIDER_ERROR"),
    (500, "api_error", LLMProviderError, "LLM_PROVIDER_ERROR"),
    (529, "overloaded_error", LLMProviderError, "LLM_PROVIDER_ERROR"),
    (413, "request_too_large", LLMProviderError, "LLM_PROVIDER_ERROR"),
])
async def test_anthropic_http_errors_map_to_typed_errors(status, etype, exc, code):
    with pytest.raises(exc) as e:
        await anth_client(lambda r: err_anthropic(status, etype)).complete_json("S", "U")
    assert e.value.code == code and e.value.details["provider"] == "anthropic"
    if status == 404:
        assert "ANTHROPIC_MODEL" in e.value.message


async def test_rate_limits_carry_retry_after_and_use_http_429():
    with pytest.raises(LLMRateLimitedError) as e:
        await anth_client(lambda r: err_anthropic(429, "rate_limit_error", headers={"retry-after": "17"})).complete_json("S", "U")
    assert e.value.status_code == 429 and e.value.details["retry_after_seconds"] == 17


async def test_timeouts_and_connection_failures_are_distinguished():
    def slow(req):
        raise httpx.ReadTimeout("too slow", request=req)

    def down(req):
        raise httpx.ConnectError("refused", request=req)

    with pytest.raises(LLMTimeoutError) as t:
        await anth_client(slow).complete_json("S", "U")
    assert t.value.status_code == 504
    with pytest.raises(LLMUnavailableError) as c:
        await anth_client(down).complete_json("S", "U")
    assert c.value.code == "LLM_UNAVAILABLE" and not isinstance(c.value, LLMTimeoutError)


async def test_transient_errors_are_retried_by_the_sdk_and_then_succeed():
    attempts = []

    def handler(req):
        attempts.append(1)
        return err_anthropic(529, "overloaded_error") if len(attempts) == 1 else httpx.Response(200, json=message('{"ok": true}'))

    out = await anth_client(handler, max_retries=2).complete_json("S", "U")
    assert out == {"ok": True} and len(attempts) == 2


async def test_authentication_failures_are_not_retried():
    attempts = []
    with pytest.raises(LLMAuthError):
        await anth_client(lambda r: (attempts.append(1) or err_anthropic(401, "authentication_error")), max_retries=2).complete_json("S", "U")
    assert len(attempts) == 1


# ======================================================================================== secrets
async def test_provider_error_text_is_scrubbed_and_the_key_never_appears(caplog, monkeypatch):
    monkeypatch.setattr(logging.getLogger("evolutyz.brain"), "propagate", True)
    monkeypatch.setattr(logging.getLogger("evolutyz.brain"), "disabled", False)     # alembic's fileConfig disables existing loggers in the suite
    caplog.set_level(logging.DEBUG)
    leaky = f"Invalid request: header x-api-key was {KEY} and Bearer abc.def.ghi, also api_key=sk-zzzzzz123456"
    with pytest.raises(LLMProviderError) as e:
        await anth_client(lambda r: err_anthropic(400, "invalid_request_error", leaky)).complete_json("S", "U")
    no_secret(e.value.message, e.value.details, e.value.to_dict())
    assert "[redacted]" in json.dumps(e.value.details)
    no_secret(caplog.text)


async def test_successful_calls_log_metadata_but_never_secrets_or_content(caplog, monkeypatch):
    monkeypatch.setattr(logging.getLogger("evolutyz.brain"), "propagate", True)
    monkeypatch.setattr(logging.getLogger("evolutyz.brain"), "disabled", False)     # alembic's fileConfig disables existing loggers in the suite
    caplog.set_level(logging.INFO, logger="evolutyz.brain")
    await anth_client(lambda r: httpx.Response(200, json=message('{"title": "Secret client plan"}'))).complete_json("PRIVATE SYSTEM", "PRIVATE USER", schema=SCHEMA)
    assert "provider=anthropic" in caplog.text and "model=claude-sonnet-5-5" in caplog.text
    no_secret(caplog.text)
    assert "PRIVATE" not in caplog.text and "Secret client plan" not in caplog.text


def test_scrub_removes_keys_and_caps_length():
    assert "sk-ant" not in scrub(f"bad key {KEY} sent") and len(scrub("x" * 1000)) == 200
    assert "Bearer" not in scrub("Authorization: Bearer abc123") or "[redacted]" in scrub("Authorization: Bearer abc123")


# ======================================================================================== OpenRouter keeps working
async def test_openrouter_error_mapping_and_unchanged_contract(monkeypatch):
    real = httpx.AsyncClient

    def run(status, body=None, headers=None):
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=body or {}, headers=headers or {})), **kw))
        return OpenRouterClient("k", "https://example.invalid/api/v1", "m").complete_json("S", "U")

    with pytest.raises(LLMAuthError):
        await run(401)
    with pytest.raises(LLMRateLimitedError) as e:
        await run(429, headers={"retry-after": "9"})
    assert e.value.details["retry_after_seconds"] == 9
    with pytest.raises(LLMProviderError):
        await run(500)
    with pytest.raises(LLMBadResponseError):
        await run(200, {"choices": [{"message": {"content": "{"}, "finish_reason": "length"}]})
    with pytest.raises(LLMBadResponseError):
        await run(200, {"nope": 1})
    out = await run(200, {"choices": [{"message": {"content": '{"x": 1}'}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 7, "completion_tokens": 3}})
    assert out == {"x": 1}


# ======================================================================================== OpenAI image client
async def test_openai_image_request_matches_the_documented_images_api():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(url=str(req.url), auth=req.headers.get("authorization"), body=json.loads(req.content))
        return httpx.Response(200, json={"created": 1, "data": [{"b64_json": base64.b64encode(PNG).decode()}],
                                         "usage": {"input_tokens": 40, "output_tokens": 800, "total_tokens": 840}})

    c = oai_client(handler)
    data = await c.generate("A clean abstract illustration of a delivery pipeline")
    assert data == PNG and sniff_image(data)[1] == "image/png"
    assert seen["url"] == "https://api.openai.test/v1/images/generations" and seen["auth"] == f"Bearer {OAI_KEY}"
    assert seen["body"] == {"model": "gpt-image-2.5-flare", "prompt": "A clean abstract illustration of a delivery pipeline", "n": 1,
                            "output_format": "png", "size": "1536x864", "quality": "medium"}
    assert "response_format" not in seen["body"]                                    # unsupported for GPT image models
    assert c.usage.to_dict() == {"calls": 1, "input_tokens": 40, "output_tokens": 800}


async def test_openai_image_options_are_configurable_and_optional():
    seen = {}
    c = oai_client(lambda r: (seen.update(b=json.loads(r.content)) or httpx.Response(200, json={"created": 1, "data": [{"b64_json": base64.b64encode(PNG).decode()}]})),
                   size="1024x1024", quality="high")
    await c.generate("a prompt here")
    assert seen["b"]["size"] == "1024x1024" and seen["b"]["quality"] == "high"
    seen.clear()
    await oai_client(lambda r: (seen.update(b=json.loads(r.content)) or httpx.Response(200, json={"created": 1, "data": [{"b64_json": base64.b64encode(PNG).decode()}]})),
                     size="", quality="").generate("a prompt here")
    assert "size" not in seen["b"] and "quality" not in seen["b"]


@pytest.mark.parametrize("status,code,exc,error_code", [
    (401, None, ImageAuthError, "IMAGE_AUTH_FAILED"),
    (403, None, ImageAuthError, "IMAGE_AUTH_FAILED"),
    (404, "model_not_found", ImageProviderError, "IMAGE_PROVIDER_ERROR"),
    (400, "invalid_value", ImageProviderError, "IMAGE_PROVIDER_ERROR"),
    (400, "content_policy_violation", ImageRejectedError, "IMAGE_REJECTED"),
    (400, "moderation_blocked", ImageRejectedError, "IMAGE_REJECTED"),
    (500, None, ImageProviderError, "IMAGE_PROVIDER_ERROR"),
    (503, None, ImageProviderError, "IMAGE_PROVIDER_ERROR"),
])
async def test_openai_http_errors_map_to_typed_image_errors(status, code, exc, error_code):
    with pytest.raises(exc) as e:
        await oai_client(lambda r: err_openai(status, code)).generate("a prompt here")
    assert e.value.code == error_code and e.value.details["provider"] == "openai"
    if status == 403:
        assert "verified" in e.value.message


async def test_openai_rate_limit_timeout_and_connection_errors():
    with pytest.raises(ImageRateLimitedError) as e:
        await oai_client(lambda r: err_openai(429, "rate_limit_exceeded", headers={"retry-after": "5"})).generate("a prompt here")
    assert e.value.status_code == 429 and e.value.details["retry_after_seconds"] == 5

    def slow(req):
        raise httpx.ReadTimeout("slow", request=req)

    def down(req):
        raise httpx.ConnectError("refused", request=req)

    with pytest.raises(ImageTimeoutError):
        await oai_client(slow).generate("a prompt here")
    with pytest.raises(ImageGenerationUnavailableError) as c:
        await oai_client(down).generate("a prompt here")
    assert c.value.code == "IMAGE_GENERATION_UNAVAILABLE"


@pytest.mark.parametrize("body", [{"created": 1, "data": []}, {"created": 1, "data": [{"url": "https://x/y.png"}]}, {"created": 1, "data": [{"b64_json": ""}]}])
async def test_openai_answers_without_an_image_are_bad_responses(body):
    with pytest.raises(ImageBadResponseError):
        await oai_client(lambda r: httpx.Response(200, json=body)).generate("a prompt here")


def test_only_raster_images_are_accepted():
    for bad in (b"<svg onload=alert(1)>", b"GIF89a....", b"%PDF-1.4"):
        with pytest.raises(ImageBadResponseError):
            sniff_image(bad)
    with pytest.raises(ImageBadResponseError):
        sniff_image(b"\x89PNG\r\n\x1a\n" + b"x" * (9 * 1024 * 1024))


async def test_openai_errors_never_contain_the_key():
    leaky = f"Incorrect API key provided: {OAI_KEY}"
    for status in (401, 400):
        with pytest.raises((ImageAuthError, ImageProviderError)) as e:
            await oai_client(lambda r: err_openai(status, "x", leaky)).generate("a prompt here")
        no_secret(e.value.message, e.value.details, e.value.to_dict())


# ======================================================================================== explicit provider selection
def configure(monkeypatch, **values):
    for name in ("LLM_PROVIDER", "IMAGE_PROVIDER", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "IMAGE_GENERATION_MODEL"):
        monkeypatch.setattr(settings, name, None if name.endswith("KEY") or name == "IMAGE_GENERATION_MODEL" else "openrouter")
    for k, v in values.items():
        monkeypatch.setattr(settings, k, v)


def test_default_is_openrouter_and_anthropic_must_be_selected_explicitly(monkeypatch):
    configure(monkeypatch, OPENROUTER_API_KEY="or-key", ANTHROPIC_API_KEY=KEY)
    c = get_llm_client()
    assert c.provider == "openrouter"                                         # an Anthropic key alone never switches providers
    configure(monkeypatch, LLM_PROVIDER="anthropic", ANTHROPIC_API_KEY=KEY, OPENROUTER_API_KEY="or-key")
    c = get_llm_client()
    assert c.provider == "anthropic" and c.model == settings.ANTHROPIC_MODEL == "claude-sonnet-5-5"


def test_a_missing_key_for_the_selected_provider_is_an_error_never_a_fallback(monkeypatch):
    configure(monkeypatch, LLM_PROVIDER="anthropic", OPENROUTER_API_KEY="or-key", OPENAI_API_KEY=OAI_KEY)
    with pytest.raises(LLMNotConfiguredError) as e:
        get_llm_client()
    assert "ANTHROPIC_API_KEY" in e.value.message and e.value.code == "LLM_NOT_CONFIGURED"
    configure(monkeypatch, LLM_PROVIDER="openrouter", ANTHROPIC_API_KEY=KEY)
    with pytest.raises(LLMNotConfiguredError) as e2:
        get_llm_client()
    assert "OPENROUTER_API_KEY" in e2.value.message
    configure(monkeypatch, LLM_PROVIDER="gemini", ANTHROPIC_API_KEY=KEY)
    with pytest.raises(LLMNotConfiguredError) as e3:
        get_llm_client()
    assert "Unknown LLM_PROVIDER" in e3.value.message


def test_image_provider_selection_is_explicit_and_has_no_fallback(monkeypatch):
    configure(monkeypatch, IMAGE_PROVIDER="openai", OPENAI_API_KEY=OAI_KEY)
    c = get_image_client()
    assert c.provider == "openai" and c.model == "gpt-image-2.5-flare"
    configure(monkeypatch, IMAGE_PROVIDER="openai", OPENROUTER_API_KEY="or-key", IMAGE_GENERATION_MODEL="recraft/x")      # OpenRouter is configured, OpenAI is not
    with pytest.raises(ImageGenerationUnavailableError) as e:
        get_image_client()
    assert "OPENAI_API_KEY" in e.value.message
    configure(monkeypatch, IMAGE_PROVIDER="openrouter", OPENAI_API_KEY=OAI_KEY)
    with pytest.raises(ImageGenerationUnavailableError):
        get_image_client()
    configure(monkeypatch, IMAGE_PROVIDER="midjourney")
    with pytest.raises(ImageGenerationUnavailableError):
        get_image_client()


def test_provider_status_never_contains_a_secret_and_reports_configuration(monkeypatch):
    configure(monkeypatch, LLM_PROVIDER="anthropic", ANTHROPIC_API_KEY=KEY, IMAGE_PROVIDER="openai", OPENAI_API_KEY=OAI_KEY)
    t, i = text_provider_status(), image_provider_status()
    assert t == {"provider": "anthropic", "model": "claude-sonnet-5-5", "configured": True}
    assert i == {"provider": "openai", "model": "gpt-image-2.5-flare", "configured": True}
    no_secret(json.dumps([t, i]))
    configure(monkeypatch, LLM_PROVIDER="anthropic", IMAGE_PROVIDER="openai")
    assert text_provider_status()["configured"] is False and image_provider_status()["configured"] is False


def test_no_provider_secret_is_a_pydantic_field_that_any_schema_returns():
    from app.schemas.blog import BlogDraftRead

    names = " ".join(BlogDraftRead.model_fields)
    assert "api_key" not in names and "secret" not in names.lower() and "password" not in names.lower() and "token" not in names.lower()


# ======================================================================================== empty base-URL environment variables
def test_an_empty_base_url_in_the_environment_never_becomes_the_base_url(monkeypatch):
    """docker-compose passes ANTHROPIC_BASE_URL= and OPENAI_BASE_URL= (empty) when they are unset; the SDKs read the environment."""
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "")
    monkeypatch.setenv("OPENAI_BASE_URL", "")
    for url in (None, "", "   "):
        assert str(AnthropicClient(KEY, "claude-sonnet-5-5", base_url=url)._client.base_url).rstrip("/") == "https://api.anthropic.com"
        assert str(OpenAIImageClient(OAI_KEY, "gpt-image-2.5-flare", base_url=url)._client.base_url).rstrip("/") == "https://api.openai.com/v1"
    assert str(AnthropicClient(KEY, "m", base_url="https://proxy.example/anthropic")._client.base_url).startswith("https://proxy.example")   # explicit values still win


def test_the_factories_use_the_official_urls_when_the_settings_are_empty(monkeypatch):
    configure(monkeypatch, LLM_PROVIDER="anthropic", ANTHROPIC_API_KEY=KEY, IMAGE_PROVIDER="openai", OPENAI_API_KEY=OAI_KEY)
    monkeypatch.setattr(settings, "ANTHROPIC_BASE_URL", "")
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "")
    assert str(get_llm_client()._client.base_url).rstrip("/") == "https://api.anthropic.com"
    assert str(get_image_client()._client.base_url).rstrip("/") == "https://api.openai.com/v1"
