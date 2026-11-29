"""S3FileStorage against a mocked client (no network, no credentials), plus the same contract on the local backend."""
import io

import pytest
from botocore.exceptions import ClientError

from app.brain.ingestion.s3_storage import S3FileStorage, build_client, get_s3_storage
from app.brain.ingestion.storage import LocalFileStorage, StorageError, StorageObjectMissing, get_storage
from app.core.config import settings


class FakeS3:
    """Just enough of the boto3 S3 client; records every call so tests can assert on keys and arguments."""

    def __init__(self, fail_with: str | None = None):
        self.objects: dict[tuple[str, str], bytes] = {}
        self.calls: list[tuple] = []
        self.fail_with = fail_with

    def _maybe_fail(self, op):
        if self.fail_with:
            raise ClientError({"Error": {"Code": self.fail_with, "Message": "secret-token-should-not-leak"}}, op)

    def put_object(self, Bucket, Key, Body):
        self._maybe_fail("PutObject")
        self.calls.append(("put", Bucket, Key))
        self.objects[(Bucket, Key)] = bytes(Body)

    def get_object(self, Bucket, Key):
        self._maybe_fail("GetObject")
        self.calls.append(("get", Bucket, Key))
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "missing"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def head_object(self, Bucket, Key):
        self._maybe_fail("HeadObject")
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "404", "Message": "nf"}}, "HeadObject")
        return {}

    def delete_object(self, Bucket, Key):
        self._maybe_fail("DeleteObject")
        self.calls.append(("delete", Bucket, Key))
        self.objects.pop((Bucket, Key), None)


def backends(tmp_path):
    return [("local", LocalFileStorage(str(tmp_path / "root"))), ("s3", S3FileStorage("bkt", FakeS3()))]


def test_storage_contract_is_identical_for_local_and_s3(tmp_path):
    for name, st in backends(tmp_path):
        key = "blog-images/abc/slot-1234.png"
        assert not st.exists(key), name
        st.put(key, b"\x89PNG-data")
        assert st.exists(key), name
        assert st.get(key) == b"\x89PNG-data", name
        st.put(key, b"replaced")
        assert st.get(key) == b"replaced", name
        st.delete(key)
        st.delete(key)                                  # deleting twice is a no-op on both
        assert not st.exists(key), name
        with pytest.raises(StorageObjectMissing):
            st.get(key)


@pytest.mark.parametrize("bad", ["../etc/passwd", "/abs", "a//b", "UPPER/case.png", "a/../b", "", "a b"])
def test_invalid_keys_are_rejected_before_any_request(bad):
    fake = FakeS3()
    st = S3FileStorage("bkt", fake)
    for op in (lambda: st.put(bad, b"x"), lambda: st.get(bad), lambda: st.delete(bad), lambda: st.exists(bad)):
        with pytest.raises(StorageError):
            op()
    assert fake.calls == []


def test_prefix_is_applied_and_validated():
    fake = FakeS3()
    st = S3FileStorage("bkt", fake, prefix="/evolutyz/prod/")
    st.put("blog-images/x/y.png", b"1")
    assert ("put", "bkt", "evolutyz/prod/blog-images/x/y.png") in fake.calls
    with pytest.raises(StorageError):
        S3FileStorage("bkt", fake, prefix="Bad Prefix!")


def test_service_errors_become_storage_errors_without_leaking_details():
    st = S3FileStorage("bkt", FakeS3(fail_with="AccessDenied"))
    for op in (lambda: st.put("a/b.png", b"x"), lambda: st.get("a/b.png"), lambda: st.delete("a/b.png"), lambda: st.exists("a/b.png")):
        with pytest.raises(StorageError) as ei:
            op()
        assert "AccessDenied" in str(ei.value)
        assert "secret-token-should-not-leak" not in str(ei.value)
    assert not isinstance(StorageError("x"), StorageObjectMissing)


def test_bucket_is_required():
    with pytest.raises(StorageError):
        S3FileStorage("", FakeS3())


def test_real_client_is_configured_for_path_style_and_sigv4_without_network():
    client = build_client("https://objects.example.test", "us-east-1", "AKIAEXAMPLE", "secret")
    cfg = client.meta.config
    assert cfg.s3["addressing_style"] == "path"
    assert cfg.signature_version == "s3v4"
    assert cfg.request_checksum_calculation == "when_required" and cfg.response_checksum_validation == "when_required"   # no CRC32 headers an S3-compatible store may reject
    # path-style: the bucket is in the PATH, never in the host name (Neon Object Storage requires this)
    url = client.generate_presigned_url("get_object", Params={"Bucket": "bkt", "Key": "k/o.png"}, ExpiresIn=60)
    assert url.startswith("https://objects.example.test/bkt/k/o.png?")


def test_factory_selects_backends_and_never_falls_back(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "KNOWLEDGE_STORAGE_BACKEND", "local")
    assert get_storage().backend_name == "local"
    monkeypatch.setattr(settings, "KNOWLEDGE_STORAGE_BACKEND", "s3")
    monkeypatch.setattr(settings, "S3_BUCKET", None)
    with pytest.raises(StorageError):                    # misconfigured s3 must fail loudly, not quietly use local disk
        get_storage()
    monkeypatch.setattr(settings, "S3_BUCKET", "bkt")
    monkeypatch.setattr(settings, "S3_ACCESS_KEY", "ak")
    monkeypatch.setattr(settings, "S3_SECRET_KEY", "sk")
    monkeypatch.setattr(settings, "S3_ENDPOINT_URL", "https://objects.example.test")
    st = get_storage()
    assert st.backend_name == "s3" and get_s3_storage() is st      # one shared, cached client
