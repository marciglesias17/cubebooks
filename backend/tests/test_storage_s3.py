"""S3 storage backend tests, mocked with moto.

The existing suite runs with the default local backend and guards that mode;
this file only covers the S3 dispatch. It skips gracefully when moto is not
installed so the suite stays green on stripped-down environments.
"""

import pytest

pytest.importorskip("moto", reason="moto not installed; skipping S3 storage tests")

import boto3  # noqa: E402
from moto import mock_aws  # noqa: E402

from app.core import storage  # noqa: E402
from app.core.config import get_infra  # noqa: E402

BUCKET = "cubebooks-test"


def _reload_settings() -> None:
    """Force settings + client re-read after environment changes."""
    get_infra.cache_clear()
    storage._reset_s3_client()


@pytest.fixture
def s3_env(monkeypatch):
    monkeypatch.setenv("CUBEBOOKS_STORAGE_BACKEND", "s3")
    monkeypatch.setenv("CUBEBOOKS_S3_BUCKET", BUCKET)
    monkeypatch.setenv("CUBEBOOKS_S3_ENDPOINT_URL", "")
    monkeypatch.setenv("CUBEBOOKS_S3_REGION", "us-east-1")
    monkeypatch.setenv("CUBEBOOKS_S3_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("CUBEBOOKS_S3_SECRET_ACCESS_KEY", "testing")
    _reload_settings()
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
        yield
    # monkeypatch restores the environment right after; clearing the caches
    # here makes the next get_infra() call re-read the (local) test env.
    _reload_settings()


def test_store_read_roundtrip(s3_env):
    data = b"%PDF-1.7 hello s3"
    digest, rel = storage.store_bytes(data, suffix=".pdf")
    assert digest == storage.sha256_hex(data)
    # Backend-agnostic relative path (no bucket/prefix baked in).
    assert rel == f"{digest[:2]}/{digest}.pdf"
    assert storage.read_bytes(rel) == data


def test_store_bytes_is_deduplicated(s3_env):
    data = b"same bytes twice"
    first = storage.store_bytes(data, suffix=".pdf")
    second = storage.store_bytes(data, suffix=".pdf")
    assert first == second
    client = storage._get_s3_client()
    listed = client.list_objects_v2(Bucket=BUCKET, Prefix=get_infra().s3_prefix)
    assert listed["KeyCount"] == 1


def test_read_resolves_legacy_local_paths(s3_env):
    """A storage_path written under the local backend (yyyy/mm/sha) keeps
    resolving after an object copy into the bucket: no DB rewrite needed."""
    rel = "2026/07/abc123.pdf"
    data = b"copied from local backend"
    client = storage._get_s3_client()
    client.put_object(Bucket=BUCKET, Key=f"{get_infra().s3_prefix}{rel}", Body=data)
    assert storage.read_bytes(rel) == data


def test_missing_config_raises_runtime_error(monkeypatch):
    monkeypatch.setenv("CUBEBOOKS_STORAGE_BACKEND", "s3")
    monkeypatch.delenv("CUBEBOOKS_S3_BUCKET", raising=False)
    monkeypatch.delenv("CUBEBOOKS_S3_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("CUBEBOOKS_S3_SECRET_ACCESS_KEY", raising=False)
    _reload_settings()
    try:
        with pytest.raises(RuntimeError, match="CUBEBOOKS_S3_BUCKET"):
            storage.store_bytes(b"boom")
        with pytest.raises(RuntimeError, match="CUBEBOOKS_S3_SECRET_ACCESS_KEY"):
            storage.read_bytes("ab/abc123")
    finally:
        _reload_settings()
