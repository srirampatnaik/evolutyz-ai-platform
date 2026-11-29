"""S3-compatible object storage (Neon Object Storage, Cloudflare R2, MinIO, AWS S3 ...) behind the ``FileStorage`` seam.

* Path-style addressing and Signature V4 only (what Neon Object Storage supports). No presigned or public URLs are ever
  produced: objects are private and only the authenticated backend reads them, so bucket credentials never reach a browser.
* Keys are validated by the same rules as the local backend and are always server generated.
* ``boto3`` is imported lazily so the local development image does not pay for it unless this backend is selected.
* Errors never contain credentials: only the error CODE returned by the service is surfaced.
"""
from __future__ import annotations

import re
import threading
from typing import Any, Optional

from app.brain.ingestion.storage import _KEY_RE, FileStorage, StorageError, StorageObjectMissing
from app.core.config import settings

_MISSING_CODES = {"NoSuchKey", "404", "NotFound"}


def _code(exc: Exception) -> str:
    resp = getattr(exc, "response", None) or {}
    return str((resp.get("Error") or {}).get("Code") or exc.__class__.__name__)


def build_client(endpoint_url: Optional[str], region: str, access_key: str, secret_key: str) -> Any:
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3", endpoint_url=endpoint_url or None, region_name=region or "us-east-1",
        aws_access_key_id=access_key, aws_secret_access_key=secret_key,
        # boto3 >= 1.36 adds CRC32 checksum headers to every request by default; S3-compatible stores (Neon documents the same switch for
        # its JavaScript SDK: requestChecksumCalculation = WHEN_REQUIRED) may not accept them. Only send/validate checksums when required.
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"},   # path-style ONLY
                      request_checksum_calculation="when_required", response_checksum_validation="when_required",
                      retries={"max_attempts": 3, "mode": "standard"}, connect_timeout=5, read_timeout=30,
                      max_pool_connections=4),
    )


class S3FileStorage(FileStorage):
    backend_name = "s3"

    def __init__(self, bucket: str, client: Any, prefix: str = "") -> None:
        if not bucket:
            raise StorageError("S3 storage is not configured (S3_BUCKET is empty).")
        self.bucket, self.client = bucket, client
        self.prefix = prefix.strip("/")
        if self.prefix and not re.fullmatch(r"[a-z0-9][a-z0-9_.\-/]*", self.prefix):
            raise StorageError("S3_KEY_PREFIX must be lowercase letters, digits, '-', '_', '.', '/'.")

    def _key(self, key: str) -> str:
        if not _KEY_RE.match(key) or ".." in key:
            raise StorageError(f"Invalid storage key: {key!r}")
        return f"{self.prefix}/{key}" if self.prefix else key

    def put(self, key: str, data: bytes) -> None:
        try:
            self.client.put_object(Bucket=self.bucket, Key=self._key(key), Body=data)
        except StorageError:
            raise
        except Exception as exc:
            raise StorageError(f"Could not write object ({_code(exc)})") from exc

    def get(self, key: str) -> bytes:
        try:
            body = self.client.get_object(Bucket=self.bucket, Key=self._key(key))["Body"]
            try:
                return body.read()
            finally:
                close = getattr(body, "close", None)
                if close:
                    close()
        except StorageError:
            raise
        except Exception as exc:
            if _code(exc) in _MISSING_CODES:
                raise StorageObjectMissing(f"Stored object not found: {key}") from exc
            raise StorageError(f"Could not read object ({_code(exc)})") from exc

    def delete(self, key: str) -> None:
        try:
            self.client.delete_object(Bucket=self.bucket, Key=self._key(key))   # S3 semantics: deleting a missing key is a no-op
        except StorageError:
            raise
        except Exception as exc:
            raise StorageError(f"Could not delete object ({_code(exc)})") from exc

    def exists(self, key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=self._key(key))
            return True
        except StorageError:
            raise
        except Exception as exc:
            if _code(exc) in _MISSING_CODES:
                return False
            raise StorageError(f"Could not check object ({_code(exc)})") from exc


_lock = threading.Lock()
_cached: Optional[S3FileStorage] = None
_cached_for: Optional[tuple] = None


def get_s3_storage() -> S3FileStorage:
    """Process-wide instance (a boto3 client is expensive to build and thread-safe to share)."""
    global _cached, _cached_for
    ident = (settings.S3_ENDPOINT_URL, settings.S3_BUCKET, settings.S3_REGION, settings.S3_ACCESS_KEY, settings.S3_KEY_PREFIX)
    with _lock:
        if _cached is None or _cached_for != ident:
            if not (settings.S3_BUCKET and settings.S3_ACCESS_KEY and settings.S3_SECRET_KEY):
                raise StorageError("S3 storage is not configured (S3_BUCKET, S3_ACCESS_KEY and S3_SECRET_KEY are required).")
            client = build_client(settings.S3_ENDPOINT_URL, settings.S3_REGION, settings.S3_ACCESS_KEY, settings.S3_SECRET_KEY)
            _cached, _cached_for = S3FileStorage(settings.S3_BUCKET, client, settings.S3_KEY_PREFIX), ident
        return _cached
