"""Minimal LLM seam. Agents depend on :class:`LLMClient`; tests inject a fake, production uses OpenRouter.

The API key is read only from settings (environment) and is never logged or returned. If it is not configured the
client raises ``LLMUnavailableError`` instead of guessing."""
import json
import re
from typing import Any, Dict, Protocol

import httpx

from app.core.config import settings
from app.core.exceptions import LLMUnavailableError


class LLMClient(Protocol):
    model: str

    async def complete_json(self, system: str, user: str, *, max_tokens: int = 8000) -> Dict[str, Any]: ...


def parse_json_object(text: str) -> Dict[str, Any]:
    """Tolerates a ```json fenced answer; anything else that is not a JSON object is an error."""
    cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip())
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise LLMUnavailableError("The model did not return valid JSON.", {"reason": str(exc)[:120]})
    if not isinstance(value, dict):
        raise LLMUnavailableError("The model did not return a JSON object.")
    return value


class OpenRouterClient:
    def __init__(self, api_key: str, base_url: str, model: str, timeout: float = 120.0) -> None:
        self._key, self._base, self.model, self._timeout = api_key, base_url.rstrip("/"), model, timeout

    async def complete_json(self, system: str, user: str, *, max_tokens: int = 8000) -> Dict[str, Any]:
        # No temperature: some current models do not list it as a supported parameter (OpenRouter catalog).
        payload = {"model": self.model, "max_tokens": max_tokens,
                   "response_format": {"type": "json_object"},
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(f"{self._base}/chat/completions", json=payload,
                                         headers={"Authorization": f"Bearer {self._key}"})
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
            # Never include the request (headers) or the response body in the message.
            raise LLMUnavailableError("The language model request failed.", {"error_type": type(exc).__name__})
        return parse_json_object(content)


def get_llm_client() -> LLMClient:
    if not settings.OPENROUTER_API_KEY:
        raise LLMUnavailableError("No language model is configured (OPENROUTER_API_KEY is not set).")
    return OpenRouterClient(settings.OPENROUTER_API_KEY, settings.OPENROUTER_BASE_URL, settings.DEFAULT_LLM_MODEL)
