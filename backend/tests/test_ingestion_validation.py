"""File validation (extension, real content, size) and original-file storage."""
import io
import os
import stat
import zipfile

import pytest

from app.core.exceptions import DomainValidationError, PayloadTooLargeError, UnsupportedFileError
from app.brain.ingestion.storage import (
    LocalFileStorage, StorageError, StorageObjectMissing, get_storage, new_storage_key,
)
from app.brain.ingestion.types import FileKind
from app.brain.ingestion.validation import (
    detect_file, read_upload, sanitize_filename, sha256_hex, validate_size,
)
from tests.knowledge_helpers import DOCX_MIME, make_docx, make_pdf, sample_txt

LIMIT = 10 * 1024 * 1024


@pytest.mark.parametrize(
    "name,ctype,data,kind",
    [
        ("a.pdf", "application/pdf", make_pdf([["hello world"]]), FileKind.PDF),
        ("a.PDF", "application/pdf", make_pdf([["hello world"]]), FileKind.PDF),
        ("a.docx", DOCX_MIME, make_docx([("p", "hello")]), FileKind.DOCX),
        ("a.txt", "text/plain", sample_txt(), FileKind.TXT),
        ("a.md", "text/markdown", b"# Title\n\nbody text", FileKind.MARKDOWN),
        ("a.markdown", "text/plain", b"# Title\n\nbody text", FileKind.MARKDOWN),   # browsers send text/plain for .md
        ("a.txt", "application/octet-stream", sample_txt(), FileKind.TXT),          # generic type tolerated
        ("a.txt", None, sample_txt(), FileKind.TXT),
    ],
)
def test_supported_formats_accepted(name, ctype, data, kind):
    assert detect_file(name, ctype, data, LIMIT).kind == kind


@pytest.mark.parametrize("name", ["malware.exe", "page.html", "sheet.xlsx", "noextension", "archive.tar.gz", ".pdf.exe"])
def test_unsupported_extensions_rejected(name):
    with pytest.raises(UnsupportedFileError) as exc:
        detect_file(name, None, b"data", LIMIT)
    assert exc.value.details["code"] == "UNSUPPORTED_EXTENSION"


def test_content_must_match_extension():
    with pytest.raises(UnsupportedFileError) as exc:  # a text file renamed .pdf
        detect_file("fake.pdf", "application/pdf", b"just some text, not a pdf", LIMIT)
    assert exc.value.details["code"] == "CONTENT_MISMATCH"
    with pytest.raises(UnsupportedFileError):          # a real PDF renamed .txt
        detect_file("renamed.txt", "text/plain", make_pdf([["x"]]), LIMIT)
    with pytest.raises(UnsupportedFileError):          # zip that is not a DOCX
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("hello.txt", "hi")
        detect_file("a.docx", DOCX_MIME, buf.getvalue(), LIMIT)
    with pytest.raises(UnsupportedFileError):          # binary garbage as text
        detect_file("a.txt", "text/plain", b"\x00\x01\x02binary", LIMIT)
    with pytest.raises(UnsupportedFileError):          # invalid UTF-8
        detect_file("a.txt", "text/plain", b"caf\xe9 not utf8", LIMIT)


def test_declared_content_type_must_match():
    with pytest.raises(UnsupportedFileError) as exc:
        detect_file("a.pdf", "image/png", make_pdf([["x"]]), LIMIT)
    assert exc.value.details["code"] == "CONTENT_TYPE_MISMATCH"


def test_docx_zip_bomb_guard():
    data = make_docx([("p", "x" * 5000)])
    with pytest.raises(UnsupportedFileError) as exc:
        detect_file("a.docx", DOCX_MIME, data, max_uncompressed=1000)
    assert exc.value.details["code"] == "ARCHIVE_TOO_LARGE"


def test_size_limits():
    validate_size(100, 100)
    with pytest.raises(PayloadTooLargeError):
        validate_size(101, 100)
    with pytest.raises(DomainValidationError) as exc:
        validate_size(0, 100)
    assert exc.value.details["code"] == "EMPTY_FILE"


class _FakeUpload:
    def __init__(self, data: bytes):
        self._buf = io.BytesIO(data)

    async def read(self, n: int) -> bytes:
        return self._buf.read(n)


async def test_read_upload_streams_hash_and_enforces_limit():
    data = b"a" * 5000
    got, digest = await read_upload(_FakeUpload(data), 10_000, chunk_size=1024)
    assert got == data and digest == sha256_hex(data)
    with pytest.raises(PayloadTooLargeError):
        await read_upload(_FakeUpload(data), 4999, chunk_size=1024)
    with pytest.raises(DomainValidationError):
        await read_upload(_FakeUpload(b""), 100)


def test_filename_sanitising():
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("C:\\Users\\x\\report.pdf") == "report.pdf"
    assert sanitize_filename("bad\x00name\n.txt") == "badname.txt"
    assert sanitize_filename("") == "upload" and sanitize_filename(None) == "upload"
    assert len(sanitize_filename("a" * 1000 + ".txt")) <= 255


# ------------------------------------------------------------------ storage
def test_local_storage_roundtrip_and_permissions(tmp_path):
    st = LocalFileStorage(str(tmp_path / "root"))
    key = new_storage_key("product:widget")
    assert key.startswith("product-widget/") and ".." not in key
    st.put(key, b"original bytes")
    assert st.exists(key) and st.get(key) == b"original bytes"
    path = st.root / key
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600          # owner-only file
    assert stat.S_IMODE(os.stat(st.root).st_mode) == 0o700       # owner-only directory
    assert not [p for p in path.parent.iterdir() if ".tmp-" in p.name]  # atomic write leaves no temp files
    st.delete(key)
    assert not st.exists(key)
    st.delete(key)  # idempotent
    with pytest.raises(StorageObjectMissing):
        st.get(key)


@pytest.mark.parametrize("key", ["../escape", "/abs/path", "a/../../b", "UPPER/case", "a b/c", "", "a//b"])
def test_local_storage_rejects_unsafe_keys(tmp_path, key):
    with pytest.raises(StorageError):
        LocalFileStorage(str(tmp_path)).put(key, b"x")


def test_storage_keys_are_unique_and_never_use_filenames():
    keys = {new_storage_key("corporate") for _ in range(100)}
    assert len(keys) == 100


def test_get_storage_uses_configured_backend(monkeypatch):
    from app.core.config import settings

    assert get_storage().backend_name == "local"
    monkeypatch.setattr(settings, "KNOWLEDGE_STORAGE_BACKEND", "s3")
    with pytest.raises(StorageError):  # future backend: explicit error, no silent fallback
        get_storage()
