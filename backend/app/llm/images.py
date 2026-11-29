"""Image-generation seam. Providers are selected EXPLICITLY by ``IMAGE_PROVIDER`` (no automatic fallback):
  * ``openai``      direct OpenAI Images API (official SDK): POST /v1/images/generations. GPT image models always return
                    base64 (``data[0].b64_json``); ``model`` is required; ``size`` WIDTHxHEIGHT (multiples of 16 on the 2.x
                    models, e.g. 1536x864 for 16:9), ``quality`` low|medium|high, ``output_format`` png.
  * ``openrouter``  OpenRouter's dedicated Image API (original integration).
Output is validated (PNG/JPEG/WEBP magic bytes, size cap) and never executed or served as SVG. Keys are never logged or
returned; provider text is scrubbed."""
import base64
import re
from typing import Any, Dict, Optional, Protocol, Tuple

import httpx

from app.core.config import settings
from app.core.exceptions import EvolutyzBaseException
from app.core.logging import logger
from app.llm.client import Usage, _retry_after, scrub

MAX_IMAGE_BYTES = 8 * 1024 * 1024
_MAGIC = ((b"\x89PNG\r\n\x1a\n", "png", "image/png"), (b"\xff\xd8\xff", "jpg", "image/jpeg"), (b"RIFF", "webp", "image/webp"))


class ImageGenerationUnavailableError(EvolutyzBaseException):
    """Not configured, or a generic provider failure."""
    status_code = 503
    code = "IMAGE_GENERATION_UNAVAILABLE"


class ImageAuthError(ImageGenerationUnavailableError):
    status_code = 502
    code = "IMAGE_AUTH_FAILED"


class ImageRateLimitedError(ImageGenerationUnavailableError):
    status_code = 429
    code = "IMAGE_RATE_LIMITED"


class ImageTimeoutError(ImageGenerationUnavailableError):
    status_code = 504
    code = "IMAGE_TIMEOUT"


class ImageProviderError(ImageGenerationUnavailableError):
    status_code = 502
    code = "IMAGE_PROVIDER_ERROR"


class ImageBadResponseError(ImageGenerationUnavailableError):
    status_code = 502
    code = "IMAGE_BAD_RESPONSE"


class ImageRejectedError(ImageGenerationUnavailableError):
    """The provider's safety system declined this prompt."""
    status_code = 422
    code = "IMAGE_REJECTED"


class ImageClient(Protocol):
    provider: str
    model: str
    usage: Usage

    async def generate(self, prompt: str) -> bytes: ...


def sniff_image(data: bytes) -> Tuple[str, str]:
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageBadResponseError("The generated image is too large.")
    for magic, ext, ctype in _MAGIC:
        if data.startswith(magic) and (ext != "webp" or data[8:12] == b"WEBP"):
            return ext, ctype
    raise ImageBadResponseError("The provider did not return a PNG, JPEG or WEBP image.")


def _decode_b64(value: Any) -> bytes:
    if not isinstance(value, str) or not value:
        raise ImageBadResponseError("The provider's answer did not contain an image.")
    try:
        return base64.b64decode(re.sub(r"^data:image/[a-z+]+;base64,", "", value), validate=False)
    except (ValueError, TypeError):
        raise ImageBadResponseError("The provider's image could not be decoded.")


