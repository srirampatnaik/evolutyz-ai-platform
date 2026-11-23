"""Image generation seam (MVP). Provider = OpenRouter image-capable model, configured by IMAGE_GENERATION_MODEL.
Without that setting (or the API key) generation is reported as unavailable; nothing is faked. Output is validated
(PNG/JPEG/WEBP magic bytes, size cap) and never executed or rendered as SVG."""
import base64
import re
from typing import Optional, Protocol, Tuple

import httpx

from app.core.config import settings
from app.core.exceptions import EvolutyzBaseException

MAX_IMAGE_BYTES = 8 * 1024 * 1024
_MAGIC = ((b"\x89PNG\r\n\x1a\n", "png", "image/png"), (b"\xff\xd8\xff", "jpg", "image/jpeg"), (b"RIFF", "webp", "image/webp"))


class ImageGenerationUnavailableError(EvolutyzBaseException):
    status_code = 503
    code = "IMAGE_GENERATION_UNAVAILABLE"


class ImageClient(Protocol):
    model: str

    async def generate(self, prompt: str) -> bytes: ...


def sniff_image(data: bytes) -> Tuple[str, str]:
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageGenerationUnavailableError("The generated image is too large.")
    for magic, ext, ctype in _MAGIC:
        if data.startswith(magic) and (ext != "webp" or data[8:12] == b"WEBP"):
            return ext, ctype
    raise ImageGenerationUnavailableError("The provider did not return a PNG, JPEG or WEBP image.")


class OpenRouterImageClient:
    """OpenRouter's dedicated Image API: POST /api/v1/images {model, prompt, n, aspect_ratio} -> data[].b64_json.
    Works for every image model (including image-only ones), unlike the older chat/completions + modalities route."""

    def __init__(self, api_key: str, base_url: str, model: str, aspect_ratio: str = "16:9", timeout: float = 180.0) -> None:
        self._key, self._base, self.model, self._timeout = api_key, base_url.rstrip("/"), model, timeout
        self._aspect = aspect_ratio

    async def generate(self, prompt: str) -> bytes:
        payload = {"model": self.model, "prompt": prompt, "n": 1}
        if self._aspect:
            payload["aspect_ratio"] = self._aspect
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(f"{self._base}/images", json=payload, headers={"Authorization": f"Bearer {self._key}"})
            resp.raise_for_status()
            b64 = resp.json()["data"][0]["b64_json"]
            return base64.b64decode(re.sub(r"^data:image/[a-z+]+;base64,", "", b64), validate=False)
        except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError) as exc:
            # Never include the request (headers) or the response body in the message.
            raise ImageGenerationUnavailableError("The image request failed.", {"error_type": type(exc).__name__})


def get_image_client() -> ImageClient:
    if not settings.OPENROUTER_API_KEY or not settings.IMAGE_GENERATION_MODEL:
        raise ImageGenerationUnavailableError(
            "Image generation is not configured (set IMAGE_GENERATION_MODEL and OPENROUTER_API_KEY).")
    return OpenRouterImageClient(settings.OPENROUTER_API_KEY, settings.OPENROUTER_BASE_URL, settings.IMAGE_GENERATION_MODEL,
                                  settings.IMAGE_ASPECT_RATIO)
