"""Original-file storage abstraction.

``FileStorage`` is the seam for object storage: an S3 / Cloudflare R2 implementation can be added
later (settings S3_* already exist) without touching the pipeline. Binary content never goes into
PostgreSQL; only the storage key is persisted.
"""
import os
import re
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional

from app.core.config import settings

_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_.\-]*(/[a-z0-9][a-z0-9_.\-]*)*$")
_BACKEND_ROOT = Path(__file__).resolve().parents[3]  # .../backend


class StorageError(Exception):
    """Storage infrastructure failure (treated as transient by the processor)."""


class StorageObjectMissing(StorageError):
    pass


class FileStorage(ABC):
    backend_name: str

    @abstractmethod
    def put(self, key: str, data: bytes) -> None: ...

    @abstractmethod
    def get(self, key: str) -> bytes: ...

    @abstractmethod
    def delete(self, key: str) -> None: ...

    @abstractmethod
    def exists(self, key: str) -> bool: ...


def new_storage_key(scope_key: str) -> str:
    """Server-generated key. Never derived from the client filename."""
    scope_dir = re.sub(r"[^a-z0-9]+", "-", scope_key.lower()).strip("-") or "scope"
    oid = uuid.uuid4().hex
    return f"{scope_dir}/{oid[:2]}/{oid}"


class LocalFileStorage(FileStorage):
    """Local-development storage under a dedicated directory (owner-only permissions)."""

    backend_name = "local"

    def __init__(self, root: str) -> None:
        path = Path(root)
        if not path.is_absolute():
            path = _BACKEND_ROOT / path
        self.root = path.resolve()

    def _path(self, key: str) -> Path:
        if not _KEY_RE.match(key) or ".." in key:
            raise StorageError(f"Invalid storage key: {key!r}")
        path = (self.root / key).resolve()
        if self.root not in path.parents:
            raise StorageError("Storage key escapes the storage root.")
        return path

    def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(self.root, 0o700)
            tmp = path.with_name(path.name + f".tmp-{uuid.uuid4().hex[:8]}")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, path)  # atomic: readers never see a partial file
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except OSError as exc:
            raise StorageError(f"Could not write object: {exc.__class__.__name__}") from exc

    def get(self, key: str) -> bytes:
        path = self._path(key)
        try:
            return path.read_bytes()
        except FileNotFoundError as exc:
            raise StorageObjectMissing(f"Stored object not found: {key}") from exc
        except OSError as exc:
            raise StorageError(f"Could not read object: {exc.__class__.__name__}") from exc

    def delete(self, key: str) -> None:
        try:
            self._path(key).unlink(missing_ok=True)
        except OSError as exc:
            raise StorageError(f"Could not delete object: {exc.__class__.__name__}") from exc

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()


def get_storage(backend: Optional[str] = None) -> FileStorage:
    backend = (backend or settings.KNOWLEDGE_STORAGE_BACKEND).lower()
    if backend == "local":
        return LocalFileStorage(settings.KNOWLEDGE_STORAGE_DIR)
    if backend in ("s3", "r2"):                       # any S3-compatible service (Neon Object Storage, R2, MinIO, AWS)
        from app.brain.ingestion.s3_storage import get_s3_storage    # lazy: boto3 is imported only when selected
        return get_s3_storage()
    raise StorageError(f"Storage backend '{backend}' is not implemented.")