# ------------------------------------------------------------------------------------------------ OpenRouter
class OpenRouterImageClient:
    """OpenRouter's dedicated Image API: POST /api/v1/images {model, prompt, n, aspect_ratio} -> data[].b64_json."""

    provider = "openrouter"

    def __init__(self, api_key: str, base_url: str, model: str, aspect_ratio: str = "16:9", timeout: float = 180.0) -> None:
        self._key, self._base, self.model, self._timeout = api_key, base_url.rstrip("/"), model, timeout
        self._aspect = aspect_ratio
        self.usage = Usage()

    async def generate(self, prompt: str) -> bytes:
        payload = {"model": self.model, "prompt": prompt, "n": 1}
        if self._aspect:
            payload["aspect_ratio"] = self._aspect
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(f"{self._base}/images", json=payload, headers={"Authorization": f"Bearer {self._key}"})
        except httpx.TimeoutException:
            raise ImageTimeoutError("The image provider did not answer in time.", {"provider": self.provider})
        except httpx.HTTPError as exc:
            raise ImageGenerationUnavailableError("The image provider could not be reached.",
                                                  {"provider": self.provider, "error_type": type(exc).__name__})
        code = resp.status_code
        details = {"provider": self.provider, "status": code}
        if code in (401, 403):
            raise ImageAuthError("The provider rejected the API key or this account may not use the model.", details)
        if code == 429:
            raise ImageRateLimitedError("The image provider is rate limiting requests. Try again shortly.",
                                        {**details, "retry_after_seconds": _retry_after(resp.headers.get("retry-after"))})
        if code >= 400:
            raise ImageProviderError("The image provider rejected the request or failed.", details)
        try:
            data = _decode_b64(resp.json()["data"][0]["b64_json"])
        except (KeyError, IndexError, TypeError, ValueError):
            raise ImageBadResponseError("The provider's answer was not in the expected format.", details)
        self.usage.add(0, 0)
        return data


# ------------------------------------------------------------------------------------------------ direct OpenAI
DEFAULT_OPENAI_URL = "https://api.openai.com/v1"


class OpenAIImageClient:
    provider = "openai"

    def __init__(self, api_key: str, model: str, *, size: str = "1536x864", quality: str = "medium", base_url: Optional[str] = None,
                 timeout: float = 180.0, max_retries: int = 2, http_client: Optional[httpx.AsyncClient] = None) -> None:
        from openai import AsyncOpenAI

        self.model, self._size, self._quality = model, size, quality
        # An explicit URL always (see AnthropicClient): an empty OPENAI_BASE_URL in the environment must not become the base URL.
        self._client = AsyncOpenAI(api_key=api_key, base_url=(base_url or "").strip() or DEFAULT_OPENAI_URL, timeout=timeout, max_retries=max_retries,
                                   http_client=http_client)
        self.usage = Usage()

    async def generate(self, prompt: str) -> bytes:
        import openai

        kwargs: Dict[str, Any] = {"model": self.model, "prompt": prompt, "n": 1, "output_format": "png"}
        if self._size:
            kwargs["size"] = self._size
        if self._quality:
            kwargs["quality"] = self._quality
        try:
            resp = await self._client.images.generate(**kwargs)
        except openai.APITimeoutError:
            raise ImageTimeoutError("OpenAI did not answer in time.", {"provider": self.provider})
        except openai.APIConnectionError:
            raise ImageGenerationUnavailableError("OpenAI could not be reached.", {"provider": self.provider})
        except openai.AuthenticationError as exc:
            raise ImageAuthError("OpenAI rejected the API key.", {"provider": self.provider, "status": exc.status_code, "request_id": getattr(exc, "request_id", None)})
        except openai.PermissionDeniedError as exc:
            raise ImageAuthError("This OpenAI account may not use the image model (the organization may need to be verified).",
                                 {"provider": self.provider, "status": 403, "model": self.model, "request_id": getattr(exc, "request_id", None)})
        except openai.RateLimitError as exc:
            raise ImageRateLimitedError("OpenAI is rate limiting requests (or the account has no credit). Try again shortly.",
                                        {"provider": self.provider, "status": 429, "request_id": getattr(exc, "request_id", None),
                                         "retry_after_seconds": _retry_after(exc.response.headers.get("retry-after"))})
        except openai.NotFoundError as exc:
            raise ImageProviderError("OpenAI does not know this image model. Check OPENAI_IMAGE_MODEL.",
                                     {"provider": self.provider, "status": 404, "model": self.model, "request_id": getattr(exc, "request_id", None)})
        except openai.BadRequestError as exc:
            code = str(getattr(exc, "code", "") or "")
            if "moderation" in code or "content_policy" in code or "safety" in code:
                raise ImageRejectedError("OpenAI's safety system declined this prompt. Edit the prompt and try again.",
                                         {"provider": self.provider, "request_id": getattr(exc, "request_id", None)})
            raise ImageProviderError("OpenAI rejected the image request.", {"provider": self.provider, "status": 400, "code": scrub(code, 60),
                                     "message": scrub(getattr(exc, "message", "")), "request_id": getattr(exc, "request_id", None)})
        except openai.APIStatusError as exc:
            raise ImageProviderError("OpenAI failed to answer. Try again.",
                                     {"provider": self.provider, "status": exc.status_code, "request_id": getattr(exc, "request_id", None)})
        except openai.OpenAIError as exc:
            raise ImageProviderError("The OpenAI request failed.", {"provider": self.provider, "error_type": type(exc).__name__})
        try:
            data = _decode_b64(resp.data[0].b64_json)
        except (IndexError, TypeError, AttributeError):
            raise ImageBadResponseError("OpenAI's answer did not contain an image.", {"provider": self.provider})
        usage = getattr(resp, "usage", None)
        self.usage.add(getattr(usage, "input_tokens", 0), getattr(usage, "output_tokens", 0))
        logger.info(f"[image] provider=openai model={self.model} size={self._size} quality={self._quality} bytes={len(data)}")
        return data


