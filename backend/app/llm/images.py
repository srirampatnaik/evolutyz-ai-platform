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
    def __init__(self, api_key: str, base_url: str, model: str, timeout: float = 180.0) -> None:
        self._key, self._base, self.model, self._timeout = api_key, base_url.rstrip("/"), model, timeout

    async def generate(self, prompt: str) -> bytes:
        # Models that output text AND images take ["image", "text"]; image-only models (FLUX, Recraft, Seedream ...)
        # reject that and need ["image"]. Try the first, retry once with the second on a 4xx.
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                for modalities in (["image", "text"], ["image"]):
                    payload = {"model": self.model, "modalities": modalities, "messages": [{"role": "user", "content": prompt}]}
                    resp = await client.post(f"{self._base}/chat/completions", json=payload, headers={"Authorization": f"Bearer {self._key}"})
                    if resp.status_code < 400 or resp.status_code >= 500 or modalities == ["image"]:
                        break
            resp.raise_for_status()
            images = resp.json()["choices"][0]["message"].get("images") or []
            url = images[0]["image_url"]["url"]
            match = re.match(r"^data:image/[a-z+]+;base64,(.+)$", url, re.S)
            if not match:
                raise ValueError("not a data URL")
            return base64.b64decode(match.group(1), validate=False)
        except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError) as exc:
            raise ImageGenerationUnavailableError("The image request failed.", {"error_type": type(exc).__name__})


def get_image_client() -> ImageClient:
    if not settings.OPENROUTER_API_KEY or not settings.IMAGE_GENERATION_MODEL:
        raise ImageGenerationUnavailableError(
            "Image generation is not configured (set IMAGE_GENERATION_MODEL and OPENROUTER_API_KEY).")
    return OpenRouterImageClient(settings.OPENROUTER_API_KEY, settings.OPENROUTER_BASE_URL, settings.IMAGE_GENERATION_MODEL)
