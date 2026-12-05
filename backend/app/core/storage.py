"""Content-addressed document storage with pluggable backends.

Backends (selected via CUBEBOOKS_STORAGE_BACKEND, default "local"):
  - local: files under {docs_path}/{yyyy}/{mm}/{sha256}{ext}
  - s3:    objects under s3://{bucket}/{s3_prefix}{sha256[:2]}/{sha256}{ext}
           on any S3-compatible store (AWS, Wasabi, Cloudflare R2, MinIO).

The database keeps metadata only (documents table); the ``storage_path``
persisted there is always the backend-agnostic *relative* path returned by
``store_bytes`` (never a bucket URL), so switching backends later only
requires copying the objects — existing rows keep resolving because
``read_bytes`` maps the same relative path onto whichever backend is active.
Binary content is immutable: the same bytes always map to the same path, and
re-uploading is a no-op.
"""

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.config import get_infra

# Lazy boto3 client singleton; created on first S3 use only.
_s3_client: Any = None


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def store_bytes(data: bytes, suffix: str = "") -> tuple[str, str]:
    """Persist bytes and return (sha256, relative_storage_path)."""
    if get_infra().storage_backend == "s3":
        return _s3_store_bytes(data, suffix)
    return _local_store_bytes(data, suffix)


def read_bytes(relative_path: str) -> bytes:
    if get_infra().storage_backend == "s3":
        return _s3_read_bytes(relative_path)
    return (Path(get_infra().docs_path) / relative_path).read_bytes()


# --- local backend ---------------------------------------------------------


def _local_store_bytes(data: bytes, suffix: str) -> tuple[str, str]:
    digest = sha256_hex(data)
    now = datetime.now(UTC)
    rel = Path(f"{now.year:04d}/{now.month:02d}") / f"{digest}{suffix}"
    abs_path = Path(get_infra().docs_path) / rel
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    if not abs_path.exists():
        abs_path.write_bytes(data)
    return digest, str(rel)


# --- S3-compatible backend ---------------------------------------------------


def _get_s3_client() -> Any:
    """Return the lazily created boto3 S3 client (singleton).

    Raises a clear RuntimeError on first use when the backend is set to "s3"
    but the required settings are missing, so misconfiguration surfaces as an
    actionable message instead of an opaque boto3 error.
    """
    global _s3_client
    if _s3_client is None:
        infra = get_infra()
        missing = [
            name
            for name, value in (
                ("CUBEBOOKS_S3_BUCKET", infra.s3_bucket),
                ("CUBEBOOKS_S3_ACCESS_KEY_ID", infra.s3_access_key_id),
                ("CUBEBOOKS_S3_SECRET_ACCESS_KEY", infra.s3_secret_access_key),
            )
            if not value
        ]
        if missing:
            raise RuntimeError(
                "CUBEBOOKS_STORAGE_BACKEND is 's3' but required settings are missing: "
                + ", ".join(missing)
            )
        # Imported lazily: local-mode deployments never pay the boto3 import.
        import boto3
        from botocore.config import Config

        _s3_client = boto3.client(
            "s3",
            endpoint_url=infra.s3_endpoint_url or None,  # empty -> AWS
            region_name=infra.s3_region or None,
            aws_access_key_id=infra.s3_access_key_id,
            aws_secret_access_key=infra.s3_secret_access_key,
            # Path-style addressing for broad S3-compatible support (MinIO, ...).
            config=Config(s3={"addressing_style": "path"}),
        )
    return _s3_client


def _reset_s3_client() -> None:
    """Drop the cached client (tests call this after changing settings)."""
    global _s3_client
    _s3_client = None


def _s3_key(relative_path: str) -> str:
    return f"{get_infra().s3_prefix}{relative_path}"


def _s3_store_bytes(data: bytes, suffix: str) -> tuple[str, str]:
    digest = sha256_hex(data)
    rel = f"{digest[:2]}/{digest}{suffix}"
    client = _get_s3_client()
    bucket = get_infra().s3_bucket
    key = _s3_key(rel)
    # Upload if absent: content is immutable, so an existing key is a no-op.
    try:
        client.head_object(Bucket=bucket, Key=key)
    except client.exceptions.ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code not in ("404", "NoSuchKey", "NotFound"):
            raise
        client.put_object(Bucket=bucket, Key=key, Body=data)
    return digest, rel


def _s3_read_bytes(relative_path: str) -> bytes:
    client = _get_s3_client()
    obj = client.get_object(Bucket=get_infra().s3_bucket, Key=_s3_key(relative_path))
    return obj["Body"].read()