# ------------------------------------------------------------------------------------------------ selection
SUPPORTED_IMAGE_PROVIDERS = ("openrouter", "openai")


def image_provider_status() -> Dict[str, Any]:
    provider = (settings.IMAGE_PROVIDER or "").strip().lower()
    if provider == "openai":
        return {"provider": provider, "model": settings.OPENAI_IMAGE_MODEL, "configured": bool(settings.OPENAI_API_KEY and settings.OPENAI_IMAGE_MODEL)}
    if provider == "openrouter":
        return {"provider": provider, "model": settings.IMAGE_GENERATION_MODEL or None,
                "configured": bool(settings.OPENROUTER_API_KEY and settings.IMAGE_GENERATION_MODEL)}
    return {"provider": provider or None, "model": None, "configured": False}


def get_image_client() -> ImageClient:
    provider = (settings.IMAGE_PROVIDER or "").strip().lower()
    if provider == "openai":
        if not settings.OPENAI_API_KEY or not settings.OPENAI_IMAGE_MODEL:
            raise ImageGenerationUnavailableError("Image generation is not configured (set OPENAI_API_KEY and OPENAI_IMAGE_MODEL).",
                                                  {"provider": provider})
        return OpenAIImageClient(settings.OPENAI_API_KEY, settings.OPENAI_IMAGE_MODEL, size=settings.OPENAI_IMAGE_SIZE,
                                 quality=settings.OPENAI_IMAGE_QUALITY, base_url=settings.OPENAI_BASE_URL,
                                 timeout=settings.IMAGE_TIMEOUT_SECONDS, max_retries=settings.LLM_MAX_RETRIES)
    if provider == "openrouter":
        if not settings.OPENROUTER_API_KEY or not settings.IMAGE_GENERATION_MODEL:
            raise ImageGenerationUnavailableError(
                "Image generation is not configured (set IMAGE_GENERATION_MODEL and OPENROUTER_API_KEY).", {"provider": provider})
        return OpenRouterImageClient(settings.OPENROUTER_API_KEY, settings.OPENROUTER_BASE_URL, settings.IMAGE_GENERATION_MODEL,
                                     settings.IMAGE_ASPECT_RATIO, settings.IMAGE_TIMEOUT_SECONDS)
    raise ImageGenerationUnavailableError(f"Unknown IMAGE_PROVIDER {provider!r}; use one of: {', '.join(SUPPORTED_IMAGE_PROVIDERS)}.",
                                          {"provider": provider})
