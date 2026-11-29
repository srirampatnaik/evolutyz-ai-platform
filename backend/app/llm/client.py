"""Text-generation seam. Agents depend on :class:`LLMClient`; tests inject a fake or a client over a mocked transport.

Providers (selected EXPLICITLY by ``LLM_PROVIDER``; there is no automatic fallback to another provider):
  * ``anthropic``   direct Anthropic Messages API through the official SDK, structured JSON output (``output_config.format``)
  * ``openrouter``  OpenRouter chat/completions in JSON mode (the original integration, unchanged contract)

Secrets: keys come only from settings (environment). They are never logged, never put into exception messages or details,
and never returned by any API. Provider error text is scrubbed before it is shown. Prompts and answers are never logged.
"""
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, Optional, Protocol

import httpx

from app.core.config import settings
from app.core.exceptions import (
    LLMAuthError, LLMBadResponseError, LLMNotConfiguredError, LLMProviderError, LLMRateLimitedError, LLMRefusedError,
    LLMTimeoutError, LLMUnavailableError,
)
from app.core.logging import logger

_SECRET = re.compile(r"(sk-[A-Za-z0-9_\-]{6,}|Bearer\s+\S+|x-api-key\S*|api[_-]?key\S*[:=]\s*\S+)", re.I)


def scrub(text: Any, limit: int = 200) -> str:
    """Provider-supplied text made safe to show: secrets removed, length capped."""
    return _SECRET.sub("[redacted]", str(text or "")).strip()[:limit]


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, input_tokens: Optional[int], output_tokens: Optional[int]) -> None:
        self.calls += 1
        self.input_tokens += int(input_tokens or 0)
        self.output_tokens += int(output_tokens or 0)

    def to_dict(self) -> Dict[str, int]:
        return {"calls": self.calls, "input_tokens": self.input_tokens, "output_tokens": self.output_tokens}


