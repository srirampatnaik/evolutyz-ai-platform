"""Upload validation: size limits, extension, real content sniffing and filename sanitising."""
import hashlib
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from typing import Optional, Tuple

from app.core.exceptions import DomainValidationError, PayloadTooLargeError, UnsupportedFileError
from app.brain.ingestion.types import FileKind

_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# extension -> (kind, canonical detected content type, acceptable client-declared content types)
SUPPORTED = {
    ".pdf": (FileKind.PDF, "application/pdf", {"application/pdf", "application/x-pdf"}),
    ".docx": (FileKind.DOCX, _DOCX_MIME, {_DOCX_MIME}),
    ".txt": (FileKind.TXT, "text/plain", {"text/plain"}),
    ".md": (FileKind.MARKDOWN, "text/markdown", {"text/markdown", "text/x-markdown", "text/plain"}),
    ".markdown": (FileKind.MARKDOWN, "text/markdown", {"text/markdown", "text/x-markdown", "text/plain"}),
}
_GENERIC_TYPES = {"", "application/octet-stream", "binary/octet-stream"}
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class DetectedFile:
    kind: FileKind
    extension: str
    content_type: str


def sanitize_filename(name: Optional[str]) -> str:
    """Display-only filename: basename, no control chars, bounded length. Never used as a path."""
    name = (name or "").replace("\\", "/").split("/")[-1]
    name = unicodedata.normalize("NFC", _CONTROL_RE.sub("", name)).strip().strip(".")
    return name[:255] or "upload"


def validate_size(size: int, limit: int) -> None:
    if size <= 0:
        raise DomainValidationError("The uploaded file is empty.", {"code": "EMPTY_FILE"})
    if size > limit:
        raise PayloadTooLargeError(
            f"File exceeds the maximum allowed size of {limit} bytes.", {"limit_bytes": limit}
        )


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def read_upload(upload, limit: int, chunk_size: int = 1024 * 1024) -> Tuple[bytes, str]:
    """Read an UploadFile in chunks, enforcing the size limit while streaming; returns (bytes, sha256)."""
    buf = io.BytesIO()
    digest = hashlib.sha256()
    total = 0
    while True:
        part = await upload.read(chunk_size)
        if not part:
            break
        total += len(part)
        if total > limit:
            raise PayloadTooLargeError(
                f"File exceeds the maximum allowed size of {limit} bytes.", {"limit_bytes": limit}
            )
        buf.write(part)
        digest.update(part)
    validate_size(total, limit)
    return buf.getvalue(), digest.hexdigest()


def _is_docx(data: bytes, max_uncompressed: int) -> bool:
    if not data.startswith(b"PK\x03\x04"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                return False
            total = sum(i.file_size for i in zf.infolist())
            if total > max_uncompressed:
                raise UnsupportedFileError(
                    "DOCX expands beyond the allowed uncompressed size.", {"code": "ARCHIVE_TOO_LARGE"}
                )
            return True
    except zipfile.BadZipFile:
        return False


def _is_text(data: bytes) -> bool:
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    return True


def detect_file(filename: str, declared_type: Optional[str], data: bytes, max_uncompressed: int) -> DetectedFile:
    """Validate extension, declared MIME type and the REAL content signature; they must agree."""
    ext = ""
    base = sanitize_filename(filename).lower()
    if "." in base:
        ext = "." + base.rsplit(".", 1)[1]
    if ext not in SUPPORTED:
        raise UnsupportedFileError(
            f"Unsupported file extension '{ext or '(none)'}'.",
            {"code": "UNSUPPORTED_EXTENSION", "supported": sorted(SUPPORTED)},
        )
    kind, canonical, declared_ok = SUPPORTED[ext]

    declared = (declared_type or "").split(";")[0].strip().lower()
    if declared not in _GENERIC_TYPES and declared not in declared_ok:
        raise UnsupportedFileError(
            "Declared content type does not match the file extension.",
            {"code": "CONTENT_TYPE_MISMATCH", "declared": declared, "extension": ext},
        )

    if kind == FileKind.PDF:
        ok = b"%PDF-" in data[:1024]
    elif kind == FileKind.DOCX:
        ok = _is_docx(data, max_uncompressed)
    else:  # TXT / MARKDOWN: must be real UTF-8 text, not a renamed binary
        ok = not data.startswith((b"%PDF-", b"PK\x03\x04")) and _is_text(data)
    if not ok:
        raise UnsupportedFileError(
            f"File content does not match its '{ext}' extension.", {"code": "CONTENT_MISMATCH", "extension": ext}
        )
    return DetectedFile(kind=kind, extension=ext, content_type=canonical)