class LLMClient(Protocol):
    provider: str
    model: str
    usage: Usage

    async def complete_json(self, system: str, user: str, *, max_tokens: Optional[int] = None,
                            schema: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...


def parse_json_object(text: str) -> Dict[str, Any]:
    """Tolerates a ```json fenced answer; anything else that is not a JSON object is an error."""
    cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", (text or "").strip())
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise LLMBadResponseError("The model did not return valid JSON.", {"reason": scrub(exc, 120)})
    if not isinstance(value, dict):
        raise LLMBadResponseError("The model did not return a JSON object.")
    return value


# ------------------------------------------------------------------------------------------------ OpenRouter
class OpenRouterClient:
    provider = "openrouter"

    def __init__(self, api_key: str, base_url: str, model: str, timeout: float = 120.0, max_tokens: int = 8000) -> None:
        self._key, self._base, self.model, self._timeout, self._max = api_key, base_url.rstrip("/"), model, timeout, max_tokens
        self.usage = Usage()

    async def complete_json(self, system: str, user: str, *, max_tokens: Optional[int] = None,
                            schema: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        # No temperature: some current models do not list it as a supported parameter (OpenRouter catalog).
        payload = {"model": self.model, "max_tokens": max_tokens or self._max,
                   "response_format": {"type": "json_object"},
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(f"{self._base}/chat/completions", json=payload,
                                         headers={"Authorization": f"Bearer {self._key}"})
        except httpx.TimeoutException:
            raise LLMTimeoutError("The language model did not answer in time.", {"provider": self.provider})
        except httpx.HTTPError as exc:
            raise LLMUnavailableError("The language model provider could not be reached.",
                                      {"provider": self.provider, "error_type": type(exc).__name__})
        self._raise_for_status(resp)
        try:
            body = resp.json()
            if "error" in body and "choices" not in body:
                raise LLMProviderError("The provider reported an error.", {"provider": self.provider, "message": scrub(body["error"])})
            choice = body["choices"][0]
            content = choice["message"]["content"]
            usage = body.get("usage") or {}
            self.usage.add(usage.get("prompt_tokens"), usage.get("completion_tokens"))
            if choice.get("finish_reason") == "length":
                raise LLMBadResponseError("The model's answer was cut off (output limit reached).", {"provider": self.provider})
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LLMBadResponseError("The provider's answer was not in the expected format.",
                                      {"provider": self.provider, "error_type": type(exc).__name__})
        logger.info(f"[llm] provider=openrouter model={self.model} in={usage.get('prompt_tokens')} out={usage.get('completion_tokens')}")
        return parse_json_object(content)

    def _raise_for_status(self, resp: httpx.Response) -> None:
        code = resp.status_code
        if code < 400:
            return
        details = {"provider": self.provider, "status": code}
        if code in (401, 403):
            raise LLMAuthError("The provider rejected the API key or this account may not use the model.", details)
        if code == 429:
            raise LLMRateLimitedError("The provider is rate limiting requests. Try again shortly.",
                                      {**details, "retry_after_seconds": _retry_after(resp.headers.get("retry-after"))})
        if code == 402:
            raise LLMProviderError("The provider reports insufficient credits.", details)
        if code in (404, 400):
            raise LLMProviderError("The provider rejected the request (check the model name and settings).", details)
        raise LLMProviderError("The provider failed to answer. Try again.", details)


def _retry_after(value: Optional[str]) -> Optional[int]:
    try:
        return max(0, min(int(float(value)), 3600)) if value is not None else None
    except ValueError:
        return None


# ------------------------------------------------------------------------------------------------ direct Anthropic
DEFAULT_ANTHROPIC_URL = "https://api.anthropic.com"


class AnthropicClient:
    """Direct Anthropic Messages API (official SDK). Structured outputs constrain the answer to the JSON schema.

    Request shape (verified against the current API reference): ``system`` + one user message, ``max_tokens``, and
    ``output_config={"effort": ..., "format": {"type": "json_schema", "schema": ...}}``. ``temperature`` is not sent (current
    models reject non-default values). Thinking is left at the model default. A refusal or a truncated answer is an error;
    the request is never re-run on a different model."""

    provider = "anthropic"

    def __init__(self, api_key: str, model: str, *, base_url: Optional[str] = None, effort: str = "medium",
                 timeout: float = 180.0, max_retries: int = 2, max_tokens: int = 8000,
                 http_client: Optional[httpx.AsyncClient] = None) -> None:
        from anthropic import AsyncAnthropic

        self.model, self._effort, self._max = model, (effort or "").strip().lower(), max_tokens
        # An explicit URL always: docker-compose passes ANTHROPIC_BASE_URL="" when unset, and the SDK would read that empty
        # string from the environment as the base URL (every request then fails to connect).
        self._client = AsyncAnthropic(api_key=api_key, base_url=(base_url or "").strip() or DEFAULT_ANTHROPIC_URL, timeout=timeout, max_retries=max_retries,
                                      http_client=http_client)
        self.usage = Usage()

    async def complete_json(self, system: str, user: str, *, max_tokens: Optional[int] = None,
                            schema: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        import anthropic
        from anthropic import transform_schema

        kwargs: Dict[str, Any] = {"model": self.model, "max_tokens": max_tokens or self._max, "system": system,
                                  "messages": [{"role": "user", "content": user}]}
        output: Dict[str, Any] = {}
        if self._effort:
            output["effort"] = self._effort
        if schema:
            output["format"] = {"type": "json_schema", "schema": transform_schema(schema)}
        else:
            kwargs["system"] = system + "\n\nReturn ONLY one JSON object, no commentary."
        if output:
            kwargs["output_config"] = output
        try:
            resp = await self._client.messages.create(**kwargs)
        except anthropic.APITimeoutError:
            raise LLMTimeoutError("The language model did not answer in time.", {"provider": self.provider})
        except anthropic.APIConnectionError:
            raise LLMUnavailableError("The language model provider could not be reached.", {"provider": self.provider})
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            raise LLMAuthError("Anthropic rejected the API key, or this account may not use the model.",
                               {"provider": self.provider, "status": exc.status_code, "request_id": getattr(exc, "request_id", None)})
        except anthropic.RateLimitError as exc:
            raise LLMRateLimitedError("Anthropic is rate limiting requests. Try again shortly.",
                                      {"provider": self.provider, "status": 429, "request_id": getattr(exc, "request_id", None),
                                       "retry_after_seconds": _retry_after(exc.response.headers.get("retry-after"))})
        except anthropic.NotFoundError as exc:
            raise LLMProviderError("Anthropic does not know this model. Check ANTHROPIC_MODEL.",
                                   {"provider": self.provider, "status": 404, "model": self.model, "request_id": getattr(exc, "request_id", None)})
        except anthropic.BadRequestError as exc:
            raise LLMProviderError("Anthropic rejected the request.", {"provider": self.provider, "status": 400,
                                   "message": scrub(getattr(exc, "message", "")), "request_id": getattr(exc, "request_id", None)})
        except anthropic.APIStatusError as exc:
            raise LLMProviderError("Anthropic failed to answer (it may be overloaded). Try again.",
                                   {"provider": self.provider, "status": exc.status_code, "request_id": getattr(exc, "request_id", None)})
        except anthropic.AnthropicError as exc:
            raise LLMProviderError("The Anthropic request failed.", {"provider": self.provider, "error_type": type(exc).__name__})

        usage = getattr(resp, "usage", None)
        self.usage.add(getattr(usage, "input_tokens", 0), getattr(usage, "output_tokens", 0))
        request_id = getattr(resp, "_request_id", None)
        logger.info(f"[llm] provider=anthropic model={self.model} stop={resp.stop_reason} in={getattr(usage, 'input_tokens', None)} "
                    f"out={getattr(usage, 'output_tokens', None)} request_id={request_id}")
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            raise LLMRefusedError("The model declined to write this. Rephrase the brief or choose a different topic.",
                                  {"provider": self.provider, "category": getattr(details, "category", None), "request_id": request_id})
        if resp.stop_reason == "max_tokens":
            raise LLMBadResponseError("The model's answer was cut off (output limit reached).", {"provider": self.provider, "request_id": request_id})
        text = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
        if not text.strip():
            raise LLMBadResponseError("The model returned no text.", {"provider": self.provider, "request_id": request_id})
        return parse_json_object(text)


# ------------------------------------------------------------------------------------------------ selection
SUPPORTED_TEXT_PROVIDERS = ("openrouter", "anthropic")


def text_provider_status() -> Dict[str, Any]:
    """What the UI may show: provider, model and whether it is configured. Never the key."""
    provider = (settings.LLM_PROVIDER or "").strip().lower()
    if provider == "anthropic":
        return {"provider": provider, "model": settings.ANTHROPIC_MODEL, "configured": bool(settings.ANTHROPIC_API_KEY)}
    if provider == "openrouter":
        return {"provider": provider, "model": settings.DEFAULT_LLM_MODEL, "configured": bool(settings.OPENROUTER_API_KEY)}
    return {"provider": provider or None, "model": None, "configured": False}


def get_llm_client() -> LLMClient:
    provider = (settings.LLM_PROVIDER or "").strip().lower()
    if provider == "anthropic":
        if not settings.ANTHROPIC_API_KEY:
            raise LLMNotConfiguredError("No language model is configured (ANTHROPIC_API_KEY is not set).", {"provider": provider})
        return AnthropicClient(settings.ANTHROPIC_API_KEY, settings.ANTHROPIC_MODEL, base_url=settings.ANTHROPIC_BASE_URL,
                               effort=settings.ANTHROPIC_EFFORT, timeout=settings.LLM_TIMEOUT_SECONDS,
                               max_retries=settings.LLM_MAX_RETRIES, max_tokens=settings.ANTHROPIC_MAX_TOKENS)
    if provider == "openrouter":
        if not settings.OPENROUTER_API_KEY:
            raise LLMNotConfiguredError("No language model is configured (OPENROUTER_API_KEY is not set).", {"provider": provider})
        return OpenRouterClient(settings.OPENROUTER_API_KEY, settings.OPENROUTER_BASE_URL, settings.DEFAULT_LLM_MODEL,
                                timeout=settings.LLM_TIMEOUT_SECONDS)
    raise LLMNotConfiguredError(f"Unknown LLM_PROVIDER {provider!r}; use one of: {', '.join(SUPPORTED_TEXT_PROVIDERS)}.",
                                {"provider": provider})
